"""Dashboard do financeiro."""
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.timezone import localdate, localtime

from .. import painel
from ..catalogo import _tipos_despesa_choices
from ..comum import _is_gestor
from ..filtros import Filtros, NOMES_DOS_STATUS, centros_de_custo, situacoes, STATUS_EM_PROCESSO
from ..models import ItemReembolso, SolicitacaoReembolso
from ..pessoas import nome_de
from ..situacao import _get_status_descritivo, etiqueta

STATUS_DASHBOARD = [
    (status, NOMES_DOS_STATUS[status])
    for status in ("concluido", "em_processo", SolicitacaoReembolso.STATUS_REJEITADO, *STATUS_EM_PROCESSO)
]


def _primeira(areas, campo):
    """A área que lidera na medida, se passar de zero."""
    maior = max(areas, key=lambda area: area[campo], default=None)
    return maior if maior and maior[campo] > 0 else None


@login_required
def dashboard_gestor(request):
    """Números de reembolso para o financeiro."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")

    filtros = Filtros.de(request.GET)
    dados = painel.calcular(filtros)
    areas = dados["areas"]
    etiquetas = filtros.etiquetas()
    fim_do_mes_passado = localdate().replace(day=1) - timedelta(days=1)
    return render(request, "intra/dashboard_gestor.html", {
        **dados,
        **dados["numeros"],
        "area_mais_concluidos": _primeira(areas, "concluido_count"),
        "area_mais_rejeitados": _primeira(areas, "rejeitado_count"),
        "area_maior_taxa_rejeicao": _primeira(areas, "taxa_rejeicao"),
        "areas_por_rejeicao": sorted(areas, key=lambda area: area["taxa_rejeicao"], reverse=True),
        "filtros": filtros.como_dict(),
        "periodo": ", ".join(e["texto"].lower() for e in etiquetas if e["campo"] in ("data_inicio", "data_fim")),
        "active_filter_badges": etiquetas,
        "mes_passado": (fim_do_mes_passado.replace(day=1), fim_do_mes_passado),
        "centros_custo": centros_de_custo(),
        "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
        "status_choices": STATUS_DASHBOARD,
        "tela": {
            **{campo: dados[campo] for campo in ("numeros", "areas", "etapas", "meses", "tipos")},
            "filtros": filtros.como_dict(),
            "descricao": " | ".join(e["texto"] for e in etiquetas) or "Todos os pedidos",
            "urlExportPptx": reverse("intra:dashboard_export_pptx"),
            "urlExportExcel": reverse("intra:dashboard_export_excel"),
            "urlContador": reverse("intra:dashboard_contador"),
            "urlRelatorio": reverse("intra:dashboard_relatorio"),
            "urlSolicitacoesJson": reverse("intra:dashboard_solicitacoes_json"),
        },
    })


# Janela do dashboard: situação, data mostrada e ordem.
_JANELA = {
    "concluidos": ("concluido", "concluido_em"),
    "em_processo": ("em_processo", "criado_em"),
    "rejeitados": ("rejeitado", "aprovado_em_gestor_admin"),
}


@login_required
def dashboard_solicitacoes_json(request):
    """Os pedidos que formam um número do dashboard, para a janela que abre ao clicar nele."""
    if not _is_gestor(request.user):
        return JsonResponse({"error": "Acesso restrito a Gestores Administrativos."}, status=403)

    filtros = Filtros.de(request.GET)
    pedidos = SolicitacaoReembolso.objects.select_related("user__perfil_solicitante").filter(
        filtros.q() & filtros.q_tipo()
    )
    por_situacao = situacoes(filtros.status)
    situacao, campo_data = _JANELA.get(request.GET.get("status_type"), ("", "criado_em"))
    if situacao:
        pedidos = pedidos.filter(por_situacao[situacao])
    else:
        pedidos = pedidos.filter(por_situacao["concluido"] | por_situacao["em_processo"] | por_situacao["rejeitado"])

    pagina = Paginator(
        pedidos.order_by(F(campo_data).desc(nulls_last=True), "-criado_em", "-pk"), 10
    ).get_page(request.GET.get("page"))
    do_tipo = {}
    if filtros.tipo_despesa:  # como no número clicado, só o valor dos itens do tipo
        do_tipo = dict(
            ItemReembolso.objects.filter(solicitacao__in=list(pagina), tipo_despesa=filtros.tipo_despesa)
            .values_list("solicitacao").annotate(Sum("valor"))
        )
    solicitacoes = [
        {
            "pk": sol.pk,
            "nome_solicitante": nome_de(sol.user),
            "data_exibicao": localtime(getattr(sol, campo_data) or sol.criado_em).strftime("%d/%m/%Y %H:%M"),
            "centro_custo": sol.centro_custo or "-",
            "valor_total": float(do_tipo.get(sol.pk, sol.valor_total)),
            "situacao": etiqueta(_get_status_descritivo(sol)),
        }
        for sol in pagina
    ]

    return JsonResponse({
        "solicitacoes": solicitacoes,
        "total": pagina.paginator.count,
        "page": pagina.number,
        "num_pages": pagina.paginator.num_pages,
        "has_previous": pagina.has_previous(),
        "has_next": pagina.has_next(),
        "previous_page_number": pagina.previous_page_number() if pagina.has_previous() else None,
        "next_page_number": pagina.next_page_number() if pagina.has_next() else None,
    })
