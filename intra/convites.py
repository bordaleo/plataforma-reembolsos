"""Convite por e-mail: a pessoa que o financeiro cadastrou cria a própria senha por um link com prazo.

O pedido de envio fica gravado no cadastro. Se o servidor de e-mail parar ou o sistema reiniciar no meio, o que falta
sai na próxima vez, também pelo `tarefas_do_dia`.
"""
import logging
import re
import threading
from datetime import timedelta
from smtplib import SMTPRecipientsRefused

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import send_mail
from django.db.models import F, Q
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
POR_DIA = 300  # os serviços de e-mail têm limite por dia, e os outros avisos também contam nele
DIA = timedelta(hours=20)  # menos que 24, para a tarefa de cada dia não encontrar os de ontem
PAROU = timedelta(minutes=10)  # saindo há mais tempo que isso: o servidor foi desligado no meio
FALHAS_SEGUIDAS = 3
_um_lote = threading.Lock()  # os convites ocupam no máximo um dos trabalhadores de `segundo_plano`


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


def da_carga(plano):
    """Quem está na planilha, já tinha conta e nunca foi convidado nem criou a senha."""
    return pode_convidar().filter(pk__in=plano.contas, perfil_solicitante__convite="")


def na_fila():
    parou = Q(convite=P.CONVITE_SAINDO, convite_em__lt=timezone.now() - PAROU)
    return P.objects.filter(Q(convite=P.CONVITE_NA_FILA) | parou, user__in=pode_convidar())


def cabem_hoje():
    return max(0, POR_DIA - P.objects.filter(convite=P.CONVITE_ENVIADO, convite_em__gt=timezone.now() - DIA).count())


def esquecer(user):
    """O e-mail mudou: o link antigo não vale mais, e o endereço novo ainda não recebeu nada. Diz se havia convite."""
    return bool(
        not user.has_usable_password()
        and P.objects.filter(user=user).exclude(convite="").update(convite="", convite_em=None)
    )


def pedir(contas):
    """Põe na fila. Devolve quantos. Quem chama manda `enviar` para o segundo plano depois de gravar."""
    pedidos = P.objects.filter(user__in=pode_convidar().filter(pk__in=[conta.pk for conta in contas]))
    # Na fila, a hora é a da tentativa que não deu certo. A do convite que saiu, ou está saindo, não é.
    pedidos.filter(convite__in=(P.CONVITE_ENVIADO, P.CONVITE_SAINDO)).update(convite_em=None)
    return pedidos.update(convite=P.CONVITE_NA_FILA)


def enviar(request):
    """Manda os que estão na fila, até o limite do dia. Devolve quantos saíram, foram recusados e ficaram na fila."""
    sairam = recusados = seguidas = 0
    inicio = timezone.now()
    # Olha a fila de novo depois de soltar a vez: quem pediu durante este lote achou a vez ocupada e não mandou nada.
    while not settings.DEMO and seguidas < FALHAS_SEGUIDAS and (faltam_tentar := _proximos(inicio)):
        if not _um_lote.acquire(blocking=False):
            break  # o outro lote manda o que este mandaria
        try:
            for pk in faltam_tentar:
                estado = _enviar_um(request, pk)
                sairam += estado == P.CONVITE_ENVIADO
                recusados += estado == P.CONVITE_FALHOU
                seguidas = seguidas + 1 if estado == P.CONVITE_NA_FILA else 0
                if seguidas == FALHAS_SEGUIDAS:
                    break
        finally:
            _um_lote.release()
    return sairam, recusados, na_fila().count()


def _proximos(inicio):
    # Quem este lote já tentou fica de fora, a não ser que o e-mail tenha sido corrigido: `esquecer` apaga a hora.
    # Quem falhou vai para o fim: três recusas no começo não prendem os outros todos os dias.
    fila = na_fila().exclude(convite_em__gte=inicio).order_by(F("convite_em").asc(nulls_first=True), "pk")
    return list(fila.values_list("pk", flat=True)[:cabem_hoje()])


def enviar_a(request, user_id):
    """Uma pessoa só, na frente das outras: o financeiro pediu por ela."""
    for pk in na_fila().filter(user=user_id).values_list("pk", flat=True):
        _enviar_um(request, pk)


def _enviar_um(request, pk):
    """Devolve em que situação o convite ficou, ou None se já não era para mandar."""
    # Marca antes de mandar: dois envios ao mesmo tempo não convidam a mesma pessoa duas vezes.
    if not na_fila().filter(pk=pk).update(convite=P.CONVITE_SAINDO, convite_em=timezone.now()):
        return None
    perfil = P.objects.select_related("user").get(pk=pk)  # lido agora: o e-mail pode ter mudado desde o começo do lote
    try:
        _mandar(request, perfil)
        estado = P.CONVITE_ENVIADO
    except SMTPRecipientsRefused as erro:
        estado = P.CONVITE_FALHOU if _endereco_errado(erro) else P.CONVITE_NA_FILA
        logger.warning("O convite foi recusado (usuário #%s, código %s)", perfil.user_id, [c for c, _ in erro.recipients.values()])
    except Exception:
        estado = P.CONVITE_NA_FILA
        logger.exception("O convite não saiu (usuário #%s)", perfil.user_id)
    P.objects.filter(pk=pk, convite=P.CONVITE_SAINDO).update(convite=estado, convite_em=timezone.now())
    return estado


def _endereco_errado(erro):
    """Só o que o servidor diz que é da pessoa. Limite do dia, remetente recusado e recusa sem motivo voltam à fila."""
    def errado(codigo, texto):
        # 5.1.x é endereço, menos os que falam de quem envia, como 5.1.8; 5.2.x é a caixa. Só no começo: adiante, pode
        # ser parte de um número de IP.
        return 550 <= codigo <= 554 and re.match(rb"\s*5\.(1\.([1236]|10)|2\.\d+)(?![\d.])", texto)

    return all(errado(codigo, texto) for codigo, texto in erro.recipients.values())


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
            f"Com a senha criada, a entrada é sempre por aqui:\n{url_publica(request, reverse('intra:login'))}\n\n"
            "Na primeira entrada, você completa os dados para receber. Se não esperava este e-mail, ignore-o."
        ),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
    )
