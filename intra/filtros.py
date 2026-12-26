"""Filtros e situações usados no dashboard, nas listas e na exportação."""
from dataclasses import dataclass
from datetime import datetime

from django.db.models import Q

from .catalogo import _programas_centro_custo, _tipos_despesa_labels
from .models import ItemReembolso, SolicitacaoReembolso as S
from .situacao import nome_da_situacao
from .textos import numero

NENHUM = Q(pk__in=[])
# Situações que só existem dentro de "Em processo".
AGUARDA_FINANCEIRO = "AGUARDANDO_GESTOR_ADMIN"  # não é gravada: sai das duas decisões
STATUS_EM_PROCESSO = (
    AGUARDA_FINANCEIRO,
    S.STATUS_AGUARDANDO_PAGAMENTO,
    S.STATUS_PAGAMENTO_AGENDADO,
    S.STATUS_PAGO_AGUARDANDO_ASSINATURAS,
)
NOMES_DOS_STATUS = {
    "em_processo": "Em processo",
    S.STATUS_REJEITADO: "Rejeitado",
    **{status: nome_da_situacao(status.lower()) for status in (*STATUS_EM_PROCESSO, S.STATUS_CONCLUIDO)},
    "concluido": nome_da_situacao("concluido"),
}


def _data(texto):
    try:
        return datetime.strptime(texto, "%Y-%m-%d").date()
    except ValueError:
        return None


def centros_de_custo(quais=Q()):
    """Os programas cadastrados e os que só aparecem nos pedidos que a pessoa vê."""
    nos_pedidos = S.objects.filter(quais).exclude(status=S.STATUS_RASCUNHO).exclude(centro_custo="").order_by("centro_custo").values_list("centro_custo", flat=True)
    return list(dict.fromkeys([*_programas_centro_custo(), *nos_pedidos.distinct()]))


@dataclass(frozen=True)
class Filtros:
    """O que a pessoa escolheu na tela. Valor inválido é ignorado, não dá erro."""

    data_inicio: str = ""
    data_fim: str = ""
    status: str = ""
    centro_custo: str = ""
    tipo_despesa: str = ""
    id: str = ""

    @classmethod
    def de(cls, dados):
        """Lê de `request.GET` ou de um dicionário."""
        filtros = {campo: str(dados.get(campo) or "").strip() for campo in cls.__dataclass_fields__}
        filtros["centro_custo"] = str(dados.get("centro_custo") or "")  # igual ao do pedido, com os espaços
        for campo, vale in (
            ("data_inicio", _data), ("data_fim", _data), ("status", NOMES_DOS_STATUS.get),
            ("id", lambda texto: numero(texto) is not None),
        ):
            if not vale(filtros[campo]):
                filtros[campo] = ""
        return cls(**filtros)

    @property
    def inicio(self):
        return _data(self.data_inicio)

    @property
    def fim(self):
        return _data(self.data_fim)

    def q(self, prefixo="", campo_data="criado_em"):
        """Número, período e centro de custo. O prefixo serve para partir dos itens."""
        q = Q()
        if numero(self.id) is not None:
            q &= Q(**{f"{prefixo}pk": numero(self.id)})
        if self.inicio:
            q &= Q(**{f"{prefixo}{campo_data}__date__gte": self.inicio})
        if self.fim:
            q &= Q(**{f"{prefixo}{campo_data}__date__lte": self.fim})
        if self.centro_custo:
            q &= Q(**{f"{prefixo}centro_custo": self.centro_custo})
        return q

    def q_tipo(self):
        """Pedidos com ao menos um item do tipo escolhido."""
        if not self.tipo_despesa:
            return Q()
        return Q(pk__in=ItemReembolso.objects.filter(tipo_despesa=self.tipo_despesa).values("solicitacao_id"))

    def como_dict(self):
        return {campo: getattr(self, campo) for campo in self.__dataclass_fields__}

    def etiquetas(self):
        """Filtros ligados, com o texto que a tela mostra."""
        textos = {
            "data_inicio": lambda v: f"Desde {_data(v):%d/%m/%Y}" if _data(v) else "",
            "data_fim": lambda v: f"Até {_data(v):%d/%m/%Y}" if _data(v) else "",
            "status": lambda v: f"Situação: {NOMES_DOS_STATUS.get(v, v)}",
            "centro_custo": lambda v: f"Centro de custo: {v}",
            "tipo_despesa": lambda v: f"Tipo de despesa: {_tipos_despesa_labels().get(v, v)}",
            "id": lambda v: f"Pedido #{v}",
        }
        ligados = [(campo, textos[campo](valor)) for campo, valor in self.como_dict().items() if valor]
        return [{"campo": campo, "texto": texto} for campo, texto in ligados if texto]


def q_concluido(prefixo=""):
    # Pedidos antigos podem ter só um dos dois campos marcado.
    return Q(**{f"{prefixo}status": S.STATUS_CONCLUIDO}) | Q(**{f"{prefixo}concluido": True})


def q_rejeitado(prefixo=""):
    return Q(**{f"{prefixo}status_gestor_admin": S.STATUS_REJEITADO})


def q_em_processo(prefixo=""):
    """Aprovado pelo gestor e ainda não concluído nem rejeitado pelo financeiro."""
    aprovado = Q(**{f"{prefixo}status_gestor": S.STATUS_APROVADO}) & ~q_rejeitado(prefixo)
    agendado = Q(**{f"{prefixo}status": S.STATUS_PAGAMENTO_AGENDADO, f"{prefixo}pago": False})
    return (aprovado | agendado) & ~q_concluido(prefixo)


def q_status(status, prefixo=""):
    """As etapas de "Em processo" seguem `_get_status_descritivo`: o status de um pedido antigo pode estar atrasado."""
    if status == S.STATUS_CONCLUIDO:
        return q_concluido(prefixo)
    if status not in STATUS_EM_PROCESSO:
        return Q(**{f"{prefixo}status": status})
    pago = Q(**{f"{prefixo}pago": True})
    pelo_financeiro = Q(**{f"{prefixo}status_gestor_admin": S.STATUS_APROVADO})
    agendado = Q(**{f"{prefixo}status": S.STATUS_PAGAMENTO_AGENDADO})
    return {
        S.STATUS_PAGO_AGUARDANDO_ASSINATURAS: pago,
        S.STATUS_PAGAMENTO_AGENDADO: agendado & ~pago,
        S.STATUS_AGUARDANDO_PAGAMENTO: pelo_financeiro & ~pago & ~agendado,
        AGUARDA_FINANCEIRO: (
            Q(**{f"{prefixo}status_gestor": S.STATUS_APROVADO}) & ~pelo_financeiro & ~pago & ~agendado
        ),
    }[status]


def situacoes(status="", prefixo=""):
    """As três situações do dashboard; com status escolhido, só a que ele pede."""
    todas = {
        "concluido": q_concluido(prefixo),
        "em_processo": q_em_processo(prefixo),
        "rejeitado": q_rejeitado(prefixo),
    }
    escolhida = {
        "concluido": "concluido",
        S.STATUS_CONCLUIDO: "concluido",
        "em_processo": "em_processo",
        S.STATUS_REJEITADO: "rejeitado",
        **dict.fromkeys(STATUS_EM_PROCESSO, "em_processo"),
    }.get(status)
    if not escolhida:
        return todas
    if status in STATUS_EM_PROCESSO:
        todas["em_processo"] &= q_status(status, prefixo)
    return {nome: q if nome == escolhida else NENHUM for nome, q in todas.items()}
