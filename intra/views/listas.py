"""Listas de pedidos de cada papel."""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.timezone import localtime

from .. import empresa, situacao
from ..catalogo import _tipos_despesa_choices, CENTROS_CUSTO
from ..comum import _is_gestor, _is_gestor_simples
from ..decisoes import processar_pagamentos_programados
from ..filtros import (
    Filtros, NOMES_DOS_STATUS, q_concluido, q_em_processo, q_rejeitado, STATUS_EM_PROCESSO,
)
from ..formulario import _pode_editar_solicitacao_reembolso
from ..models import SolicitacaoReembolso
from ..pedido_assinatura import (
    _consulta_docusign_sem_cache,
    _get_status_assinatura_docusign_parallel,
)
from ..situacao import _get_status_descritivo

# As três listas da tela de últimos reembolsos e as opções do filtro de situação em cada uma.
ABAS = {"em-processo": "Em processo", "concluidos": "Concluídos", "rejeitados": "Rejeitados"}
STATUS_POR_ABA = {
    "em-processo": STATUS_EM_PROCESSO,
    "concluidos": (SolicitacaoReembolso.STATUS_CONCLUIDO,),
    "rejeitados": (SolicitacaoReembolso.STATUS_REJEITADO,),
}


@login_required
def meus_reembolsos(request):
    """Lista de solicitações de reembolso do usuário."""
    pedidos = SolicitacaoReembolso.objects.filter(user=request.user).prefetch_related("itens").order_by("-criado_em")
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
        sol.pode_corrigir = sol.status_descritivo != "rascunho" and _pode_editar_solicitacao_reembolso(sol)

    return render(request, "intra/meus_reembolsos.html", {"page_obj": page_obj, "pedidos": solicitacoes})


def _preparar(sol, campo_decisao):
    """Acrescenta ao pedido o que as tabelas mostram."""
    def em_brasilia(data):
        return localtime(data) if data else None

    sol.criado_em_brasilia = em_brasilia(sol.criado_em)
    sol.aprovado_em_brasilia = em_brasilia(getattr(sol, campo_decisao))
    sol.concluido_em_brasilia = em_brasilia(sol.concluido_em)
    perfil = getattr(sol.user, "perfil_solicitante", None)
    sol.nome_solicitante = (perfil.nome_solicitante if perfil else "") or ""
    sol.email_solicitante = sol.user.email or sol.user.username or "—"
    sol.status_descritivo = _get_status_descritivo(sol)


def _listar(request, pedidos_por_aba, campo_decisao):
    """Tela com três listas: em processo, concluídos e rejeitados. Só a escolhida é montada.

    `pedidos_por_aba` diz quais pedidos entram em cada uma; `campo_decisao` é a data em
    que o papel desta tela decidiu.
    """
    filtros = Filtros.de(request.GET)
    atual = request.GET.get("tabela_atual")
    if atual not in ABAS:
        atual = "em-processo"
    campo_data = {"em-processo": "criado_em", "rejeitados": campo_decisao, "concluidos": "concluido_em"}

    consultas = {
        aba: SolicitacaoReembolso.objects.filter(
            pedidos_por_aba[aba] & filtros.q(campo_data=campo_data[aba]) & filtros.q_tipo()
        )
        for aba in ABAS
    }
    # O filtro de situação vale só para a lista que a pessoa está vendo.
    if filtros.status not in ("", *STATUS_POR_ABA[atual]):
        consultas[atual] = consultas[atual].none()
    elif filtros.status and atual != "rejeitados":
        consultas[atual] = consultas[atual].filter(status=filtros.status)

    pagina = Paginator(
        consultas[atual].select_related("user").prefetch_related("user__perfil_solicitante").order_by(
            f"-{campo_data[atual]}"
        ),
        10,
    ).get_page(request.GET.get("page"))
    versoes = {}
    if atual == "em-processo":
        versoes = situacao.versoes(pagina.object_list.values_list("pk", flat=True))
    pedidos = list(pagina)
    if atual == "em-processo":
        status_docusign_map = _get_status_assinatura_docusign_parallel(
            pedidos, use_cache=not _consulta_docusign_sem_cache(request)
        )
    for sol in pedidos:
        _preparar(sol, campo_decisao)
        sol.data_da_lista = {
            "em-processo": sol.criado_em_brasilia,
            "rejeitados": sol.aprovado_em_brasilia,
            "concluidos": sol.concluido_em_brasilia,
        }[atual]
        if atual == "em-processo":
            sol.versao = versoes.get(sol.pk, "")
            sol.pode_pagar = (
                sol.status_gestor == sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
                and not empresa.bloqueia_proprio_pedido(request.user, sol)
            )
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            sol.pode_pedir_assinatura = sol.pago and (
                not sol.envelope_id_docusign or (sol.status_docusign or "").lower() in ("declined", "voided")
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
            for aba, nome in ABAS.items()
        ],
        "filtros": filtros.como_dict(),
        "active_filter_badges": filtros.etiquetas(),
        "status_choices": [(status, NOMES_DOS_STATUS[status]) for status in STATUS_POR_ABA[atual]],
        "centros_custo": CENTROS_CUSTO,
        "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
    })


@login_required
def ultimos_reembolsos(request):
    """Pedidos que passaram pelo financeiro."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)

    processar_pagamentos_programados(request)
    return _listar(
        request,
        {"em-processo": q_em_processo(), "rejeitados": q_rejeitado(), "concluidos": q_concluido()},
        campo_decisao="aprovado_em_gestor_admin",
    )


@login_required
def ultimos_reembolsos_gestor(request):
    """Pedidos decididos por este gestor."""
    if not _is_gestor_simples(request.user):
        return HttpResponse("Acesso restrito a Gestores.", status=403)

    meus = Q(aprovado_por_gestor=request.user)
    rejeitado = Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
    return _listar(
        request,
        {
            "em-processo": meus & ~rejeitado & ~q_concluido(),
            "rejeitados": meus & rejeitado,
            "concluidos": meus & q_concluido(),
        },
        campo_decisao="aprovado_em_gestor",
    )
