"""Como alguém vira gestor (primeira aprovação).

Todo cadastro começa como solicitante. Há dois caminhos para virar gestor:

1. Lista prévia: o financeiro autoriza o e-mail antes ou depois do cadastro.
2. Indicação: um pedido aponta um aprovador que ainda não é gestor. O e-mail fica
   pendente até o financeiro confirmar, para ninguém aprovar o próprio gasto usando
   um segundo e-mail.
"""
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import empresa
from .enderecos import url_publica
from .models import (
    GestorAutorizado,
    HistoricoReembolso,
    RegraUsuario,
    SolicitacaoReembolso,
)

logger = logging.getLogger(__name__)
User = get_user_model()

MOTIVO_DEVOLUCAO = (
    "O gestor indicado não foi confirmado pelo financeiro. "
    "Indique outra pessoa e reenvie."
)


def normalizar(email):
    return (email or "").strip().lower()


def _tem_papel(email, papel):
    return RegraUsuario.objects.filter(
        user__email__iexact=normalizar(email), user__is_active=True, role=papel
    ).exists()


def pode_aprovar(email):
    """O e-mail já é de um gestor ou está na lista do financeiro."""
    email = normalizar(email)
    return (
        _tem_papel(email, RegraUsuario.ROLE_GESTOR)
        or GestorAutorizado.objects.filter(
            email=email, situacao=GestorAutorizado.AUTORIZADO
        ).exists()
    )


def eh_so_financeiro(email):
    return _tem_papel(email, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO) and not _tem_papel(
        email, RegraUsuario.ROLE_GESTOR
    )


def motivo_para_nao_indicar(email):
    """Texto do erro quando o e-mail não serve como aprovador; vazio quando serve."""
    if not email:
        return ""
    contas = User.objects.filter(email__iexact=normalizar(email))
    if contas.exists() and not contas.filter(is_active=True).exists():
        return "A conta deste gestor está desativada. Indique outra pessoa."
    if pode_aprovar(email):
        return ""
    if eh_so_financeiro(email):
        return (
            "Esta pessoa é do financeiro e já faz a segunda aprovação. "
            "Indique o gestor responsável."
        )
    if GestorAutorizado.objects.filter(
        email=normalizar(email), situacao=GestorAutorizado.RECUSADO
    ).exists():
        return "O financeiro não autorizou este e-mail como gestor. Indique outra pessoa."
    return ""


def conceder_se_autorizado(user):
    """No cadastro: quem está na lista já entra como gestor."""
    if GestorAutorizado.objects.filter(
        email=normalizar(user.email), situacao=GestorAutorizado.AUTORIZADO
    ).exists():
        RegraUsuario.objects.get_or_create(user=user, role=RegraUsuario.ROLE_GESTOR)


def ligar_pedidos(user):
    """Conta nova: assume os pedidos que já indicavam este e-mail."""
    if user.email:
        SolicitacaoReembolso.objects.filter(
            gestor=None, nome_gestor__iexact=user.email.strip()
        ).update(gestor=user)


def pedidos_aguardando(email):
    """Pedidos parados na primeira aprovação à espera deste e-mail."""
    S = SolicitacaoReembolso
    return S.objects.filter(
        Q(gestor__email__iexact=normalizar(email))
        | Q(gestor=None, nome_gestor__iexact=normalizar(email)),
        status_gestor=S.STATUS_PENDENTE,
    ).exclude(status=S.STATUS_RASCUNHO)


def autorizar(email, financeiro):
    """Autoriza o e-mail. Devolve os pedidos que estavam esperando a confirmação."""
    email = normalizar(email)
    with transaction.atomic():
        registro, _ = GestorAutorizado.objects.select_for_update().get_or_create(
            email=email
        )
        esperava = registro.situacao == GestorAutorizado.PENDENTE
        registro.situacao = GestorAutorizado.AUTORIZADO
        registro.decidido_por = financeiro
        registro.decidido_em = timezone.now()
        registro.save()
        for user in User.objects.filter(email__iexact=email):
            ligar_pedidos(user)
            RegraUsuario.objects.get_or_create(user=user, role=RegraUsuario.ROLE_GESTOR)
    return list(pedidos_aguardando(email).select_related("user")) if esperava else []


def recusar(email, financeiro):
    """Recusa ou remove o gestor e devolve os pedidos que esperavam por ele."""
    email = normalizar(email)
    S = SolicitacaoReembolso
    with transaction.atomic():
        GestorAutorizado.objects.update_or_create(
            email=email,
            defaults={
                "situacao": GestorAutorizado.RECUSADO,
                "decidido_por": financeiro,
                "decidido_em": timezone.now(),
            },
        )
        RegraUsuario.objects.filter(
            user__email__iexact=email, role=RegraUsuario.ROLE_GESTOR
        ).delete()
        devolvidos = list(
            pedidos_aguardando(email).select_for_update(of=("self",)).select_related("user")
        )
        for sol in devolvidos:
            sol.status_gestor = S.STATUS_REJEITADO
            sol.status = S.STATUS_REJEITADO
            sol.motivo_rejeicao_gestor = MOTIVO_DEVOLUCAO
            sol.aprovado_em_gestor = timezone.now()
            sol.save()
            HistoricoReembolso.objects.create(
                solicitacao=sol,
                usuario=financeiro,
                acao="Devolvida: gestor não confirmado",
                descricao=MOTIVO_DEVOLUCAO,
            )
    return devolvidos


def _enviar(assunto, texto, para):
    para = [e for e in para if e]
    if not para:
        return
    try:
        send_mail(assunto, texto, settings.DEFAULT_FROM_EMAIL, para)
    except Exception:
        # O registro já está gravado e aparece na tela de Gestores.
        logger.exception("Falha ao enviar e-mail: %s", assunto)


def pedir_confirmacao(request, solicitacao):
    """Registra a indicação e avisa o financeiro uma vez por e-mail indicado."""
    email = normalizar(solicitacao.nome_gestor)
    registro, criado = GestorAutorizado.objects.get_or_create(
        email=email, defaults={"indicado_por": solicitacao.user}
    )
    if not criado:
        return registro
    _enviar(
        f"{empresa.atual().nome} - Confirmar novo gestor",
        (
            "Olá,\n\n"
            f"{solicitacao.user.email} indicou {email} como gestor na solicitação "
            f"#{solicitacao.pk}. Este e-mail ainda não é de um gestor.\n\n"
            "A solicitação só segue depois que você confirmar ou recusar em:\n"
            f"{url_publica(request, reverse('intra:gestores'))}"
        ),
        User.objects.filter(
            is_active=True,
            regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
        ).values_list("email", flat=True),
    )
    return registro


def avisar_devolucao(request, devolvidos):
    for sol in devolvidos:
        _enviar(
            f"{empresa.atual().nome} - Solicitação #{sol.pk} devolvida",
            (
                f"Olá,\n\nSua solicitação #{sol.pk} foi devolvida.\n\n"
                f"{MOTIVO_DEVOLUCAO}\n\nAcesse:\n"
                f"{url_publica(request, reverse('intra:meus_reembolsos'))}"
            ),
            [sol.user.email],
        )


def listar():
    """Linhas da tela de Gestores: a lista e quem já é gestor sem estar nela."""
    registros = list(GestorAutorizado.objects.select_related("indicado_por"))
    contas = {
        normalizar(u.email): u
        for u in User.objects.filter(
            Q(regras_usuario__role=RegraUsuario.ROLE_GESTOR)
            | Q(email__in=[r.email for r in registros])
        )
        .select_related("perfil_solicitante")
        .distinct()
        if u.email
    }
    na_lista = {r.email for r in registros}
    registros += [
        GestorAutorizado(email=email, situacao=GestorAutorizado.AUTORIZADO)
        for email in contas
        if email not in na_lista
    ]
    for r in registros:
        conta = contas.get(r.email)
        r.tem_conta = conta is not None
        r.nome = getattr(
            getattr(conta, "perfil_solicitante", None), "nome_solicitante", ""
        )
        r.aguardando = (
            0
            if r.situacao == GestorAutorizado.RECUSADO
            else pedidos_aguardando(r.email).count()
        )
    return sorted(registros, key=lambda r: r.email)
