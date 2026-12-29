"""PDF do pedido: a folha de rosto e, depois dela, os comprovantes na ordem dos itens."""
import logging
import os
import time

from pypdf import PdfWriter

from . import comprovantes, leitura_pdf
from .pdf_folha import gerar_folha

logger = logging.getLogger(__name__)
FALTOU_TEMPO = "o tempo acabou, porque outros pedidos foram pagos junto com este. Peça a assinatura de novo"


class ComprovanteIndisponivel(Exception):
    """O arquivo existe no pedido, mas não abriu agora. A mensagem serve para mostrar à pessoa."""


def gerar_pdf(solicitacao, para_assinar=False, comeco=None):
    """Um comprovante que não abre vira uma página que diz isso, e o item dele vai para `solicitacao.sem_mostrar`.

    `para_assinar`: se o arquivo não abriu agora, não gera nada, porque o documento assinado não muda depois.
    `comeco`: quando a requisição começou, se ela gera mais de um documento.
    """
    depois_de_outros = comeco is not None and time.monotonic() - comeco > 1  # a demora pode não ser deste pedido
    conta = comprovantes.conta_do_documento(comeco)  # uma só: o servidor derruba o pedido que passa do tempo
    partes, solicitacao.sem_mostrar = [gerar_folha(solicitacao)], []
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
            partes.append(_aviso(solicitacao, numero, nome, "o arquivo não abriu agora."))
            continue
        try:
            partes.append(comprovantes.em_pdf(conteudo, nome, conta))
        except comprovantes.Demorou as erro:
            if para_assinar:  # senão o que se assina dependeria de quão ocupado o servidor estava
                if depois_de_outros:
                    raise ComprovanteIndisponivel(FALTOU_TEMPO) from erro
                raise ComprovanteIndisponivel(
                    f"os comprovantes demoraram demais para abrir, e o tempo acabou no do item {numero}. Tente de novo mais "
                    "tarde ou troque o arquivo por um mais simples"
                ) from erro
            partes.append(_aviso(solicitacao, numero, nome, "os comprovantes demoraram demais para abrir. Tente de novo mais tarde."))
        except comprovantes.Recusado as erro:
            partes.append(_aviso(solicitacao, numero, nome, str(erro)))
    conta.dar_mais(leitura_pdf.SEGUNDOS_PARA_JUNTAR)
    try:
        return _juntar(partes, conta)
    except Exception as erro:
        if not conta.demorou:
            raise
        if depois_de_outros:
            raise ComprovanteIndisponivel(FALTOU_TEMPO) from erro
        raise ComprovanteIndisponivel(
            "os comprovantes deste pedido demoraram demais para juntar. Tente de novo mais tarde"
        ) from erro


def _aviso(solicitacao, numero, nome, motivo):
    solicitacao.sem_mostrar.append(numero)
    return comprovantes.aviso_em_pdf(nome, motivo)


def _juntar(partes, conta):
    saida = PdfWriter()
    partes.reverse()
    while partes:
        conteudo = partes.pop()
        conta.comecar(len(conteudo), so_o_tempo=True)
        with leitura_pdf.Leitor(conteudo, conta) as leitor:  # fechado, solta o arquivo antes de vir o próximo
            for pagina in leitor.pages:
                saida.add_page(pagina)
    final = leitura_pdf.Saida(conta)
    saida.write(final)
    return final.getvalue()
