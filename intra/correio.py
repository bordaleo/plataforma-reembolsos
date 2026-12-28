"""Envio de e-mail que desiste rápido quando o servidor não responde, e conta a quem fez a ação.

Os avisos saem durante a requisição. Sem isto, cada um esperaria de novo o mesmo servidor parado,
e um lote de pagamentos poderia ser encerrado no meio. A desistência vale só para a requisição em
que o servidor falhou: a próxima pessoa tenta de novo.
"""
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import parseaddr
from smtplib import SMTPDataError, SMTPSenderRefused, SMTPServerDisconnected

from django.conf import settings
from django.contrib import messages
from django.core.mail import get_connection
from django.core.mail.backends.smtp import EmailBackend
from django.utils import timezone

logger = logging.getLogger(__name__)
_requisicao = ContextVar("correio_da_requisicao", default=None)


CAIU = (SMTPServerDisconnected, TimeoutError, ConnectionError)


class CorreioFora(OSError):
    """O servidor de e-mail falhou nesta mesma requisição."""


def _sinal(saiu):
    """Conta à página de saúde se o servidor de e-mail está aceitando envios. Nunca muda o resultado do envio."""
    from . import saude, segundo_plano

    try:
        segundo_plano.depois(saude.anotar_email, saiu, timezone.now())
    except Exception as erro:  # o programa está terminando, e a fila não aceita mais nada
        logger.warning("Não consegui anotar a saúde do e-mail (%s)", type(erro).__name__)


def testar():
    """Pergunta ao servidor se ele aceita o remetente, sem mandar nada. Devolve None se o envio não está configurado."""
    correio = get_connection(fail_silently=False)
    if not isinstance(correio, Correio) or not settings.DEFAULT_FROM_EMAIL:
        return None
    try:
        with correio:
            servidor = correio.connection
            servidor.ehlo_or_helo_if_needed()
            aceitou = servidor.mail(parseaddr(settings.DEFAULT_FROM_EMAIL)[1])[0] == 250
            servidor.rset()
    except (OSError, ValueError):  # os erros do smtplib são OSError; endereço com acento, ValueError
        aceitou = False
    _sinal(aceitou)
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
            if isinstance(erro, problema):  # destinatário recusado não é: o servidor está no ar
                _sinal(False)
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


def nao_saiu():
    """Um aviso falhou, e a tela que o pediu não tem como dizer."""
    estado = _requisicao.get()
    if estado:
        estado["faltaram"] += 1


@contextmanager
def uma_vez():
    """Nos comandos, o que a requisição é nas telas: se o servidor cair, os outros avisos desta vez nem tentam."""
    anterior = _requisicao.set({"fora": False, "faltaram": 0, "recados": []})
    try:
        yield
    finally:
        _requisicao.reset(anterior)


class CorreioMiddleware:
    """Diz a quem fez a ação que ela foi gravada, mas o aviso não chegou."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        estado = {"fora": False, "faltaram": 0, "recados": []}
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
        return resposta
