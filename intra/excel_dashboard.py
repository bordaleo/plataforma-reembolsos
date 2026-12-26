"""Dashboard em Excel: uma aba para cada quadro da tela, os pedidos e os itens."""
from copy import copy
from io import BytesIO

from django.utils.timezone import localtime
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from .textos import FORA_DO_XML

CINZA, VERDE, AZUL, AMBAR, ROXO = "34495E", "38A169", "3182CE", "F59E0B", "8B5CF6"
TEXTO, REAIS, PORCENTO, INTEIRO, DECIMAL = "General", '"R$" #,##0.00', '0.00"%"', "#,##0", "#,##0.00"
DIA, DIA_E_HORA = "dd/mm/yyyy", "dd/mm/yyyy hh:mm"


def _escrever(aba, linha, coluna, valor):
    if not isinstance(valor, str):
        return aba.cell(linha, coluna, valor)
    celula = aba.cell(linha, coluna, FORA_DO_XML.sub("", valor)[:32000])
    celula.data_type = "s"  # "=..." digitado por alguém é texto, não fórmula
    return celula


def _aba(livro, titulo, cor, colunas, linhas):
    """`colunas` traz título, largura e formato de cada uma."""
    aba = livro.create_sheet(titulo)
    aba.sheet_properties.tabColor = cor
    aba.freeze_panes = "A2"
    estilos = []
    for n, (nome, largura, formato) in enumerate(colunas, 1):
        celula = aba.cell(1, n, nome)
        celula.font, celula.number_format = Font(color="2C3E50"), formato
        celula.alignment = Alignment(horizontal="left" if formato == TEXTO else "right")
        estilos.append(copy(celula._style))
        celula.number_format, celula.fill = TEXTO, PatternFill("solid", fgColor=cor)
        celula.font = Font(bold=True, color="FFFFFF")
        celula.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        aba.column_dimensions[get_column_letter(n)].width = largura
    for n, linha in enumerate(linhas, 2):
        for coluna, (valor, estilo) in enumerate(zip(linha, estilos), 1):
            # Copiar o estilo pronto é o que mantém rápida a planilha com milhares de linhas.
            _escrever(aba, n, coluna, valor)._style = estilo
    if linhas:
        tabela = Table(displayName=f"Tabela{len(livro.sheetnames)}", ref=aba.dimensions)
        tabela.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        aba.add_table(tabela)
    return aba


def gerar_excel_dashboard(painel, filtros, pedidos, itens):
    livro = Workbook()
    livro.remove(livro.active)
    n = painel["numeros"]

    resumo = _aba(livro, "Resumo", CINZA, [
        ("Indicador", 30, TEXTO), ("Valor (R$)", 18, REAIS), ("Quantidade", 14, INTEIRO), ("% dos pedidos", 16, PORCENTO),
    ], [
        ("Total geral", n["total_geral_valor"], n["total_geral_count"], 100 if n["total_geral_count"] else 0),
        ("Concluídos", n["total_concluido"], n["count_concluido"], n["taxa_aprovacao"]),
        ("Em processo", n["total_em_processo"], n["count_em_processo"], n["taxa_em_processo"]),
        ("Rejeitados", n["total_rejeitado"], n["count_rejeitado"], n["taxa_rejeicao"]),
    ])
    notas = [f"Gerado em {localtime():%d/%m/%Y às %H:%M}."]
    notas += [f"Filtro: {e['texto']}" for e in filtros.etiquetas()] or ["Sem filtros: todos os pedidos que chegaram ao financeiro."]
    if filtros.tipo_despesa:
        notas.append("Os valores do resumo somam só os itens desse tipo. Na aba Pedidos, o valor é o do pedido inteiro.")
    for linha, nota in enumerate(notas, resumo.max_row + 2):
        _escrever(resumo, linha, 1, nota)

    _aba(livro, "Por área", VERDE, [
        ("Área", 32, TEXTO), ("Concluído (R$)", 18, REAIS), ("Em processo (R$)", 18, REAIS),
        ("Rejeitado (R$)", 18, REAIS), ("Total (R$)", 18, REAIS), ("Qtd. concluídos", 14, INTEIRO),
        ("Qtd. em processo", 14, INTEIRO), ("Qtd. rejeitados", 14, INTEIRO), ("Qtd. total", 14, INTEIRO),
        ("Taxa de aprovação", 14, PORCENTO), ("Taxa de rejeição", 14, PORCENTO), ("Taxa em processo", 14, PORCENTO),
    ], [
        [area[campo] for campo in (
            "centro_label", "concluido_total", "em_processo_total", "rejeitado_total", "total_geral",
            "concluido_count", "em_processo_count", "rejeitado_count", "count_geral",
            "taxa_aprovacao", "taxa_rejeicao", "taxa_em_processo",
        )] for area in painel["areas"]
    ])
    _aba(livro, f"Por tipo{painel['so_tipos']}", AZUL, [("Tipo de despesa", 36, TEXTO), ("Valor (R$)", 18, REAIS)], [
        (tipo["tipo"], tipo["valor"]) for tipo in painel["tipos"]
    ])
    _aba(livro, f"Por mês{painel['so_meses']}", AMBAR, [
        ("Mês", 14, TEXTO), ("Concluído (R$)", 18, REAIS), ("Em processo (R$)", 18, REAIS), ("Rejeitado (R$)", 18, REAIS),
    ], [(mes["nome"], mes["concluido"], mes["em_processo"], mes["rejeitado"]) for mes in painel["meses"]])

    comeco = [("Solicitante", 32, TEXTO), ("Centro de custo", 28, TEXTO), ("Situação", 26, TEXTO)]
    _aba(livro, "Pedidos", CINZA, [
        ("Pedido", 10, INTEIRO), *comeco, ("Valor (R$)", 16, REAIS), ("Pago", 10, TEXTO), ("Concluído", 12, TEXTO),
        ("Pedido em", 18, DIA_E_HORA), ("Pago em", 18, DIA_E_HORA), ("Concluído em", 18, DIA_E_HORA),
        ("Forma de pagamento", 22, TEXTO),
    ], pedidos)
    _aba(livro, "Itens", ROXO, [
        ("Pedido", 10, INTEIRO), *comeco, ("Tipo de despesa", 26, TEXTO), ("Código no orçamento", 18, TEXTO),
        ("Data da despesa", 16, DIA), ("Descrição", 44, TEXTO), ("Valor (R$)", 16, REAIS), ("KM", 12, DECIMAL),
    ], itens)

    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()
