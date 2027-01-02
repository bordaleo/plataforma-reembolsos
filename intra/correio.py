"""Envio de e-mail que desiste rápido quando o servidor não responde, e conta a quem fez a ação.

Os avisos saem durante a requisição. Sem isto, cada um esperaria de novo o mesmo servidor parado,
e um lote de pagamentos poderia ser encerrado no meio. A desistência vale só para a requisição em
que o servidor falhou: a próxima pessoa tenta de novo.
"""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from smtplib import SMTPDataError, SMTPRecipientsRefused, SMTPSenderRefused, SMTPServerDisconnected

from django.conf import settings
from django.contrib import messages
from django.core.mail import get_connection
from django.core.mail.backends.smtp import EmailBackend
from django.core.mail.message import sanitize_address
from django.utils import timezone

logger = logging.getLogger(__name__)
_requisicao = ContextVar("correio_da_requisicao", default=None)
NA_TELA = 5


CAIU = (SMTPServerDisconnected, TimeoutError, ConnectionError)


class CorreioFora(OSError):
    """O servidor de e-mail falhou nesta mesma requisição."""


def _recusa_todos(erro):
    """Destinatário recusado costuma ser um endereço errado. Por falta de permissão (5.7), é o servidor que não nos aceita."""
    return isinstance(erro, SMTPRecipientsRefused) and all(
        codigo == 530 or b"5.7." in texto for codigo, texto in erro.recipients.values()
    )


def _sinal(saiu, **como):
    """Conta à página de saúde se o servidor de e-mail está aceitando envios. Nunca muda o resultado do envio."""
    from . import saude, segundo_plano

    try:
        segundo_plano.depois(partial(saude.anotar_email, saiu, timezone.now(), **como))
    except Exception as erro:  # o programa está terminando, e a fila não aceita mais nada
        logger.warning("Não consegui anotar a saúde do e-mail (%s)", type(erro).__name__)


def testar():
    """Pergunta ao servidor se ele aceita o remetente, sem mandar nada. Devolve None se o envio não está configurado."""
    correio = get_connection()
    if not isinstance(correio, Correio) or not (settings.DEFAULT_FROM_EMAIL or settings.EMAIL_HOST_USER):
        return None
    try:
        with correio:
            servidor = correio.connection
            servidor.ehlo_or_helo_if_needed()
            aceitou = servidor.mail(sanitize_address(settings.DEFAULT_FROM_EMAIL, "utf-8"))[0] == 250  # como o envio faz
            servidor.rset()
    except Exception:  # o remetente vazio ou mal escrito dá erros de vários tipos
        aceitou = False
    _sinal(aceitou, no_teste=True)
    return aceitou


class Correio(EmailBackend):
    def open(self):
        if self.connection:
            return False
        estado = _requisicao.get()
        if estado and estado["fora"]:
            if self.fail_silently:
                return None
            raise CorreioFora("O servidor de e-mail não respondeu nesta requisição.")
        return self._anotando(super().open, OSError, OSError)

    def _send(self, email_message):
        # Ele também pode atender e se calar no meio. Destinatário recusado é outra coisa: o próximo pode sair.
        saiu = self._anotando(
            lambda: EmailBackend._send(self, email_message), CAIU, (*CAIU, SMTPSenderRefused, SMTPDataError)
        )
        if saiu:
            _sinal(True)
        return saiu

    def close(self):
        # O Django não conta que o servidor se calou na despedida.
        if self.connection:
            sair = self.connection.quit
            self.connection.quit = lambda: self._anotando(sair, SMTPServerDisconnected)
        super().close()

    def _anotando(self, acao, queda, problema=()):
        """Se o servidor caiu, os próximos avisos desta requisição nem tentam."""
        calado, self.fail_silently = self.fail_silently, False
        try:
            return acao()
        except OSError as erro:
            if isinstance(erro, problema) or _recusa_todos(erro):
                _sinal(False, mensagem_recusada=isinstance(erro, (SMTPDataError, SMTPRecipientsRefused)))
            estado = _requisicao.get()
            if estado and isinstance(erro, queda):
                estado["fora"] = True
            if not calado:
                raise
            return None
        finally:
            self.fail_silently = calado


def recado(texto):
    """Algo falhou depois de gravar, longe da tela que pediu: a pessoa lê o aviso na próxima página."""
    estado = _requisicao.get()
    if estado:
        estado["recados"].append(texto)


def _novo():
    return {"fora": False, "faltaram": 0, "recados": [], "na_tela": 0, "depois": 0}


def mandar(avisos):
    """Uma ação que avisa muita gente, um e-mail cada. `avisos`: funções sem argumento.

    Os primeiros saem antes da resposta: se o servidor de e-mail caiu, os outros nem tentam, e a tela diz quantos
    faltaram. Se ele está no ar, o resto sai depois dela, e uma falha ali só fica no registro do servidor.
    """
    from . import segundo_plano

    estado = _requisicao.get() or _novo()
    for posicao, aviso in enumerate(avisos):
        if estado["na_tela"] >= NA_TELA and not estado["fora"]:
            segundo_plano.depois(_um_por_um, avisos[posicao:])
            estado["depois"] += len(avisos) - posicao
            break
        estado["na_tela"] += 1
        aviso()


def _um_por_um(avisos):
    with uma_vez():
        for aviso in avisos:
            aviso()


def nao_saiu():
    """Um aviso falhou, e a tela que o pediu não tem como dizer."""
    estado = _requisicao.get()
    if estado:
        estado["faltaram"] += 1


@contextmanager
def uma_vez():
    """Nos comandos, o que a requisição é nas telas: se o servidor cair, os outros avisos desta vez nem tentam."""
    anterior = _requisicao.set(_novo())
    try:
        yield
    finally:
        _requisicao.reset(anterior)


class CorreioMiddleware:
    """Diz a quem fez a ação que ela foi gravada, mas o aviso não chegou."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        estado = _novo()
        anterior = _requisicao.set(estado)
        try:
            resposta = self.get_response(request)
        finally:
            _requisicao.reset(anterior)
        for texto in estado["recados"]:
            messages.warning(request, texto)
        if n := estado["faltaram"]:
            quantos = "o aviso por e-mail não saiu" if n == 1 else f"{n} avisos por e-mail não saíram"
            messages.warning(request, f"Ficou tudo gravado, mas {quantos}. Se for urgente, avise a pessoa.")
        if (n := estado["depois"]) and not settings.DEMO:
            messages.warning(request, f"Avisos por e-mail que ainda estão saindo: {n}. Se algum falhar, não aparece aqui.")
        return resposta
