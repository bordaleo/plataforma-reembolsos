"""PDF do pedido: a folha de rosto e, depois dela, os comprovantes na ordem dos itens."""
import logging
import os
from io import BytesIO

from pypdf import PdfReader, PdfWriter

from . import comprovantes
from .pdf_folha import gerar_folha

logger = logging.getLogger(__name__)


class ComprovanteIndisponivel(Exception):
    """O arquivo existe no pedido, mas não abriu agora. A mensagem serve para mostrar à pessoa."""


def gerar_pdf(solicitacao, para_assinar=False):
    """Um comprovante que não abre vira uma página que diz isso.

    `para_assinar`: se o arquivo não abriu agora, não gera nada, porque o documento assinado não muda depois.
    """
    saida = PdfWriter()
    _juntar(saida, gerar_folha(solicitacao))
    for numero, item in enumerate(solicitacao.itens.all(), 1):
        if not item.anexo:
            continue
        nome = os.path.basename(item.anexo.name)
        try:
            with item.anexo.open("rb") as arquivo:
                conteudo = arquivo.read()
        except Exception as erro:
            logger.exception("Comprovante indisponível na solicitação #%s", solicitacao.pk)
            if para_assinar:
                raise ComprovanteIndisponivel(
                    f"o comprovante do item {numero} não abriu. Tente de novo mais tarde ou troque o arquivo"
                ) from erro
            _juntar(saida, comprovantes.aviso_em_pdf(nome, "o arquivo não abriu agora."))
            continue
        try:
            paginas = comprovantes.em_pdf(conteudo, nome)
        except comprovantes.Recusado as erro:
            paginas = comprovantes.aviso_em_pdf(nome, str(erro))
        _juntar(saida, paginas)
    final = BytesIO()
    saida.write(final)
    return final.getvalue()


def _juntar(saida, conteudo):
    for pagina in PdfReader(BytesIO(conteudo)).pages:
        saida.add_page(pagina)
