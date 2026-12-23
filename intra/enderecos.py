"""Endereços completos para e-mails e retornos de serviços externos."""
from django.conf import settings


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
