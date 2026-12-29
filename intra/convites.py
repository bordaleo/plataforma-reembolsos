"""Convite por e-mail: a pessoa que o financeiro cadastrou cria a própria senha por um link com prazo.

O pedido de envio fica gravado no cadastro. Se o servidor de e-mail parar ou o sistema reiniciar no meio, o que falta
sai na próxima vez, também pelo `tarefas_do_dia`.
"""
import logging
from smtplib import SMTPRecipientsRefused

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.encoding import force_bytes
from django.utils.http import base36_to_int, urlsafe_base64_encode

from . import empresa
from .enderecos import url_publica
from .models import PerfilSolicitante, RegraUsuario

logger = logging.getLogger(__name__)
User = get_user_model()
P = PerfilSolicitante

DIAS = 7
POR_VEZ = 300  # os serviços de e-mail têm limite por dia: o resto sai no dia seguinte
FALHAS_SEGUIDAS = 3


class _Token(PasswordResetTokenGenerator):
    """Como o de trocar a senha, com outro prazo. Criada a senha, ou trocado o e-mail, o link para de valer."""

    key_salt = "intra.convites"

    def check_token(self, user, token):
        try:
            quando = base36_to_int((token or "").split("-")[0])
        except ValueError:
            return False
        chaves = [self.secret, *self.secret_fallbacks]
        if not user or not any(
            constant_time_compare(self._make_token_with_timestamp(user, quando, chave), token) for chave in chaves
        ):
            return False
        return self._num_seconds(self._now()) - quando <= DIAS * 24 * 60 * 60


token = _Token()


def pode_convidar():
    """Contas ativas, sem senha e com e-mail. A senha do financeiro e do administrador só nasce no painel."""
    return User.objects.filter(
        is_active=True, is_staff=False, is_superuser=False, password__startswith=UNUSABLE_PASSWORD_PREFIX,
    ).exclude(email="").exclude(regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)


def faltam():
    """Quem o financeiro cadastrou e ainda não foi convidado. Quem se cadastrou sozinho não tem nome, e já recebeu o link."""
    return pode_convidar().filter(perfil_solicitante__convite__in=("", P.CONVITE_FALHOU)).exclude(
        perfil_solicitante__nome_solicitante=""
    )


def na_fila():
    return P.objects.filter(convite=P.CONVITE_NA_FILA, user__in=pode_convidar())


def pedir(contas):
    """Põe na fila. Devolve quantos. Quem chama manda `enviar` para o segundo plano depois de gravar."""
    return P.objects.filter(user__in=pode_convidar().filter(pk__in=[conta.pk for conta in contas])).update(
        convite=P.CONVITE_NA_FILA
    )


def enviar(request, quantos=POR_VEZ):
    """Manda os que estão na fila. Devolve quantos saíram, quantos foram recusados e quantos ficaram na fila."""
    sairam = recusados = seguidas = 0
    if settings.DEMO:
        return 0, 0, na_fila().count()
    for perfil in list(na_fila().select_related("user").order_by("pk")[:quantos]):
        # Marca antes de mandar: dois envios ao mesmo tempo não convidam a mesma pessoa duas vezes.
        meu = P.objects.filter(pk=perfil.pk, convite=P.CONVITE_NA_FILA)
        if not meu.update(convite=P.CONVITE_ENVIADO, convite_em=timezone.now()):
            continue
        marcado = P.objects.filter(pk=perfil.pk, convite=P.CONVITE_ENVIADO)
        try:
            _mandar(request, perfil)
        except SMTPRecipientsRefused:  # endereço errado: insistir não adianta
            marcado.update(convite=P.CONVITE_FALHOU)
            recusados, seguidas = recusados + 1, 0
        except Exception:
            marcado.update(convite=P.CONVITE_NA_FILA, convite_em=perfil.convite_em)
            logger.exception("O convite não saiu (usuário #%s)", perfil.user_id)
            seguidas += 1
            if seguidas == FALHAS_SEGUIDAS:
                break
        else:
            sairam, seguidas = sairam + 1, 0
    return sairam, recusados, na_fila().count()


def _mandar(request, perfil):
    user, nome = perfil.user, empresa.atual().nome
    link = url_publica(request, reverse(
        "intra:convite", args=[urlsafe_base64_encode(force_bytes(user.pk)), token.make_token(user)]
    ))
    send_mail(
        f"{nome} - Crie sua senha",
        (
            f"Olá, {perfil.nome_solicitante or user.email}.\n\n"
            f"O financeiro cadastrou você em {nome}, onde se pedem e acompanham os reembolsos.\n\n"
            f"Crie sua senha neste link:\n{link}\n\n"
            f"O link vale por {DIAS} dias e só pode ser usado uma vez. Depois disso, peça outro em:\n"
            f"{url_publica(request, reverse('intra:esqueceu_acesso'))}\n\n"
            "Na primeira entrada, você completa os dados para receber. Se não esperava este e-mail, ignore-o."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
    )
