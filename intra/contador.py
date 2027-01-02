"""O que foi pago num período, em planilha para o contador: por código do orçamento e despesa por despesa.

Conta os mesmos pedidos que o dashboard mostra em "Concluídos" e em "Aguarda assinatura".
"""
from collections import defaultdict
from io import BytesIO

from django.utils.timezone import localtime
from openpyxl import Workbook

from .catalogo import _tipos_despesa_labels
from .decisoes import programados_vencidos
from .excel_dashboard import _aba, _escrever, AZUL, DIA, INTEIRO, REAIS, TEXTO, VERDE
from .filtros import Filtros, q_status, situacoes
from .models import CentroCusto, SolicitacaoReembolso as S
from .pessoas import nome_de

DIFERENCA = "Diferença entre o total do pedido e a soma das despesas"
SEM_CODIGO = "Sem código"


class NaoDa(Exception):
    """Não há o que exportar. A mensagem é para a pessoa."""


def _pagos():
    quais = situacoes()
    return S.objects.filter(quais["concluido"] | quais["em_processo"] & q_status(S.STATUS_PAGO_AGUARDANDO_ASSINATURAS))


def _nome_do_codigo():
    """Programas diferentes podem usar o mesmo código para coisas diferentes: vale a descrição do programa do pedido.

    O pedido antigo pode ter o centro de custo "Programa - complemento". Sem achar o programa, a descrição só sai se for a
    mesma em todos.
    """
    do_programa, todas = {}, defaultdict(set)
    for programa, codigo, descricao in CentroCusto.objects.order_by("pk").values_list("PROGRAMA", "CODIGO", "DESCRICAO"):
        codigo, descricao = (codigo or "").strip(), (descricao or "").strip()
        do_programa.setdefault(((programa or "").strip(), codigo), descricao)
        todas[codigo].add(descricao)

    def descricao_de(centro, codigo):
        partes = centro.strip().split(" - ")
        for quantas in range(len(partes), 0, -1):
            achada = do_programa.get((" - ".join(partes[:quantas]).strip(), codigo))
            if achada is not None:
                return achada
        return next(iter(todas[codigo])) if len(todas[codigo]) == 1 else ""

    def nome(centro, codigo):
        codigo = codigo.strip()
        if not codigo:
            return SEM_CODIGO
        descricao = descricao_de(centro, codigo)
        return f"{codigo} - {descricao}" if descricao else codigo

    return nome


def _lancamentos(pedidos):
    """Uma linha por despesa. No pedido antigo em que a soma não dá o total, mais uma com o que falta."""
    tipos = _tipos_despesa_labels()
    nome_do_codigo, linhas = _nome_do_codigo(), []
    for sol in pedidos:
        comeco = [localtime(sol.pago_em).date() if sol.pago_em else None, sol.pk, nome_de(sol.user), sol.centro_custo]
        itens = list(sol.itens.all())
        linhas += [
            [
                *comeco, nome_do_codigo(sol.centro_custo, item.cod_despesa), tipos.get(item.tipo_despesa, item.tipo_despesa),
                item.data_despesa, item.descricao, item.valor,
            ]
            for item in itens
        ]
        falta = sol.valor_total - sum(item.valor for item in itens)
        if falta:
            linhas.append([*comeco, SEM_CODIGO, "", None, DIFERENCA, falta])
    return linhas


def gerar(inicio="", fim=""):
    """`inicio` e `fim` são o período do pagamento. Vazio: sem limite daquele lado."""
    filtros = Filtros(data_inicio=inicio, data_fim=fim)
    if inicio and not filtros.inicio or fim and not filtros.fim:
        raise NaoDa("Data inválida.")
    if inicio and fim and filtros.inicio > filtros.fim:
        raise NaoDa("A data inicial é depois da final.")
    sem_data = _pagos().filter(pago_em=None).count() if inicio or fim else 0
    fora = [(
        f"{sem_data} pedido{'s' if sem_data > 1 else ''} sem a data do pagamento fic{'aram' if sem_data > 1 else 'ou'} "
        "de fora. Para incluir, exporte sem escolher datas."
    )] if sem_data else []
    vencidos = programados_vencidos()
    if filtros.inicio:
        vencidos = vencidos.filter(data_pagamento_programada__gte=filtros.inicio)
    if filtros.fim:
        vencidos = vencidos.filter(data_pagamento_programada__lte=filtros.fim)
    if atrasados := vencidos.count():
        fora.append(
            f"{atrasados} pagamento{'s agendados' if atrasados > 1 else ' agendado'} para esse período ainda não "
            f"{'foram registrados' if atrasados > 1 else 'foi registrado'}. Confira em Últimos reembolsos e exporte de novo."
        )
    pedidos = list(
        _pagos().filter(filtros.q(campo_data="pago_em")).select_related("user__perfil_solicitante")
        .prefetch_related("itens").order_by("pago_em", "pk")
    )
    if not pedidos:
        raise NaoDa(" ".join(["Nenhum pedido pago nesse período.", *fora]))
    linhas = _lancamentos(pedidos)
    por_codigo = defaultdict(lambda: [0, 0])
    for linha in linhas:
        soma = por_codigo[linha[4]]
        soma[0], soma[1] = soma[0] + 1, soma[1] + linha[-1]

    livro = Workbook()
    livro.remove(livro.active)
    resumo = _aba(livro, "Por código", VERDE, [
        ("Código no orçamento", 48, TEXTO), ("Lançamentos", 14, INTEIRO), ("Valor (R$)", 18, REAIS),
    ], [[codigo, *soma] for codigo, soma in sorted(por_codigo.items())])
    fundo = resumo.max_row + 2
    for coluna, valor, formato in (
        (1, "Total pago", TEXTO), (2, len(linhas), INTEIRO), (3, sum(sol.valor_total for sol in pedidos), REAIS),
    ):
        _escrever(resumo, fundo, coluna, valor).number_format = formato
    periodo = [e["texto"].lower() for e in filtros.etiquetas()]
    notas = [
        f"Pedidos pagos: {len(pedidos)}. Data do pagamento: {', '.join(periodo) or 'qualquer uma'}.",
        "Entram os pedidos concluídos e os pagos que ainda esperam assinatura.", *fora,
        f"Gerado em {localtime():%d/%m/%Y às %H:%M}.",
    ]
    for linha, nota in enumerate(notas, fundo + 2):
        _escrever(resumo, linha, 1, nota)
    _aba(livro, "Lançamentos", AZUL, [
        ("Data do pagamento", 16, DIA), ("Pedido", 10, INTEIRO), ("Pessoa", 32, TEXTO), ("Centro de custo", 28, TEXTO),
        ("Código no orçamento", 40, TEXTO), ("Tipo de despesa", 26, TEXTO), ("Data da despesa", 16, DIA),
        ("Descrição", 44, TEXTO), ("Valor (R$)", 16, REAIS),
    ], linhas)
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()
