"""O comprovante enviado: o que é aceito e como vira página do documento.

Vale o conteúdo, não o nome do arquivo. Só entra o que o documento consegue mostrar: quem assina
precisa ver o comprovante, e não só saber que ele existe.
"""
from io import BytesIO

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

FORMATOS = ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF")
ACEITOS = "PDF, JPG, PNG, WEBP, GIF, BMP ou TIFF"
MAIOR_ARQUIVO_MB = 20
MAIOR_IMAGEM = 100_000_000  # pontos; acima disso, abrir a foto derruba um servidor pequeno
GRANDE_DEMAIS = "a imagem é grande demais. Envie uma foto menor ou um PDF."
LADO_NO_DOCUMENTO = 2500  # 300 pontos por polegada numa folha A4


class Recusado(Exception):
    """Por que o arquivo não serve, para mostrar à pessoa."""


def _eh_pdf(conteudo):
    return b"%PDF-" in conteudo[:1024]


def _paginas_do_pdf(conteudo):
    try:
        leitor = PdfReader(BytesIO(conteudo))
        com_senha = leitor.is_encrypted and not leitor.decrypt("")
        saida = PdfWriter()
        # A lista é lida inteira antes, para não entrar só metade de um arquivo com defeito.
        for pagina in [] if com_senha else list(leitor.pages):
            saida.add_page(pagina)
        final = BytesIO()
        saida.write(final)
    except Exception as erro:
        raise Recusado("o PDF está com defeito e não abre. Gere o arquivo de novo.") from erro
    if com_senha:
        raise Recusado("o PDF pede senha para abrir. Envie uma cópia sem senha.")
    if not saida.pages:
        raise Recusado("o PDF não tem nenhuma página.")
    return final.getvalue()


def _abrir_imagem(conteudo):
    try:
        imagem = Image.open(BytesIO(conteudo), formats=FORMATOS)
    except Image.DecompressionBombError as erro:
        raise Recusado(GRANDE_DEMAIS) from erro
    except Exception as erro:
        raise Recusado(f"o arquivo não é um comprovante que o sistema consiga mostrar. Use {ACEITOS}.") from erro
    if imagem.width * imagem.height > MAIOR_IMAGEM:
        raise Recusado(GRANDE_DEMAIS)
    return imagem


def _pagina_da_imagem(conteudo, nome):
    """Página A4 com o nome do arquivo e a imagem em pé, sem aumentar nem deformar."""
    imagem = _abrir_imagem(conteudo)
    try:
        imagem.draft("RGB", (LADO_NO_DOCUMENTO, LADO_NO_DOCUMENTO))  # JPEG: já abre reduzido
        imagem = ImageOps.exif_transpose(imagem)
        imagem.thumbnail((LADO_NO_DOCUMENTO, LADO_NO_DOCUMENTO))
        if imagem.mode.startswith("I;16"):  # digitalização em cinza de 16 bits
            imagem = imagem.point(lambda tom: tom / 256).convert("L")
        if imagem.has_transparency_data:  # transparente sairia preto
            imagem = imagem.convert("RGBA")
            fundo = Image.new("RGB", imagem.size, "white")
            fundo.paste(imagem, mask=imagem.getchannel("A"))
        else:
            fundo = imagem.convert("RGB")
    except Exception as erro:
        raise Recusado("a imagem está com defeito e não abre. Tire a foto de novo.") from erro

    largura, altura = A4
    margem = 20 * mm
    escala = min((largura - 2 * margem) / fundo.width, (altura - 60 * mm) / fundo.height, 1.0)
    w, h = fundo.width * escala, fundo.height * escala
    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(margem, altura - 20 * mm, f"Anexo: {nome}")
    c.drawImage(ImageReader(fundo), (largura - w) / 2, altura - 30 * mm - h, width=w, height=h)
    c.showPage()
    c.save()
    return saida.getvalue()


def em_pdf(conteudo, nome):
    """O comprovante como páginas do documento. Levanta `Recusado` se não dá para mostrar."""
    return _paginas_do_pdf(conteudo) if _eh_pdf(conteudo) else _pagina_da_imagem(conteudo, nome)


def erro_do_arquivo(arquivo):
    """Por que o arquivo enviado não serve, ou vazio."""
    if not arquivo.size:
        return "o arquivo está vazio. Escolha o arquivo de novo."
    if arquivo.size > MAIOR_ARQUIVO_MB * 1024 * 1024:
        return f"o arquivo passa de {MAIOR_ARQUIVO_MB} MB. Envie uma versão menor."
    arquivo.seek(0)
    try:
        em_pdf(arquivo.read(), "")
    except Recusado as erro:
        return str(erro)
    finally:
        arquivo.seek(0)
    return ""


def aviso_em_pdf(nome, motivo):
    """Página no lugar de um comprovante antigo que não dá para mostrar."""
    largura, altura = A4
    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(20 * mm, altura - 20 * mm, f"Anexo: {nome}")
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, altura - 30 * mm, "Este comprovante não aparece aqui. O arquivo continua guardado na plataforma.")
    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, altura - 36 * mm, f"Motivo: {motivo}")
    c.showPage()
    c.save()
    return saida.getvalue()
