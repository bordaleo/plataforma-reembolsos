"""Listas de pedidos de cada papel."""
from functools import reduce
from operator import or_

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Case, F, Q, When
from django.shortcuts import render
from django.utils.timezone import localtime

from .. import empresa, privacidade, situacao
from ..catalogo import _tipos_despesa_choices
from ..comum import _is_gestor, _is_gestor_simples
from ..decisoes import processar_pagamentos_programados
from ..filtros import (
    Filtros, NOMES_DOS_STATUS, centros_de_custo, q_concluido, q_em_processo, q_rejeitado, q_status, STATUS_EM_PROCESSO,
)
from ..formulario import _pode_editar_solicitacao_reembolso
from ..models import SolicitacaoReembolso
from ..pedido_assinatura import (
    _consulta_docusign_sem_cache,
    _get_status_assinatura_docusign_parallel,
)
from ..situacao import _get_status_descritivo

# As listas da tela de últimos reembolsos e as opções do filtro de situação em cada uma.
ABAS = {"em-processo": "Em processo", "concluidos": "Concluídos", "rejeitados": "Rejeitados"}
PELO_GESTOR = "rejeitados-gestor"  # só o financeiro a tem. Também o devolvido por gestor não confirmado
ABAS_DO_FINANCEIRO = {**ABAS, "rejeitados": "Rejeitados pelo financeiro", PELO_GESTOR: "Rejeitados na etapa do gestor"}
STATUS_POR_ABA = {
    "em-processo": STATUS_EM_PROCESSO,
    "concluidos": (SolicitacaoReembolso.STATUS_CONCLUIDO,),
    "rejeitados": (SolicitacaoReembolso.STATUS_REJEITADO,),
    PELO_GESTOR: (SolicitacaoReembolso.STATUS_REJEITADO,),
}

# Quem assina cada pedido: a situação do envelope confere o nome e o e-mail de agora.
PESSOAS = ("user__perfil_solicitante", "gestor__perfil_solicitante", "aprovado_por_gestor__perfil_solicitante")


@login_required
def meus_reembolsos(request):
    """Lista de solicitações de reembolso do usuário."""
    pedidos = SolicitacaoReembolso.objects.filter(user=request.user).select_related(*PESSOAS).prefetch_related(
        "itens"
    ).order_by("-criado_em")
    page_obj = Paginator(pedidos, 10).get_page(request.GET.get("page"))
    solicitacoes = list(page_obj)

    # Só pedidos aprovados pelo financeiro podem ter documento no DocuSign.
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        [s for s in solicitacoes if s.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO],
        use_cache=not _consulta_docusign_sem_cache(request),
    )

    for sol in solicitacoes:
        sol.criado_em_brasilia = localtime(sol.criado_em)
        codigos = dict.fromkeys(item.cod_despesa for item in sol.itens.all() if item.cod_despesa)
        sol.codigos_despesa = ", ".join(codigos) or "—"
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        if sol.status_docusign_info:
            sol.status_docusign = sol.status_docusign_info.get("status", sol.status_docusign)
        sol.status_descritivo = _get_status_descritivo(sol)
        sol.apaga_em = privacidade.apaga_em(sol)
        sol.pode_corrigir = sol.status_descritivo != "rascunho" and _pode_editar_solicitacao_reembolso(sol)

    return render(request, "intra/meus_reembolsos.html", {"page_obj": page_obj, "pedidos": solicitacoes})


# A data da recusa é a de quem recusou.
REJEITADO_EM = Case(When(q_rejeitado(), then="aprovado_em_gestor_admin"), default="aprovado_em_gestor")


def _preparar(sol):
    """Acrescenta ao pedido o que as tabelas mostram."""
    sol.criado_em_brasilia = localtime(sol.criado_em)
    perfil = getattr(sol.user, "perfil_solicitante", None)
    sol.nome_solicitante = (perfil.nome_solicitante if perfil else "") or ""
    sol.email_solicitante = sol.user.email or sol.user.username or "—"
    sol.status_descritivo = _get_status_descritivo(sol)


def _listar(request, abas, pedidos_por_aba):
    """Tela com uma lista por aba. Só a escolhida é montada.

    `pedidos_por_aba` diz quais pedidos entram em cada uma.
    """
    filtros = Filtros.de(request.GET)
    atual = request.GET.get("tabela_atual")
    if atual not in abas:
        atual = "em-processo"
    campo_data = {
        "em-processo": "criado_em", "rejeitados": "rejeitado_em", PELO_GESTOR: "rejeitado_em",
        "concluidos": "concluido_em",
    }

    consultas = {
        aba: SolicitacaoReembolso.objects.annotate(rejeitado_em=REJEITADO_EM).filter(
            pedidos_por_aba[aba] & filtros.q(campo_data=campo_data[aba]) & filtros.q_tipo()
        )
        for aba in abas
    }
    # O filtro de situação vale só para a lista que a pessoa está vendo.
    if filtros.status not in ("", *STATUS_POR_ABA[atual]):
        consultas[atual] = consultas[atual].none()
    elif filtros.status and atual not in ("rejeitados", PELO_GESTOR):
        consultas[atual] = consultas[atual].filter(q_status(filtros.status))

    pagina = Paginator(
        consultas[atual].select_related(*PESSOAS).order_by(
            F(campo_data[atual]).desc(nulls_last=True), "-pk"
        ),
        10,
    ).get_page(request.GET.get("page"))
    versoes = {}
    if atual == "em-processo" and _is_gestor(request.user):  # só o financeiro age por estas listas
        versoes = situacao.versoes(pagina.object_list.values_list("pk", flat=True))
    pedidos = list(pagina)
    if atual == "em-processo":
        status_docusign_map = _get_status_assinatura_docusign_parallel(
            pedidos, use_cache=not _consulta_docusign_sem_cache(request)
        )
    for sol in pedidos:
        _preparar(sol)
        sol.data_da_lista = getattr(sol, campo_data[atual])
        if atual == "em-processo":
            sol.versao = versoes.get(sol.pk, "")
            sol.pode_pagar = (
                sol.status_gestor == sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
                and not empresa.bloqueia_proprio_pedido(request.user, sol)
            )
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            sol.pode_pedir_assinatura = sol.pago and (
                not sol.envelope_id_docusign or bool((sol.status_docusign_info or {}).get("aviso"))
            )
            sol.pode_reenviar_docusign = bool(
                sol.pago
                and (sol.envelope_id_docusign or "").strip()
                and (sol.status_docusign or "").lower() not in ("completed", "signed", "voided", "declined")
            )

    return render(request, "intra/historico.html", {
        "pedidos": pedidos,
        "pagina": pagina,
        "tabela_atual": atual,
        "abas": [
            {"id": aba, "nome": nome, "total": pagina.paginator.count if aba == atual else consultas[aba].count()}
            for aba, nome in abas.items()
        ],
        "filtros": filtros.como_dict(),
        "active_filter_badges": filtros.etiquetas(),
        "status_choices": [(status, NOMES_DOS_STATUS[status]) for status in STATUS_POR_ABA[atual]],
        "centros_custo": centros_de_custo(reduce(or_, pedidos_por_aba.values())),
        "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
    })


@login_required
def ultimos_reembolsos(request):
    """Pedidos que passaram pelo financeiro."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")

    processar_pagamentos_programados(request)
    recusado_pelo_gestor = Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
    return _listar(
        request,
        ABAS_DO_FINANCEIRO,
        {
            "em-processo": q_em_processo(), "rejeitados": q_rejeitado(), "concluidos": q_concluido(),
            PELO_GESTOR: recusado_pelo_gestor & ~q_em_processo() & ~q_rejeitado() & ~q_concluido(),
        },
    )


@login_required
def ultimos_reembolsos_gestor(request):
    """Pedidos decididos por este gestor."""
    if not _is_gestor_simples(request.user):
        raise PermissionDenied("Acesso restrito a Gestores.")

    # A correção que o dono ainda não enviou não é para o gestor ver.
    meus = Q(aprovado_por_gestor=request.user) & ~Q(status=SolicitacaoReembolso.STATUS_RASCUNHO)
    rejeitado = Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO) | q_rejeitado()
    return _listar(
        request,
        ABAS,
        {
            "em-processo": meus & ~rejeitado & ~q_concluido(),
            "rejeitados": meus & rejeitado,
            "concluidos": meus & q_concluido(),
        },
    )
