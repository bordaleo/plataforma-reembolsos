"""Endereços completos para e-mails e retornos de serviços externos."""
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings


def _numero(endereco):
    try:
        return ip_address(urlsplit(endereco).hostname or "")
    except ValueError:
        return None


def _so_nesta_maquina(endereco):
    numero, nome = _numero(endereco), urlsplit(endereco).hostname or ""
    return numero.is_loopback or numero.is_unspecified if numero else nome == "localhost" or nome.endswith(".localhost")


class SemTela:
    """No lugar do `request` quando quem trabalha é um comando: monta os links com o endereço do sistema."""

    user = None

    def __init__(self):
        enderecos = [o.strip().rstrip("/") for o in settings.CSRF_TRUSTED_ORIGINS]
        servem = [o for o in enderecos if o.startswith("https://") and "*" not in o and not _so_nesta_maquina(o)]
        # Um número só serve se não houver nome: costuma ser o da rede interna do servidor.
        self.endereco = next((o for o in servem if not _numero(o)), servem[0] if servem else None)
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
