"""Como alguém vira gestor (primeira aprovação).

Todo cadastro começa como solicitante. Há dois caminhos para virar gestor:

1. Lista prévia: o financeiro autoriza o e-mail antes ou depois do cadastro.
2. Indicação: um pedido aponta um aprovador que ainda não é gestor. O e-mail fica
   pendente até o financeiro confirmar, para ninguém aprovar o próprio gasto usando
   um segundo e-mail.
"""
import logging
from functools import partial

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from . import correio, empresa
from .enderecos import url_publica
from .models import (
    GestorAutorizado,
    HistoricoReembolso,
    RegraUsuario,
    SolicitacaoReembolso,
)
from .pessoas import CONTA_PARADA, segurar

logger = logging.getLogger(__name__)
User = get_user_model()

MOTIVO_DEVOLUCAO = (
    "O gestor indicado não foi confirmado pelo financeiro. "
    "Indique outra pessoa e reenvie."
)


SO_FINANCEIRO = "{} é do financeiro e já faz a segunda aprovação. Escolha outra pessoa como gestor."


class NaoPodeAutorizar(Exception):
    """O texto já serve para mostrar à pessoa."""


def normalizar(email):
    return (email or "").strip().lower()


def _tem_papel(email, papel):
    return RegraUsuario.objects.filter(
        user__email__iexact=normalizar(email), user__is_active=True, role=papel
    ).exists()


def _autorizado(email):
    return GestorAutorizado.objects.filter(email=normalizar(email), situacao=GestorAutorizado.AUTORIZADO).exists()


def pode_aprovar(email):
    """O e-mail já é de um gestor ou está na lista do financeiro. Só pela lista, quem é do financeiro não aprova."""
    return _tem_papel(email, RegraUsuario.ROLE_GESTOR) or (_autorizado(email) and not eh_so_financeiro(email))


def eh_so_financeiro(email):
    return _tem_papel(email, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO) and not _tem_papel(
        email, RegraUsuario.ROLE_GESTOR
    )


def _conta_so_do_financeiro(user):
    papeis = set(user.regras_usuario.values_list("role", flat=True))
    return RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO in papeis and RegraUsuario.ROLE_GESTOR not in papeis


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


def _abertos(emails):
    """Os pedidos em andamento que indicam estes e-mails, já normalizados, pelo nome ou pela conta."""
    return SolicitacaoReembolso.objects.annotate(
        indicado=Lower("nome_gestor"), da_conta=Lower("gestor__email")
    ).filter(Q(indicado__in=emails) | Q(da_conta__in=emails), pago=False, concluido=False)


def travar(*emails, pedidos=False):
    """Segura a situação destes e-mails na lista e, se pedido, as solicitações abertas que os indicam.

    Devolve {e-mail: registro}. Toda gravação segue a mesma ordem, para ninguém ficar esperando o outro:
    catálogo, lista de gestores, pedidos, contas.
    """
    registros = {}
    emails = sorted({normalizar(e) for e in emails} - {""})
    for email in emails:
        if connection.vendor == "postgresql":
            # O e-mail pode ainda não estar na lista nem ter conta: aí não há linha para segurar.
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [email])
        if _tem_papel(email, RegraUsuario.ROLE_GESTOR):
            # Gestor antigo, de antes da lista: sem registro não haveria o que segurar.
            novo, criou = GestorAutorizado.objects.get_or_create(
                email=email, defaults={"situacao": GestorAutorizado.AUTORIZADO}
            )
            # Criar pode ter esperado alguém excluir a pessoa ou trocar o e-mail dela.
            if criou and not _tem_papel(email, RegraUsuario.ROLE_GESTOR):
                novo.delete()
        registro = GestorAutorizado.objects.select_for_update().filter(email=email).first()
        if registro:
            registros[email] = registro
    if pedidos and emails:
        list(_abertos(emails).select_for_update(of=("self",)).order_by("pk"))
    return registros


def conceder_se_autorizado(user):
    """Quem está na lista já entra como gestor, menos quem é só do financeiro."""
    if normalizar(user.email) and _autorizado(user.email) and not _conta_so_do_financeiro(user):
        RegraUsuario.objects.get_or_create(user=user, role=RegraUsuario.ROLE_GESTOR)


def ligar_pedidos(user):
    """A conta assume os pedidos que já indicavam este e-mail, menos os dela: ninguém aprova o próprio."""
    if user.email:
        SolicitacaoReembolso.objects.filter(
            gestor=None, nome_gestor__iexact=user.email.strip()
        ).exclude(user=user).update(gestor=user)


def proprios_sem_gestor(user):
    """Pedidos abertos da pessoa que indicam o e-mail dela mesma. Acontece quando ela troca de e-mail."""
    S = SolicitacaoReembolso
    return list(S.objects.filter(
        user=user, gestor=None, nome_gestor__iexact=normalizar(user.email) or None, status_gestor=S.STATUS_PENDENTE
    ).order_by("pk").values_list("pk", flat=True)) if user.email else []


def aviso_dos_proprios(user):
    """O que dizer a quem trocou o e-mail, ou vazio."""
    pedidos = ", ".join(f"#{pk}" for pk in proprios_sem_gestor(user))
    return f"Falta outro gestor em {pedidos}: o e-mail indicado agora é o de quem pediu. Troque em Modificar." if pedidos else ""


def email_de_hoje(pk, email):
    """O pedido pago guarda o e-mail que o gestor tinha. Ao desfazer o pagamento, vale o que ele usa agora."""
    atual = SolicitacaoReembolso.objects.filter(
        pk=pk, nome_gestor__iexact=email, gestor__is_active=True
    ).values_list("gestor__email", flat=True).first() if email else ""
    return atual or email


def pedidos_aguardando(email):
    """Pedidos parados na primeira aprovação à espera deste e-mail."""
    S = SolicitacaoReembolso
    return S.objects.filter(
        Q(gestor__email__iexact=normalizar(email))
        | Q(gestor=None, nome_gestor__iexact=normalizar(email)),
        status_gestor=S.STATUS_PENDENTE,
    ).exclude(status=S.STATUS_RASCUNHO)


def _outras_contas(conta, email):
    """Contas antigas podem ter o e-mail repetido."""
    return User.objects.filter(email__iexact=normalizar(email)).exclude(pk=conta.pk)


def _outras_gestoras(conta, email):
    return _outras_contas(conta, email).filter(regras_usuario__role=RegraUsuario.ROLE_GESTOR)


def _eh_gestora(conta):
    return conta.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR).exists()


def lista_e_de_outra(conta, email):
    """O e-mail é repetido, e a autorização dele não é desta conta."""
    return _outras_gestoras(conta, email).exists() or not _leva_a_autorizacao(conta, email)


def _devolver_pedidos(conta, email):
    """Os pedidos abertos que indicavam o e-mail repetido e caíram nesta conta passam a quem é gestor e o usa."""
    S = SolicitacaoReembolso
    S.objects.filter(gestor=conta, nome_gestor__iexact=email, pago=False, concluido=False).exclude(
        aprovado_por_gestor=conta
    ).update(gestor=None)
    for gestora in _outras_gestoras(conta, email).filter(is_active=True).order_by("pk"):
        ligar_pedidos(gestora)  # a segunda só recebe os que são da primeira


def tirar_da_lista(conta):
    """A conta vai ser apagada. Devolve quantos pedidos de colegas esperavam por ela.

    Se houver algum, o e-mail continua em Gestores, sem autorização, para o financeiro decidir o que fazer com eles.
    """
    email = normalizar(conta.email)
    if not email:
        return 0
    if lista_e_de_outra(conta, email):
        _devolver_pedidos(conta, email)
        return pedidos_aguardando(email).filter(gestor=None).count()
    registro = GestorAutorizado.objects.filter(email=email)
    if esperam := pedidos_aguardando(email).count():
        GestorAutorizado.objects.get_or_create(email=email)
        registro.update(situacao=GestorAutorizado.PENDENTE, decidido_por=None, decidido_em=None)
    else:
        registro.delete()
    return esperam


def _segurar_contas(financeiro, email):
    if not segurar(financeiro, email):
        raise NaoPodeAutorizar(CONTA_PARADA)


def autorizar(email, financeiro):
    """Autoriza o e-mail. Devolve os pedidos que estavam esperando a confirmação."""
    email = normalizar(email)
    with transaction.atomic():
        registro = travar(email, pedidos=True).get(email) or GestorAutorizado.objects.get_or_create(email=email)[0]
        _segurar_contas(financeiro, email)
        if any(_conta_so_do_financeiro(conta) for conta in User.objects.filter(email__iexact=email)):  # ativa ou não
            raise NaoPodeAutorizar(SO_FINANCEIRO.format(email))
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
        travar(email, pedidos=True)
        _segurar_contas(financeiro, email)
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


def erro_na_troca(user, novo):
    """Por que o e-mail desta pessoa não pode mudar para o novo, ou vazio. Com a lista já travada."""
    antes = user.email
    if normalizar(antes) == normalizar(novo):
        return ""
    if _autorizado(novo) and _conta_so_do_financeiro(user):
        return (
            "Este e-mail está autorizado como gestor, e quem é do financeiro já faz a segunda aprovação. "
            "Remova-o em Gestores antes de trocar."
        )
    if not _leva_a_autorizacao(user, antes):
        return ""
    situacoes = dict(
        GestorAutorizado.objects.filter(email__in=(normalizar(antes), normalizar(novo))).values_list("email", "situacao")
    )
    if situacoes.get(normalizar(novo)) == GestorAutorizado.RECUSADO and situacoes.get(normalizar(antes)) in (
        GestorAutorizado.AUTORIZADO, GestorAutorizado.PENDENTE
    ):
        return "O financeiro não autorizou este e-mail como gestor. Autorize em Gestores antes de trocar."
    return ""


def _leva_a_autorizacao(user, antes):
    """Quem é gestor leva. Quem não é só leva se nenhuma outra conta usa o e-mail."""
    return _eh_gestora(user) or not _outras_contas(user, antes).exists()


def trocar_email(user, antes):
    """A autorização e os pedidos abertos acompanham a pessoa. Devolve os que passaram a esperar por ela.

    Com a lista e os pedidos dos dois e-mails travados. O e-mail antigo sai da lista: quem abrisse uma conta
    com ele entraria como gestor. Conta de administrador pode ficar sem e-mail, e vazio não entra na lista.
    """
    antes, novo = normalizar(antes), normalizar(user.email)
    leva = not antes or _leva_a_autorizacao(user, antes)
    antigo = GestorAutorizado.objects.filter(email=antes).first() if antes and leva else None
    fica = bool(antes) and _outras_gestoras(user, antes).exists()  # duas gestoras: a outra continua autorizada
    if not leva:
        _devolver_pedidos(user, antes)
    if antigo and (antigo.situacao == GestorAutorizado.PENDENTE or (
        antigo.situacao == GestorAutorizado.AUTORIZADO
        and not _conta_so_do_financeiro(user)
    )):
        atual = GestorAutorizado.objects.filter(email=novo).first()
        if not novo:
            if not fica:
                antigo.delete()
        elif not atual and fica:
            GestorAutorizado.objects.create(
                email=novo, situacao=antigo.situacao, indicado_por=antigo.indicado_por,
                decidido_por=antigo.decidido_por, decidido_em=antigo.decidido_em, aviso_saiu=antigo.aviso_saiu,
            )
        elif not atual:
            antigo.email = novo
            antigo.save(update_fields=["email"])
        else:
            if antigo.situacao == GestorAutorizado.AUTORIZADO:
                atual.situacao = GestorAutorizado.AUTORIZADO
                atual.decidido_por, atual.decidido_em = antigo.decidido_por, antigo.decidido_em
                atual.save()
            if not fica:
                antigo.delete()
    if not novo:
        return []
    S = SolicitacaoReembolso
    if antes:
        if leva and not fica:  # os que tinham caído em outra conta com o mesmo e-mail e sem o papel
            for outra in _outras_contas(user, antes):
                _devolver_pedidos(outra, antes)
        if leva and fica:  # os sem conta ficam com a outra, que continua com o e-mail; o que ela não puder, vem
            for gestora in _outras_gestoras(user, antes).filter(is_active=True).order_by("pk"):
                ligar_pedidos(gestora)
        dela = Q(gestor=user) | Q(gestor=None) if leva else Q(gestor=user)
        S.objects.filter(dela, nome_gestor__iexact=antes, pago=False, concluido=False).update(nome_gestor=novo)
    sem_conta = list(pedidos_aguardando(novo).filter(gestor=None).exclude(user=user).values_list("pk", flat=True))
    conceder_se_autorizado(user)
    ligar_pedidos(user)
    return list(S.objects.filter(pk__in=sem_conta).select_related("user")) if pode_aprovar(novo) else []


def _enviar(assunto, texto, para):
    """Devolve se saiu."""
    para = [e for e in para if e]
    if not para:
        return False
    try:
        send_mail(assunto, texto, settings.DEFAULT_FROM_EMAIL, para)
        return True
    except Exception:
        # O registro já está gravado e aparece na tela de Gestores.
        logger.exception("Falha ao enviar e-mail: %s", assunto)
        correio.nao_saiu()
        return False


def pedir_confirmacao(request, solicitacao):
    """Registra a indicação e avisa o financeiro uma vez por e-mail indicado. Se o aviso não saiu, tenta na próxima."""
    email = normalizar(solicitacao.nome_gestor)
    registro, _ = GestorAutorizado.objects.get_or_create(
        email=email, defaults={"indicado_por": request.user}
    )
    if registro.aviso_saiu or registro.situacao != GestorAutorizado.PENDENTE:
        return registro
    saiu = _enviar(
        f"{empresa.atual().nome} - Confirmar novo gestor",
        (
            "Olá,\n\n"
            f"{request.user.email} indicou {email} como gestor na solicitação "
            f"#{solicitacao.pk}. Este e-mail ainda não é de um gestor.\n\n"
            "A solicitação só segue depois que você confirmar ou recusar em:\n"
            f"{url_publica(request, reverse('intra:gestores'))}"
        ),
        User.objects.filter(
            is_active=True,
            regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
        ).values_list("email", flat=True),
    )
    if saiu:
        GestorAutorizado.objects.filter(pk=registro.pk).update(aviso_saiu=True)
    return registro


def avisar_devolucao(request, devolvidos):
    correio.mandar([partial(_avisar_devolucao, request, sol) for sol in devolvidos])


def _avisar_devolucao(request, sol):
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
        r.desativada = conta is not None and not conta.is_active
        r.do_financeiro = conta is not None and conta.is_active and eh_so_financeiro(r.email)
        r.nome = getattr(
            getattr(conta, "perfil_solicitante", None), "nome_solicitante", ""
        )
        r.aguardando = (
            0
            if r.situacao == GestorAutorizado.RECUSADO
            else pedidos_aguardando(r.email).count()
        )
    return sorted(registros, key=lambda r: r.email)
