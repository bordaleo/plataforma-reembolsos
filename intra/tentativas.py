"""Limite de tentativas de senha e de pedidos de link, por e-mail.

Fica no banco para valer em todos os processos e depois de reiniciar. O limite não
considera o endereço IP, porque atrás de um proxy ele pode ser forjado.
"""
from datetime import timedelta

from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.dispatch import receiver
from django.utils import timezone

from .models import TentativaAcesso

JANELA = timedelta(minutes=15)
SENHA = "senha"
LINK = "link"
LIMITES = {SENHA: 10, LINK: 5}
AVISO = "Muitas tentativas. Espere 15 minutos e tente de novo."


def _chave(texto):
    return (texto or "").strip().lower()[:254]


def bloqueado(tipo, email):
    recentes = TentativaAcesso.objects.filter(
        tipo=tipo, chave=_chave(email), criada_em__gt=timezone.now() - JANELA
    )
    return recentes.count() >= LIMITES[tipo]


def registrar(tipo, email):
    # Quem já está bloqueado não soma, para o bloqueio terminar mesmo sob ataque.
    if not _chave(email) or bloqueado(tipo, email):
        return
    TentativaAcesso.objects.filter(criada_em__lte=timezone.now() - JANELA).delete()
    TentativaAcesso.objects.create(tipo=tipo, chave=_chave(email))


def limpar(user):
    TentativaAcesso.objects.filter(
        tipo=SENHA, chave__in=[_chave(user.email), _chave(user.get_username())]
    ).delete()


def erro_na_senha(user, senha):
    """Confere a senha de quem já entrou. Devolve a mensagem de erro, ou vazio."""
    if bloqueado(SENHA, user.email):
        return AVISO
    if not user.check_password(senha or ""):
        registrar(SENHA, user.email)
        return "Senha incorreta."
    limpar(user)
    return ""


@receiver(user_login_failed)
def _login_errado(sender, credentials, **kwargs):
    registrar(SENHA, credentials.get("email") or credentials.get("username"))


@receiver(user_logged_in)
def _login_certo(sender, user, **kwargs):
    limpar(user)
