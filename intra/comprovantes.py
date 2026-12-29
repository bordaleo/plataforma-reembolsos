"""O comprovante enviado: o que é aceito e como vira página do documento.

Vale o conteúdo, não o nome do arquivo. Só entra o que o documento consegue mostrar: quem assina
precisa ver o comprovante, e não só saber que ele existe.
"""
import gc
from io import BytesIO

from PIL import Image, ImageOps
from pypdf import PdfWriter
from pypdf.errors import LimitReachedError
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, StreamObject
from reportlab import rl_config
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import leitura_pdf, protecao
from .textos import imprimivel

FORMATOS = ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF")
ACEITOS = "PDF, JPG, PNG, WEBP, GIF, BMP ou TIFF"
MAIOR_ARQUIVO_MB = 20
# Em pontos. A foto JPEG abre já reduzida; os outros formatos abrem inteiros e ocupam a memória do servidor.
MAIOR_FOTO = 100_000_000
MAIOR_WEBP = 16_000_000  # foto de celular tem 12 milhões
MAIOR_IMAGEM = 40_000_000  # uma folha A4 digitalizada a 600 pontos por polegada tem 35 milhões
MAIS_PAGINAS = 20  # de um TIFF
MAIS_PAGINAS_DE_PDF = 500
COM_DEFEITO = "a imagem está com defeito e não abre. Tire a foto de novo."
PDF_COM_DEFEITO = "o PDF está com defeito e não abre. Gere o arquivo de novo."
PDF_COM_SENHA = "o PDF pede senha para abrir. Envie uma cópia sem senha."
PDF_PESADO = "o PDF é complexo demais para o sistema abrir. Imprima-o em um PDF novo ou envie uma foto."
PDF_DEMOROU = "os comprovantes deste pedido demoraram demais para abrir. Tente de novo ou divida em mais de um pedido."
PDF_SEM_PAGINA = "o PDF não tem nenhuma página."
NAO_MOSTRA = f"o arquivo não é um comprovante que o sistema consiga mostrar. Use {ACEITOS}."
GRANDE_DEMAIS = "a imagem é grande demais. Envie uma foto menor ou um PDF."
# O que desenha a página e as marcas sobre ela (carimbo, campo preenchido, realce). O resto fica de fora: um link
# aponta para outra página, que traria as páginas ligadas a ela.
DA_PAGINA = {
    "/Type", "/Contents", "/Resources", "/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/Rotate", "/UserUnit",
    "/Group",
}
DA_MARCA = {
    "/Type", "/Subtype", "/Rect", "/F", "/AP", "/AS", "/C", "/IC", "/CA", "/ca", "/BM", "/Border", "/BS", "/BE", "/RD",
    "/Contents", "/Name", "/QuadPoints", "/InkList", "/Vertices", "/L", "/LE", "/LL", "/LLE", "/LLO", "/Cap", "/CP", "/CO", "/IT",
    "/CL", "/DA", "/DS", "/RC", "/Q",
}
SO_COM_DESENHO = {"/Link", "/Popup", "/Widget"}  # sem desenho próprio, não aparecem fora do arquivo original
LADO_NO_DOCUMENTO = 2500  # 300 pontos por polegada numa folha A4
QUALIDADE = 85
rl_config.useA85 = 0  # escreve a imagem como ela é: em texto, o documento cresce um quarto e demora mais


class Recusado(Exception):
    """Por que o arquivo não serve, para mostrar à pessoa."""


class Demorou(Recusado):
    """Não é defeito do arquivo: numa hora mais calma, ele pode abrir."""


def eh_pdf(conteudo):
    return b"%PDF-" in conteudo[:1024]


def _so_o_que_aparece(pagina, conta):
    marcas = pagina.get("/Annots")
    marcas = marcas.get_object() if marcas is not None else None
    _tirar(pagina, DA_PAGINA)
    ficam = ArrayObject()
    for marca in marcas if isinstance(marcas, ArrayObject) else ():
        conta.gastar(10)
        aberta = marca.get_object()
        if not isinstance(aberta, DictionaryObject):
            continue
        if aberta.get("/Subtype") in SO_COM_DESENHO:
            if aberta["/Subtype"] == "/Popup" or not _tem_desenho(aberta):
                continue
            aberta[NameObject("/Subtype")] = NameObject("/Stamp")  # o campo precisa do formulário inteiro; o carimbo, não
        _tirar(aberta, DA_MARCA)
        ficam.append(marca)
    if ficam:
        pagina[NameObject("/Annots")] = ficam
    leitura_pdf.pesar(pagina, conta)
    return pagina


def _tem_desenho(marca):
    """Se há o que mostrar no estado de agora. Sem isso, há leitor que inventa um carimbo no lugar."""
    desenhos = _aberto(marca, "/AP")
    normal = _aberto(desenhos, "/N")
    if isinstance(normal, StreamObject):
        return True
    return isinstance(_aberto(normal, marca.get("/AS")), StreamObject)  # caixa: um desenho para cada estado


def _aberto(dicionario, chave):
    valor = dicionario.get(chave) if isinstance(dicionario, DictionaryObject) else None
    return valor.get_object() if valor is not None else None


def _tirar(dicionario, menos):
    for chave in set(dicionario) - menos:
        del dicionario[chave]


def conta_do_envio():
    return leitura_pdf.Conta(leitura_pdf.SEGUNDOS_NO_ENVIO)


def conta_do_documento():
    return leitura_pdf.Conta(leitura_pdf.SEGUNDOS_NO_DOCUMENTO)


def _paginas_do_pdf(conteudo, no_envio=False, conta=None):
    conta = conta or (conta_do_envio() if no_envio else conta_do_documento())
    conta.comecar(len(conteudo))
    try:
        conta.conferir()  # o tempo pode ter acabado nos arquivos anteriores
        # Fechar o leitor solta a memória: sem isso, ela só sai na próxima limpeza do Python.
        with leitura_pdf.limites(), leitura_pdf.Leitor(conteudo, conta) as leitor:
            com_senha = leitor.is_encrypted and not leitor.decrypt("")
            # A lista é lida inteira antes, para não entrar só metade de um arquivo com defeito.
            paginas = [] if com_senha else list(leitor.pages)
            if no_envio and len(paginas) > MAIS_PAGINAS_DE_PDF:
                raise Recusado(f"o PDF tem {len(paginas)} páginas, e o limite é {MAIS_PAGINAS_DE_PDF}. Envie só as do comprovante.")
            saida = PdfWriter()
            for pagina in paginas:
                saida.add_page(_so_o_que_aparece(pagina, conta))
                conta.conferir()
            final = leitura_pdf.Saida(conta)
            saida.write(final)
            conta.conferir()  # o pypdf pode ter engolido o erro
    except Recusado:
        raise
    except Exception as erro:
        if conta.demorou:
            raise Demorou(PDF_DEMOROU) from erro
        if min(conta.resta, conta.bytes, conta.aberto) < 0 or isinstance(erro, LimitReachedError):
            raise Recusado(PDF_PESADO) from erro
        raise Recusado(PDF_COM_DEFEITO) from erro
    if com_senha:
        raise Recusado(PDF_COM_SENHA)
    if not saida.pages:
        raise Recusado(PDF_SEM_PAGINA)
    return final.getvalue()


def _abrir_imagem(conteudo):
    try:
        imagem = Image.open(BytesIO(conteudo), formats=FORMATOS)
    except Image.DecompressionBombError as erro:
        raise Recusado(GRANDE_DEMAIS) from erro
    except Exception as erro:
        raise Recusado(NAO_MOSTRA) from erro
    _conferir_tamanho(imagem)
    return imagem


def _conferir_tamanho(imagem):
    # MPO: foto de celular com mais de uma imagem. JPEG abre já reduzido; WEBP ocupa o dobro da memória do PNG.
    maior = {"JPEG": MAIOR_FOTO, "MPO": MAIOR_FOTO, "WEBP": MAIOR_WEBP}.get(imagem.format, MAIOR_IMAGEM)
    if imagem.width * imagem.height > maior:
        raise Recusado(GRANDE_DEMAIS)


def _imagens(conteudo):
    """Cada imagem do arquivo, pronta para o documento. Só o TIFF tem páginas; no GIF vale a primeira."""
    imagem = _abrir_imagem(conteudo)
    try:
        quantas = getattr(imagem, "n_frames", 1) if imagem.format == "TIFF" else 1
    except Exception as erro:
        raise Recusado(COM_DEFEITO) from erro
    if quantas > MAIS_PAGINAS:
        raise Recusado(f"o arquivo tem {quantas} páginas, e o limite para TIFF é {MAIS_PAGINAS}. Envie em PDF.")
    for numero in range(quantas):
        if numero:
            try:
                imagem.seek(numero)
            except Exception as erro:
                raise Recusado(COM_DEFEITO) from erro
            _conferir_tamanho(imagem)
        yield _preparar(imagem)


def _preparar(imagem):
    """Em pé, no tamanho do documento e sem transparência."""
    if imagem.mode in ("I", "F"):  # 32 bits por ponto: não se sabe qual valor é o branco
        raise Recusado("a imagem tem 32 bits por ponto, e sairia toda branca ou toda preta. Envie em PDF ou JPG.")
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
        raise Recusado(COM_DEFEITO) from erro
    return fundo


def _paginas_das_imagens(conteudo, nome):
    """Uma página A4 por imagem, com o nome do arquivo, sem aumentar nem deformar."""
    largura, altura = A4
    margem = 20 * mm
    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    for imagem in _imagens(conteudo):
        gc.collect()  # solta a página anterior: esperar o Python juntaria todas na memória
        escala = min((largura - 2 * margem) / imagem.width, (altura - 60 * mm) / imagem.height, 1.0)
        w, h = imagem.width * escala, imagem.height * escala
        # Em JPEG, a foto entra como está no arquivo. Sem isto, cada ponto seria gravado sem compressão de foto.
        foto = BytesIO()
        imagem.save(foto, "JPEG", quality=QUALIDADE)
        foto.seek(0)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(margem, altura - 20 * mm, imprimivel(f"Anexo: {nome}"))
        c.drawImage(ImageReader(foto), (largura - w) / 2, altura - 30 * mm - h, width=w, height=h)
        c.showPage()
    c.save()
    return saida.getvalue()


def em_pdf(conteudo, nome, conta=None):
    """O comprovante como páginas do documento. Levanta `Recusado` se não dá para mostrar.

    `conta`: a mesma para todos os comprovantes do documento.
    """
    if eh_pdf(conteudo):
        return _paginas_do_pdf(conteudo, conta=conta)
    if conta and conta.passou(leitura_pdf.SEGUNDOS_PARA_JUNTAR):  # a foto não pesa na conta, mas muitas levam tempo
        raise Demorou(PDF_DEMOROU)
    return _paginas_das_imagens(conteudo, nome)


def erro_do_arquivo(arquivo, conta=None):
    """Por que o arquivo enviado não serve, ou vazio. Abre tudo o que o documento vai usar, sem montar a página.

    `conta`: a mesma para todos os arquivos do envio.
    """
    if not arquivo.size:
        return "o arquivo está vazio. Escolha o arquivo de novo."
    if arquivo.size > MAIOR_ARQUIVO_MB * 1024 * 1024:
        return f"o arquivo passa de {MAIOR_ARQUIVO_MB} MB. Envie uma versão menor."
    arquivo.seek(0)
    conteudo = arquivo.read()
    try:
        if conteudo.startswith(protecao.MARCA_ARQUIVO):  # guardado, passaria por um arquivo que o sistema cifrou
            raise Recusado(NAO_MOSTRA)
        if eh_pdf(conteudo):
            _paginas_do_pdf(conteudo, no_envio=True, conta=conta)
        else:
            for _ in _imagens(conteudo):
                pass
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
    c.drawString(20 * mm, altura - 20 * mm, imprimivel(f"Anexo: {nome}"))
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, altura - 30 * mm, "Este comprovante não aparece aqui. O arquivo continua guardado na plataforma.")
    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, altura - 36 * mm, f"Motivo: {motivo}")
    c.showPage()
    c.save()
    return saida.getvalue()
