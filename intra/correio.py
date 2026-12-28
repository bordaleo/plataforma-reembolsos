"""Envio de e-mail que desiste rápido quando o servidor não responde, e conta a quem fez a ação.

Os avisos saem durante a requisição. Sem isto, cada um esperaria de novo o mesmo servidor parado,
e um lote de pagamentos poderia ser encerrado no meio. A desistência vale só para a requisição em
que o servidor falhou: a próxima pessoa tenta de novo.
"""
import time
from contextlib import contextmanager
from contextvars import ContextVar
from smtplib import SMTPServerDisconnected

from django.contrib import messages
from django.core.mail.backends.smtp import EmailBackend
from django.utils import timezone

_requisicao = ContextVar("correio_da_requisicao", default=None)
_ultimo = {"saiu": None, "quando": 0}


class CorreioFora(OSError):
    """O servidor de e-mail falhou nesta mesma requisição."""


def _sinal(saiu):
    """Conta à página de saúde se o servidor de e-mail está respondendo. Grava na mudança e, sem mudança, a cada 10 minutos."""
    from . import saude, segundo_plano

    agora = time.monotonic()
    if _ultimo["saiu"] == saiu and agora - _ultimo["quando"] < 10 * 60:
        return
    _ultimo.update(saiu=saiu, quando=agora)
    texto = "O servidor de e-mail aceitou o último envio." if saiu else "O servidor de e-mail não respondeu ou recusou a entrada."
    segundo_plano.depois(saude.anotar, saude.EMAIL, saiu, texto, timezone.now())


class Correio(EmailBackend):
    def open(self):
        if self.connection:
            return False
        estado = _requisicao.get()
        if estado and estado["fora"]:
            if self.fail_silently:
                return None
            raise CorreioFora("O servidor de e-mail não respondeu nesta requisição.")
        return self._anotando(super().open, OSError, sinal=True)

    def _send(self, email_message):
        # Ele também pode atender e se calar no meio. Destinatário recusado é outra coisa: o próximo pode sair.
        saiu = self._anotando(
            lambda: EmailBackend._send(self, email_message), (SMTPServerDisconnected, TimeoutError, ConnectionError), sinal=True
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

    def _anotando(self, acao, queda, sinal=False):
        """Se o servidor caiu, os próximos avisos desta requisição nem tentam."""
        calado, self.fail_silently = self.fail_silently, False
        try:
            return acao()
        except OSError as erro:
            if sinal and isinstance(erro, queda):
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
