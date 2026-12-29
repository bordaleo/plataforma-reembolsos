"""Endereços completos para e-mails e retornos de serviços externos."""
from ipaddress import ip_address
from urllib.parse import urlsplit

from django.conf import settings


def _numero(endereco):
    try:
        return ip_address(urlsplit(endereco).hostname or "")
    except ValueError:
        return None


def _serve(endereco):
    """Se quem recebe o e-mail consegue abrir. Fora: curinga, a própria máquina e número mal escrito."""
    if not endereco.startswith("https://") or "*" in endereco:
        return False
    if numero := _numero(endereco):
        return not (numero.is_loopback or numero.is_unspecified)
    ultima = (urlsplit(endereco).hostname or "").rstrip(".").rpartition(".")[2]
    return ultima != "localhost" and ultima != "" and not ultima.isdigit()


class SemTela:
    """No lugar do `request` quando quem trabalha é um comando: monta os links com o endereço do sistema."""

    user = None

    def __init__(self):
        self.recados = []  # o que uma pessoa veria na tela
        # Só até o nome e a porta: um caminho, como /login/, estragaria o link.
        partes = [urlsplit(o.strip()) for o in settings.CSRF_TRUSTED_ORIGINS]
        enderecos = [f"{p.scheme}://{p.netloc}" for p in partes]
        servem = [o for o in enderecos if _serve(o)]
        # Um número só serve se não houver nome: costuma ser o da rede interna do servidor.
        self.endereco = next((o for o in servem if not _numero(o)), servem[0] if servem else None)
        if not self.endereco:
            raise ValueError("Defina DJANGO_CSRF_TRUSTED_ORIGINS com o endereço do sistema: é o que vai nos links dos e-mails.")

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
