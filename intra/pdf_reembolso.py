"""PDF do pedido: a folha de rosto e, depois dela, os comprovantes."""
import logging
from io import BytesIO

from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from .pdf_folha import gerar_folha

logger = logging.getLogger(__name__)
IMAGENS = {"jpg", "jpeg", "png", "gif", "bmp"}


def gerar_pdf(solicitacao):
    """Folha de rosto, imagens e PDFs anexados, nesta ordem."""
    imagens, pdfs = [], []
    for item in solicitacao.itens.all():
        if not item.anexo:
            continue
        extensao = item.anexo.name.lower().rpartition(".")[2]
        if extensao == "pdf":
            pdfs.append(item.anexo)
        elif extensao in IMAGENS:
            imagens.append(item.anexo)

    saida = PdfWriter()
    _juntar(saida, gerar_folha(solicitacao))
    for anexos, ler in ((imagens, _pagina_com_imagem), (pdfs, _ler)):
        for anexo in anexos:
            try:
                _juntar(saida, ler(anexo))
            except Exception:
                # Um comprovante com defeito não impede o PDF. Ele continua no sistema.
                logger.warning("Comprovante fora do PDF da solicitação #%s", solicitacao.pk, exc_info=True)
    final = BytesIO()
    saida.write(final)
    return final.getvalue()


def _juntar(saida, conteudo):
    # A lista é lida inteira antes, para não entrar só metade de um arquivo com defeito.
    for pagina in list(PdfReader(BytesIO(conteudo)).pages):
        saida.add_page(pagina)


def _ler(anexo):
    with anexo.open("rb") as arquivo:
        return arquivo.read()


def _pagina_com_imagem(anexo):
    """Página A4 com o nome do arquivo e a imagem, sem aumentar nem deformar."""
    largura, altura = A4
    margem = 20 * mm
    imagem = ImageReader(BytesIO(_ler(anexo)))
    largura_img, altura_img = imagem.getSize()
    escala = min((largura - 2 * margem) / largura_img, (altura - 60 * mm) / altura_img, 1.0)
    w, h = largura_img * escala, altura_img * escala

    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(margem, altura - 20 * mm, f"Anexo: {anexo.name.split('/')[-1]}")
    c.drawImage(imagem, (largura - w) / 2, altura - 30 * mm - h, width=w, height=h, preserveAspectRatio=True)
    c.showPage()
    c.save()
    return saida.getvalue()
