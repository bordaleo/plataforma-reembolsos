"""Nome, logo, cor e regras da empresa que usa a plataforma.

Só vale com PERSONALIZACAO_ATIVA ligada. Desligada, tudo segue o padrão, mesmo que
já exista uma configuração gravada, e a tela de configurações não existe.
"""
from io import BytesIO

from django.conf import settings
from django.core.exceptions import ValidationError
from PIL import Image

from .models import Configuracao

LOGO_MAXIMO = 2 * 1024 * 1024
LOGO_PIXELS = 20_000_000
LOGO_GUARDADO = (480, 160)
CONTRASTE_MINIMO = 4.5


def atual():
    """Configuração em uso. O objeto padrão, sem gravar nada, quando não há outra."""
    gravada = Configuracao.objects.first() if settings.PERSONALIZACAO_ATIVA else None
    return gravada or Configuracao()


def sem_marca_propria():
    """Sem a personalização ligada, ou antes de a empresa gravar a sua, aparece a marca da Reeflua."""
    return atual().pk is None


def _contraste_com_branco(rgb):
    def linear(canal):
        canal /= 255
        return canal / 12.92 if canal <= 0.04045 else ((canal + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(canal) for canal in rgb)
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05)


def cor_legivel(cor):
    """Escurece a cor até o texto branco ficar legível em cima dela."""
    rgb = [int(cor[i : i + 2], 16) for i in (1, 3, 5)]
    while _contraste_com_branco(rgb) < CONTRASTE_MINIMO:
        rgb = [int(canal * 0.93) for canal in rgb]
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def preparar_logo(arquivo):
    """Refaz a imagem em PNG pequeno. Assim nada do arquivo enviado é guardado como veio."""
    if arquivo.size > LOGO_MAXIMO:
        raise ValidationError("O logo pode ter até 2 MB.")
    try:
        imagem = Image.open(arquivo, formats=("PNG", "JPEG", "WEBP"))
        if imagem.width * imagem.height > LOGO_PIXELS:
            raise ValueError("imagem grande demais")
        imagem = imagem.convert("RGBA")
        imagem.thumbnail(LOGO_GUARDADO)
        saida = BytesIO()
        imagem.save(saida, "PNG", optimize=True)
    except Exception as erro:
        raise ValidationError("Envie o logo em PNG, JPG ou WebP.") from erro
    return saida.getvalue()


def bloqueia_proprio_pedido(user, sol):
    """O financeiro não dá a segunda aprovação no próprio pedido, se a empresa quiser assim."""
    return sol.user_id == user.pk and not atual().financeiro_aprova_proprio
