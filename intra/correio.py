"""Envio de e-mail que desiste rápido quando o servidor de e-mail não responde.

Os avisos saem durante a requisição. Sem isto, cada um esperaria de novo o mesmo servidor parado,
e um lote de pagamentos poderia ser encerrado no meio.
"""
from django.core.cache import cache
from django.core.mail.backends.smtp import EmailBackend

FORA = "correio-fora"
PAUSA = 30  # segundos sem tentar de novo


class CorreioFora(OSError):
    """O servidor de e-mail falhou há pouco."""


class Correio(EmailBackend):
    def open(self):
        if self.connection:
            return False
        if cache.get(FORA):
            if self.fail_silently:
                return None
            raise CorreioFora("O servidor de e-mail não respondeu há pouco.")
        calado, self.fail_silently = self.fail_silently, False
        try:
            return super().open()
        except OSError:
            cache.set(FORA, True, PAUSA)
            if not calado:
                raise
            return None
        finally:
            self.fail_silently = calado
