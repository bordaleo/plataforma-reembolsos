"""Dashboard do financeiro."""
import json
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.timezone import localtime

from ..catalogo import _tipos_despesa_choices, _tipos_despesa_labels, CENTROS_CUSTO
from ..comum import _is_gestor
from ..filtros import Filtros, q_concluido, q_em_processo, q_rejeitado, situacoes
from ..models import ItemReembolso, SolicitacaoReembolso
from ..situacao import _get_status_descritivo

STATUS_DASHBOARD = [
    ("", "Todos"),
    ("concluido", "Concluído"),
    ("em_processo", "Em Processo"),
    (SolicitacaoReembolso.STATUS_REJEITADO, "Rejeitado"),
    (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, "Aguardando Pagamento"),
    (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, "Pago - Aguardando Assinaturas"),
]


class _Recorte:
    """De onde saem os números: dos pedidos ou, com tipo de despesa escolhido, só dos itens dele."""

    def __init__(self, filtros):
        self.filtros = filtros
        if filtros.tipo_despesa:
            self.prefixo, self.valor, self.pedido = "solicitacao__", "valor", "solicitacao"
            base = ItemReembolso.objects.filter(tipo_despesa=filtros.tipo_despesa)
        else:
            self.prefixo, self.valor, self.pedido = "", "valor_total", "id"
            base = SolicitacaoReembolso.objects.all()
        self.consulta = base.filter(filtros.q(self.prefixo))
        self.situacoes = situacoes(filtros.status, self.prefixo)

    def por_area(self, situacao):
        campo = f"{self.prefixo}centro_custo"
        linhas = self.consulta.filter(self.situacoes[situacao]).values(campo).annotate(
            total=Sum(self.valor), quantos=Count(self.pedido, distinct=True)
        ).order_by("-total")
        return {linha[campo]: (linha["total"], linha["quantos"]) for linha in linhas}

    def por_mes(self):
        consulta = self.consulta
        if not self.filtros.tem_inicio:
            um_ano_atras = timezone.now() - timedelta(days=365)
            consulta = consulta.filter(**{f"{self.prefixo}criado_em__gte": um_ano_atras})
        return consulta.annotate(mes=TruncMonth(f"{self.prefixo}criado_em")).values("mes").annotate(
            **{f"valor_{nome}": Sum(self.valor, filter=q) for nome, q in self.situacoes.items()}
        ).order_by("mes")


def _estatisticas_por_area(por_area):
    """Uma linha por centro de custo, do maior valor para o menor."""
    nomes = dict(CENTROS_CUSTO)
    linhas = []
    for centro in dict.fromkeys(c for grupo in por_area.values() for c in grupo):
        linha = {"centro": centro, "centro_label": nomes.get(centro, centro)}
        for situacao in ("concluido", "rejeitado", "em_processo"):
            total, quantos = por_area[situacao].get(centro, (0, 0))
            linha[f"{situacao}_total"] = float(total)
            linha[f"{situacao}_count"] = quantos
        linha["total_geral"] = linha["concluido_total"] + linha["rejeitado_total"] + linha["em_processo_total"]
        linha["count_geral"] = linha["concluido_count"] + linha["rejeitado_count"] + linha["em_processo_count"]
        linha["taxa_aprovacao"] = _porcento(linha["concluido_count"], linha["count_geral"])
        linha["taxa_rejeicao"] = _porcento(linha["rejeitado_count"], linha["count_geral"])
        linha["taxa_em_processo"] = _porcento(linha["em_processo_count"], linha["count_geral"])
        linhas.append(linha)
    return sorted(linhas, key=lambda linha: linha["total_geral"], reverse=True)


def _porcento(parte, todo):
    return round(parte / todo * 100, 2) if todo else 0


def _rankings(areas):
    """A mesma tabela em três ordens, e o primeiro lugar de cada uma (se passar de zero)."""
    contexto = {}
    for campo, ordem, primeiro in (
        ("concluido_count", "concluidos", "area_mais_concluidos"),
        ("rejeitado_count", "rejeitados", "area_mais_rejeitados"),
        ("taxa_rejeicao", "taxa_rejeicao", "area_maior_taxa_rejeicao"),
    ):
        ordenadas = sorted(areas, key=lambda area: area[campo], reverse=True)
        contexto[f"areas_ordenadas_{ordem}"] = ordenadas
        contexto[f"areas_ordenadas_{ordem}_json"] = json.dumps(ordenadas)
        contexto[primeiro] = ordenadas[0] if ordenadas and ordenadas[0][campo] > 0 else None
    return contexto


def _gastos_por_tipo(filtros):
    """Valor por tipo de despesa. Sem status escolhido, conta só o que foi concluído."""
    escolhidas = situacoes(filtros.status or "concluido", "solicitacao__")
    itens = ItemReembolso.objects.filter(filtros.q("solicitacao__"))
    if filtros.tipo_despesa:
        itens = itens.filter(tipo_despesa=filtros.tipo_despesa)
    itens = itens.filter(escolhidas["concluido"] | escolhidas["em_processo"] | escolhidas["rejeitado"])
    nomes = _tipos_despesa_labels()
    return [
        {"tipo": nomes.get(linha["tipo_despesa"], linha["tipo_despesa"]), "valor": float(linha["total"])}
        for linha in itens.values("tipo_despesa").annotate(total=Sum("valor")).order_by("-total")
    ]


@login_required
def dashboard_gestor(request):
    """Números de reembolso para o financeiro."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)

    filtros = Filtros.de(request.GET)
    recorte = _Recorte(filtros)
    por_area = {situacao: recorte.por_area(situacao) for situacao in recorte.situacoes}
    totais = {s: sum(total for total, _ in areas.values()) for s, areas in por_area.items()}
    quantos = {s: sum(quantos for _, quantos in areas.values()) for s, areas in por_area.items()}
    total_geral_count = sum(quantos.values())

    areas = _estatisticas_por_area(por_area)
    meses = list(recorte.por_mes())
    gastos_por_tipo = _gastos_por_tipo(filtros)

    return render(request, "intra/dashboard_gestor.html", {
        **{f"total_{situacao}": float(total) for situacao, total in totais.items()},
        **{f"count_{situacao}": quantidade for situacao, quantidade in quantos.items()},
        "total_geral_valor": float(sum(totais.values())),
        "total_geral_count": total_geral_count,
        "taxa_aprovacao": _porcento(quantos["concluido"], total_geral_count),
        "taxa_rejeicao": _porcento(quantos["rejeitado"], total_geral_count),
        "taxa_em_processo": _porcento(quantos["em_processo"], total_geral_count),
        # Filtros
        "filtros": filtros.como_dict(),
        "active_filter_badges": filtros.etiquetas(),
        "centro_label": dict(CENTROS_CUSTO).get(filtros.centro_custo, ""),
        "centros_custo": CENTROS_CUSTO,
        "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
        "status_choices": STATUS_DASHBOARD,
        # Por centro de custo
        "estatisticas_por_area": areas,
        "estatisticas_por_area_json": json.dumps(areas),
        "areas_labels_json": json.dumps([area["centro_label"] for area in areas]),
        "areas_concluidos_json": json.dumps([area["concluido_total"] for area in areas]),
        "areas_rejeitados_json": json.dumps([area["rejeitado_total"] for area in areas]),
        "areas_em_processo_json": json.dumps([area["em_processo_total"] for area in areas]),
        **_rankings(areas),
        # Por mês
        "reembolsos_por_mes": bool(meses),
        "meses_labels_json": json.dumps([localtime(mes["mes"]).strftime("%m/%Y") for mes in meses]),
        "meses_concluidos_json": json.dumps([float(mes["valor_concluido"] or 0) for mes in meses]),
        "meses_rejeitados_json": json.dumps([float(mes["valor_rejeitado"] or 0) for mes in meses]),
        "meses_em_processo_json": json.dumps([float(mes["valor_em_processo"] or 0) for mes in meses]),
        # Por tipo de despesa
        "gastos_por_tipo": gastos_por_tipo,
        "tipos_labels_json": json.dumps([gasto["tipo"] for gasto in gastos_por_tipo]),
        "tipos_valores_json": json.dumps([gasto["valor"] for gasto in gastos_por_tipo]),
    })


# Situação pedida pela janela do dashboard: filtro, data mostrada e ordem.
_JANELA = {
    "concluidos": (q_concluido, "concluido_em", ("-concluido_em", "-criado_em")),
    "em_processo": (q_em_processo, "criado_em", ("-criado_em",)),
    "rejeitados": (q_rejeitado, "aprovado_em_gestor_admin", ("-aprovado_em_gestor_admin", "-criado_em")),
}


@login_required
def dashboard_solicitacoes_json(request):
    """Pedidos de uma situação, para a janela que abre ao clicar num número do dashboard."""
    if not _is_gestor(request.user):
        return JsonResponse({"error": "Acesso restrito a Gestores Administrativos."}, status=403)

    filtros = Filtros.de(request.GET)
    pedidos = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(filtros.q() & filtros.q_tipo())
    campo_data, ordem = "criado_em", ("-criado_em",)
    if request.GET.get("status_type") in _JANELA:
        situacao, campo_data, ordem = _JANELA[request.GET["status_type"]]
        pedidos = pedidos.filter(situacao())

    pagina = Paginator(pedidos.order_by(*ordem), 10).get_page(request.GET.get("page"))
    solicitacoes = []
    for sol in pagina:
        perfil = getattr(sol.user, "perfil_solicitante", None)
        data = getattr(sol, campo_data) or sol.criado_em
        solicitacoes.append({
            "pk": sol.pk,
            "nome_solicitante": perfil.nome_solicitante if perfil else sol.user.get_full_name() or sol.user.email,
            "data_exibicao": localtime(data).strftime("%d/%m/%Y %H:%M"),
            "centro_custo": sol.centro_custo or "-",
            "valor_total": float(sol.valor_total),
            "status_descritivo": _get_status_descritivo(sol),
        })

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
