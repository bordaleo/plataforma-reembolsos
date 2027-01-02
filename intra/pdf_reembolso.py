"""PDF do pedido: a folha de rosto e, depois dela, os comprovantes na ordem dos itens."""
import gc
import logging
import os
import time

from pypdf import PdfWriter

from . import arquivos, comprovantes, leitura_pdf
from .pdf_folha import gerar_folha

logger = logging.getLogger(__name__)
FALTOU_TEMPO = "o tempo acabou antes de o documento ficar pronto. Peça a assinatura de novo"


class ComprovanteIndisponivel(Exception):
    """O arquivo existe no pedido, mas não abriu agora. A mensagem serve para mostrar à pessoa."""


def gerar_pdf(solicitacao, para_assinar=False, comeco=None, em_arquivo=False):
    """Um comprovante que não abre vira uma página que diz isso, e o item dele vai para `solicitacao.sem_mostrar`.

    `para_assinar`: se o arquivo não abriu agora, não gera nada, porque o documento assinado não muda depois.
    `comeco`: quando a requisição começou, se ela faz outras coisas demoradas antes, como outro documento.
    `em_arquivo`: devolve um arquivo temporário aberto, no lugar dos bytes. Quem chama fecha.
    """
    ja_gastou = comeco is not None and time.monotonic() - comeco > 1  # a demora pode não ser destes comprovantes
    conta = comprovantes.conta_do_documento(comeco)  # uma só: o servidor derruba o pedido que passa do tempo
    solicitacao.sem_mostrar = []
    try:
        return _juntar(_partes(solicitacao, conta, para_assinar, ja_gastou), conta, em_arquivo)
    except ComprovanteIndisponivel:
        raise
    except Exception as erro:
        if not conta.demorou:
            raise
        if ja_gastou:
            raise ComprovanteIndisponivel(FALTOU_TEMPO) from erro
        raise ComprovanteIndisponivel(
            "os comprovantes deste pedido demoraram demais para juntar. Tente de novo mais tarde"
        ) from erro


def _partes(solicitacao, conta, para_assinar, ja_gastou):
    """A folha e cada comprovante, um de cada vez: só o que já entrou no documento fica na memória."""
    yield gerar_folha(solicitacao)
    seguidos = arquivos.EmSequencia(conta.comeco)
    for numero, item in enumerate(solicitacao.itens.all(), 1):
        if not item.anexo:
            continue
        nome, conteudo = os.path.basename(item.anexo.name), None
        if seguidos.parou:
            yield _aviso(solicitacao, numero, nome, comprovantes.SEM_RESPOSTA)
            continue
        try:
            if seguidos.ha_tempo(item.anexo.storage):
                with item.anexo.open("rb") as arquivo:
                    conteudo = arquivo.read()
        except Exception as erro:
            logger.exception("Comprovante indisponível na solicitação #%s", solicitacao.pk)
            if para_assinar:
                raise ComprovanteIndisponivel(
                    f"o comprovante do item {numero} não abriu. Tente de novo mais tarde ou troque o arquivo"
                ) from erro
            seguidos.falhou(erro)
            yield _aviso(solicitacao, numero, nome, comprovantes.SEM_RESPOSTA if seguidos.parou else "o arquivo não abriu agora.")
            continue
        conta.dar_mais(leitura_pdf.SEGUNDOS_NO_DOCUMENTO)
        try:
            if conteudo is None:
                raise comprovantes.Demorou
            parte = comprovantes.em_pdf(conteudo, nome, conta)
        except comprovantes.Demorou as erro:
            if para_assinar:  # senão o que se assina dependeria de quão ocupado o servidor estava
                if ja_gastou:
                    raise ComprovanteIndisponivel(FALTOU_TEMPO) from erro
                raise ComprovanteIndisponivel(
                    f"os comprovantes demoraram demais para abrir, e o tempo acabou no do item {numero}. Tente de novo mais "
                    "tarde ou troque o arquivo por um mais simples"
                ) from erro
            parte = _aviso(solicitacao, numero, nome, "os comprovantes demoraram demais para abrir. Tente de novo mais tarde.")
        except comprovantes.Recusado as erro:
            parte = _aviso(solicitacao, numero, nome, str(erro))
        del conteudo
        yield parte
        del parte


def _aviso(solicitacao, numero, nome, motivo):
    solicitacao.sem_mostrar.append(numero)
    return comprovantes.aviso_em_pdf(nome, motivo)


def _juntar(partes, conta, em_arquivo=False):
    saida, solto = PdfWriter(), 0
    for conteudo in partes:
        conta.dar_mais(leitura_pdf.SEGUNDOS_PARA_JUNTAR)
        conta.comecar(len(conteudo), so_o_tempo=True)
        with leitura_pdf.Leitor(conteudo, conta) as leitor:  # fechado, solta o arquivo antes de vir o próximo
            for pagina in leitor.pages:
                saida.add_page(pagina)
        solto += len(conteudo)
        del conteudo
        if solto > leitura_pdf.NA_MEMORIA:  # o pypdf deixa sobras que só saem na limpeza do Python, e ela demora a vir
            gc.collect()
            solto = 0
    final = (leitura_pdf.SaidaEmArquivo if em_arquivo else leitura_pdf.Saida)(conta)
    try:
        saida.write(final)
    except BaseException:
        final.close()
        raise
    del saida
    if final.tell() > leitura_pdf.NA_MEMORIA:  # o mesmo antes do próximo documento, no pagamento de vários
        gc.collect()
    if not em_arquivo:
        return final.getvalue()
    final.seek(0)
    return final
