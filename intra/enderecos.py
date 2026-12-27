"""Endereços completos para e-mails e retornos de serviços externos."""
from django.conf import settings


class SemTela:
    """No lugar do `request` quando quem trabalha é um comando: monta os links com o endereço do sistema."""

    user = None

    def __init__(self):
        enderecos = [o.strip().rstrip("/") for o in settings.CSRF_TRUSTED_ORIGINS]
        self.endereco = next((o for o in enderecos if o.startswith("https://") and "*" not in o), None)
        if not self.endereco:
            raise ValueError("Defina DJANGO_CSRF_TRUSTED_ORIGINS com o endereço do sistema: os links dos e-mails usam o primeiro.")

    def build_absolute_uri(self, path):
        return self.endereco + path


def url_publica(request, path):
    """Endereço completo, em HTTPS mesmo quando o servidor fica atrás de um proxy."""
    url = request.build_absolute_uri(path)
    if url.startswith("https://"):
        return url
    for origin in getattr(settings, "CSRF_TRUSTED_ORIGINS", []) or []:
        origin = (origin or "").rstrip("/")
        if origin.startswith("https://") and "*" not in origin:
            return origin + path
    return url
