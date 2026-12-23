"""Listas de pedidos de cada papel."""
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.timezone import localtime

from ..catalogo import _tipos_despesa_choices, CENTROS_CUSTO
from ..comum import _is_gestor, _is_gestor_simples
from ..decisoes import processar_pagamentos_programados
from ..filtros import Filtros, NENHUM, q_concluido, q_em_processo, q_rejeitado
from ..models import SolicitacaoReembolso
from ..pedido_assinatura import (
    _consulta_docusign_sem_cache,
    _get_status_assinatura_docusign_parallel,
)
from ..situacao import _get_status_descritivo

# Opções do filtro de status em cada tabela.
STATUS_POR_TABELA = {
    "concluidos": [(SolicitacaoReembolso.STATUS_CONCLUIDO, "Concluído")],
    "rejeitados": [(SolicitacaoReembolso.STATUS_REJEITADO, "Rejeitado")],
    "em-processo": [
        (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, "Aprovado - Aguardando pagamento"),
        (SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, "Solicitação aprovada - Pagamento agendado"),
        (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, "Pago - Aguardando assinaturas"),
    ],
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

    return render(request, "intra/meus_reembolsos.html", {"page_obj": page_obj})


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


def _listar(request, template, tabelas, campo_decisao):
    """Tela com três tabelas: em processo, rejeitados e concluídos.

    `tabelas` diz quais pedidos entram em cada uma; `campo_decisao` é a data em
    que o papel desta tela decidiu.
    """
    filtros = Filtros.de(request.GET)
    tabela_atual = request.GET.get("tabela_atual", "em-processo")
    if tabela_atual not in STATUS_POR_TABELA:
        tabela_atual = "em-processo"

    contexto = {}
    for tabela, campo_data in (
        ("em-processo", "criado_em"),
        ("rejeitados", campo_decisao),
        ("concluidos", "concluido_em"),
    ):
        q = tabelas[tabela] & filtros.q(campo_data=campo_data) & filtros.q_tipo()
        # O filtro de status vale só para a tabela que a pessoa está vendo.
        if filtros.status and tabela == tabela_atual:
            opcoes = dict(STATUS_POR_TABELA[tabela])
            if tabela != "rejeitados":
                q &= Q(status=filtros.status)
            if filtros.status not in opcoes:
                q = NENHUM
        pedidos = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(q).order_by(f"-{campo_data}")
        nome = tabela.replace("-", "_")
        pagina = Paginator(pedidos, 10).get_page(request.GET.get(f"page_{nome}"))
        contexto[f"page_obj_{nome}"] = pagina
        contexto[nome] = list(pagina)

    status_docusign_map = _get_status_assinatura_docusign_parallel(
        contexto["em_processo"],
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    for sol in contexto["em_processo"] + contexto["rejeitados"] + contexto["concluidos"]:
        _preparar(sol, campo_decisao)
    for sol in contexto["em_processo"]:
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        sol.pode_marcar_pago = sol.status == SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO and not sol.pago
        sol.pode_reenviar_docusign = bool(
            sol.pago
            and (sol.envelope_id_docusign or "").strip()
            and (sol.status_docusign or "").lower() not in ("completed", "signed", "voided", "declined")
        )

    return render(request, template, {
        **contexto,
        "tabela_atual": tabela_atual,
        "tela": {
            "emProcesso": len(contexto["em_processo"]),
            "concluidos": len(contexto["concluidos"]),
            "rejeitados": len(contexto["rejeitados"]),
        },
        "filtros": filtros.como_dict(),
        "active_filter_badges": filtros.etiquetas(),
        "status_choices": STATUS_POR_TABELA[tabela_atual],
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
        "intra/ultimos_reembolsos.html",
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
        "intra/ultimos_reembolsos_gestor.html",
        {
            "em-processo": meus & ~rejeitado & ~q_concluido(),
            "rejeitados": meus & rejeitado,
            "concluidos": meus & q_concluido(),
        },
        campo_decisao="aprovado_em_gestor",
    )
