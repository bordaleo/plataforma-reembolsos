"""Regras de senha próprias, além das do Django."""
from django.core.exceptions import ValidationError

from . import tentativas


class SenhaBloqueadaValidator:
    """Recusa a senha que o login não aceitaria. Veja `tentativas.py`."""

    def validate(self, password, user=None):
        if tentativas.senha_bloqueada(password):
            raise ValidationError(
                "Esta senha está bloqueada por segurança. Escolha outra.",
                code="senha_bloqueada",
            )

    def get_help_text(self):
        return "A senha não pode ser uma das bloqueadas por segurança."
