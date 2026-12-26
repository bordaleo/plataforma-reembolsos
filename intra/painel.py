"""Os números do dashboard. A tela e as exportações usam a mesma conta."""
from datetime import date, timedelta

from django.db.models import Case, CharField, Count, Sum, Value, When
from django.db.models.functions import TruncMonth
from django.utils.timezone import localtime

from .catalogo import _tipos_despesa_labels
from .filtros import q_status, situacoes, STATUS_EM_PROCESSO
from .models import ItemReembolso, SolicitacaoReembolso
from .situacao import nome_da_situacao

MESES_SEM_FILTRO = 12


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

    def em_processo_por_etapa(self):
        """O "Em processo" aberto por etapa. Cada pedido entra em uma só, e a soma dá o número do topo."""
        etapa = Case(
            *(When(q_status(status, self.prefixo), then=Value(status)) for status in STATUS_EM_PROCESSO),
            default=Value(""), output_field=CharField(),
        )
        linhas = self.consulta.filter(self.situacoes["em_processo"]).annotate(etapa=etapa).values("etapa").annotate(
            total=Sum(self.valor), quantos=Count(self.pedido, distinct=True)
        ).order_by()
        achadas = {linha["etapa"]: linha for linha in linhas}
        etapas = [
            {
                "status": status, "chave": status.lower().replace("_", "-"), "nome": nome_da_situacao(status.lower()),
                "count": achadas.get(status, {}).get("quantos", 0),
                "total": float(achadas.get(status, {}).get("total") or 0),
            }
            for status in STATUS_EM_PROCESSO
        ]
        if "" in achadas:  # registro antigo, fora das quatro
            etapas.append({
                "status": "", "chave": "outra", "nome": "Outra etapa", "count": achadas[""]["quantos"],
                "total": float(achadas[""]["total"] or 0),
            })
        return etapas

    def por_mes(self):
        """Todos os meses, do primeiro ao último com pedido. Sem data inicial, os 12 últimos, com ou sem pedido."""
        consulta = self.consulta.filter(
            self.situacoes["concluido"] | self.situacoes["em_processo"] | self.situacoes["rejeitado"]
        )
        if not self.filtros.inicio:
            fim = self.filtros.fim or localtime().date()
            meses = max(fim.year * 12 + fim.month - MESES_SEM_FILTRO, 12)  # 12 é janeiro do ano 1
            primeiro, ultimo = date(meses // 12, meses % 12 + 1, 1), fim.replace(day=1)
            consulta = consulta.filter(**{f"{self.prefixo}criado_em__date__gte": primeiro})
        linhas = consulta.annotate(mes=TruncMonth(f"{self.prefixo}criado_em")).values("mes").annotate(
            **{f"valor_{nome}": Sum(self.valor, filter=q) for nome, q in self.situacoes.items()}
        ).order_by("mes")
        achados = {localtime(linha["mes"]).date(): linha for linha in linhas}
        if not achados:
            return []
        if self.filtros.inicio:
            primeiro, ultimo = min(achados), max(achados)
        meses, mes = [], primeiro
        while mes <= max(ultimo, *achados):
            linha = achados.get(mes, {})
            meses.append({
                "nome": f"{mes:%m/%Y}", **{nome: float(linha.get(f"valor_{nome}") or 0) for nome in self.situacoes},
            })
            mes = (mes + timedelta(days=31)).replace(day=1)
        return meses


def _por_area(por_situacao):
    """Uma linha por centro de custo, do maior valor para o menor."""
    linhas = []
    for centro in dict.fromkeys(c for grupo in por_situacao.values() for c in grupo):
        linha = {"centro_label": centro or "Sem centro de custo"}
        for situacao in ("concluido", "rejeitado", "em_processo"):
            total, quantos = por_situacao[situacao].get(centro, (0, 0))
            linha[f"{situacao}_total"] = float(total)
            linha[f"{situacao}_count"] = quantos
        linha["total_geral"] = float(sum(grupo.get(centro, (0, 0))[0] for grupo in por_situacao.values()))
        linha["count_geral"] = linha["concluido_count"] + linha["rejeitado_count"] + linha["em_processo_count"]
        linha["taxa_aprovacao"] = _porcento(linha["concluido_count"], linha["count_geral"])
        linha["taxa_rejeicao"] = _porcento(linha["rejeitado_count"], linha["count_geral"])
        linha["taxa_em_processo"] = _porcento(linha["em_processo_count"], linha["count_geral"])
        linhas.append(linha)
    return sorted(linhas, key=lambda linha: linha["total_geral"], reverse=True)


def _porcento(parte, todo):
    return round(parte / todo * 100, 2) if todo else 0


def _por_tipo(filtros):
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


def calcular(filtros):
    recorte = _Recorte(filtros)
    por_situacao = {situacao: recorte.por_area(situacao) for situacao in recorte.situacoes}
    totais = {s: sum(total for total, _ in areas.values()) for s, areas in por_situacao.items()}
    quantos = {s: sum(quantos for _, quantos in areas.values()) for s, areas in por_situacao.items()}
    todos = sum(quantos.values())
    return {
        "numeros": {
            **{f"total_{situacao}": float(total) for situacao, total in totais.items()},
            **{f"count_{situacao}": quantidade for situacao, quantidade in quantos.items()},
            "total_geral_valor": float(sum(totais.values())),
            "total_geral_count": todos,
            "taxa_aprovacao": _porcento(quantos["concluido"], todos),
            "taxa_rejeicao": _porcento(quantos["rejeitado"], todos),
            "taxa_em_processo": _porcento(quantos["em_processo"], todos),
        },
        "areas": _por_area(por_situacao),
        "etapas": recorte.em_processo_por_etapa(),
        "meses": recorte.por_mes(),
        "tipos": _por_tipo(filtros),
        # O que cada gráfico conta, quando não é tudo.
        "so_tipos": "" if filtros.status else " (concluídos)",
        "so_meses": "" if filtros.inicio else f" ({MESES_SEM_FILTRO} últimos meses)",
    }
