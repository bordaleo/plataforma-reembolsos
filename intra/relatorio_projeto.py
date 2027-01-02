"""Relatório de um projeto (centro de custo) em PDF: resumo, uma folha por pedido e, depois dela, os comprovantes.

Usa os filtros e as situações do dashboard, para a soma ser a mesma. Não leva chave PIX, conta nem CPF.
O projeto grande sai em partes: cada resposta diz de onde a próxima continua.
"""
import gc
import hashlib
import logging
import os
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from time import monotonic
from xml.sax.saxutils import escape

from django.db.models import Case, CharField, Value, When
from django.utils.timezone import localtime
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table

from . import arquivos, comprovantes, empresa
from .catalogo import _tipos_despesa_labels
from .filtros import situacoes
from .models import CentroCusto, SolicitacaoReembolso
from .pessoas import nome_de
from .situacao import STATUS_ADMIN_LABELS, _get_status_descritivo
from .textos import imprimivel, moeda

logger = logging.getLogger(__name__)

# O servidor desiste aos 60 segundos. O resumo e os comprovantes de uma parte dividem 45, o prazo de `comprovantes.conta_do_documento`.
SEGUNDOS_POR_PARTE = 12
BYTES_POR_PARTE = 25_000_000
PAGINAS_POR_PARTE = 1_000
SITUACOES = {"concluido": "Concluídos", "em_processo": "Em processo", "rejeitado": "Rejeitados"}
MUDOU = "Os pedidos mudaram enquanto o relatório era gerado. Gere de novo, para a soma bater com os comprovantes."
MARGEM = 18 * mm
LARGURA = A4[0] - 2 * MARGEM - 12  # a folha do reportlab tem 6 pontos de folga de cada lado

_COMUM = {"fontName": "Helvetica", "fontSize": 8, "leading": 10}
TEXTO = ParagraphStyle("texto", **_COMUM)
VALOR = ParagraphStyle("valor", **_COMUM, alignment=TA_RIGHT)
FORTE = ParagraphStyle("forte", **{**_COMUM, "fontName": "Helvetica-Bold"})
FORTE_VALOR = ParagraphStyle("forte_valor", parent=FORTE, alignment=TA_RIGHT)
TITULO = ParagraphStyle("titulo", fontName="Helvetica-Bold", fontSize=15, leading=19, spaceAfter=2 * mm)
SUBTITULO = ParagraphStyle("subtitulo", fontName="Helvetica-Bold", fontSize=10.5, leading=14, spaceBefore=5 * mm, spaceAfter=1.5 * mm)
LINHAS = [
    ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, HexColor("#d5dbe1")),
    ("BACKGROUND", (0, 0), (-1, 0), HexColor("#eef2f5")), ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
]


class NaoDa(Exception):
    """Por que o relatório não saiu, para mostrar à pessoa."""


@dataclass
class Parte:
    conteudo: bytes
    proximo: int | None  # de onde a próxima parte continua
    retrato: str
    sem_abrir: int


class _Pedido:
    def __init__(self, sol, tipo, tipos):
        self.sol, self.tipos = sol, tipos
        # O número é a posição no pedido inteiro, a mesma do documento dele.
        self.itens = [(numero, item) for numero, item in enumerate(sol.itens.all(), 1) if tipo in ("", item.tipo_despesa)]
        self.valor = sum((item.valor for _, item in self.itens), Decimal()) if tipo else sol.valor_total
        self.nome = nome_de(sol.user) or "-"
        self.situacao = STATUS_ADMIN_LABELS.get(_get_status_descritivo(sol), sol.get_status_display())

    def passos(self):
        return [(self, numero, item) for numero, item in self.itens if item.anexo] or [(self, 0, None)]

    def resumo(self):
        sol = self.sol
        return (
            sol.pk, sol.grupo, self.situacao, str(self.valor), self.nome, str(sol.criado_em),
            [(n, i.pk, str(i.valor), i.tipo_despesa, i.cod_despesa, str(i.data_despesa), i.descricao, i.anexo.name if i.anexo else "")
             for n, i in self.itens],
        )


def _pedidos(filtros):
    grupos = situacoes(filtros.status)
    consulta = SolicitacaoReembolso.objects.filter(
        filtros.q() & filtros.q_tipo(), grupos["concluido"] | grupos["em_processo"] | grupos["rejeitado"]
    ).annotate(
        grupo=Case(*(When(q, then=Value(nome)) for nome, q in grupos.items()), output_field=CharField())
    ).select_related("user__perfil_solicitante").prefetch_related("itens").order_by("criado_em", "pk")
    tipos = _tipos_despesa_labels()
    return [_Pedido(sol, filtros.tipo_despesa, tipos) for sol in consulta]


def _retrato(pedidos):
    return hashlib.sha256(repr([p.resumo() for p in pedidos]).encode()).hexdigest()


def gerar(filtros, quem, de=0, numero=1, retrato=""):
    """Uma parte do relatório. `de` e `retrato` vêm da parte anterior."""
    if not filtros.centro_custo:
        raise NaoDa("Escolha um projeto para gerar o relatório.")
    comeco = monotonic()
    pedidos = _pedidos(filtros)
    if not pedidos:
        raise NaoDa("Nenhum pedido deste projeto com os filtros escolhidos.")
    agora = _retrato(pedidos)
    passos = [passo for pedido in pedidos for passo in pedido.passos()]
    if (retrato and retrato != agora) or not 0 <= de < len(passos):
        raise NaoDa(MUDOU)

    # O resumo vem antes, para o tempo dele contar: num projeto enorme, só ele leva vários segundos.
    abertura = _resumo(filtros, quem, pedidos) if numero == 1 else _continuacao(filtros, numero, passos[de][0].sol.pk)
    abertura = _folhas(abertura, filtros, numero)
    conta = comprovantes.conta_do_documento(comeco)  # um tempo só para o resumo e os comprovantes
    seguidos = arquivos.EmSequencia(comeco)
    corpo, tamanho, folhas, sem_abrir, feitos = PdfWriter(), 0, 0, 0, de
    while feitos < len(passos):
        pedido = passos[feitos][0]
        juntos, notas = [], {}
        while feitos < len(passos) and passos[feitos][0] is pedido:
            # Sem resposta, os avisos usam o tempo que sobra: cada parte nova esperaria pelo S3 outra vez.
            segundos = arquivos.ABRIR_ATE if seguidos.parou else SEGUNDOS_POR_PARTE
            if (feitos > de) and (
                monotonic() - comeco > segundos or tamanho > BYTES_POR_PARTE or folhas > PAGINAS_POR_PARTE
            ):
                break
            _, posicao, item = passos[feitos]
            feitos += 1
            if item is None:
                continue
            paginas, abriu = _comprovante(pedido.sol, posicao, item, conta, seguidos)
            if not abriu and conta.demorou and feitos - 1 > de:  # com o tempo inteiro da próxima parte, pode abrir
                feitos -= 1
                break
            gc.collect()  # solta a foto aberta agora: esperar o Python juntaria várias na memória
            sem_abrir += not abriu
            tamanho += len(paginas)
            leitor = PdfReader(BytesIO(paginas))
            folhas += len(leitor.pages)
            notas[posicao] = _paginas(len(leitor.pages)) if abriu else "não abriu; no lugar dele, uma página de aviso"
            juntos.append((posicao, item, leitor))
        else:
            _juntar(corpo, pedido, notas, juntos, filtros, numero)
            continue
        if juntos:  # parou no meio deste pedido
            _juntar(corpo, pedido, notas, juntos, filtros, numero)
        break

    proximo = feitos if feitos < len(passos) else None
    for posicao, pagina in enumerate(PdfReader(BytesIO(abertura)).pages):
        corpo.insert_page(pagina, posicao)
    if proximo:
        fim = _p(f"Continua na parte {numero + 1}, a partir do pedido {passos[proximo][0].sol.pk}.", FORTE)
        corpo.add_page(PdfReader(BytesIO(_folhas([fim], filtros, numero))).pages[0])
    saida = BytesIO()
    corpo.write(saida)
    if _retrato(_pedidos(filtros)) != agora:  # mudou enquanto esta parte era montada
        raise NaoDa(MUDOU)
    return Parte(saida.getvalue(), proximo, agora, sem_abrir)


def _comprovante(sol, posicao, item, conta, seguidos):
    """As páginas e se o comprovante abriu."""
    nome = f"pedido {sol.pk}, item {posicao} - {os.path.basename(item.anexo.name)}"
    if seguidos.parou:
        return comprovantes.aviso_em_pdf(nome, comprovantes.SEM_RESPOSTA), False
    try:
        with item.anexo.open("rb") as arquivo:
            conteudo = arquivo.read()
    except Exception as erro:
        logger.exception("Comprovante indisponível na solicitação #%s", sol.pk)
        seguidos.falhou(erro)
        motivo = comprovantes.SEM_RESPOSTA if seguidos.parou else "o arquivo não abriu agora."
        return comprovantes.aviso_em_pdf(nome, motivo), False
    try:
        return comprovantes.em_pdf(conteudo, nome, conta), True
    except comprovantes.Recusado as erro:
        return comprovantes.aviso_em_pdf(nome, str(erro)), False


def _juntar(corpo, pedido, notas, juntos, filtros, numero):
    inicio = len(corpo.pages)
    for pagina in PdfReader(BytesIO(_folhas(_folha_do_pedido(pedido, notas), filtros, numero))).pages:
        corpo.add_page(pagina)
    marcador = corpo.add_outline_item(imprimivel(f"Pedido {pedido.sol.pk} - {pedido.nome}"), inicio)
    for posicao, item, leitor in juntos:
        inicio = len(corpo.pages)
        for pagina in leitor.pages:
            corpo.add_page(pagina)
        corpo.add_outline_item(f"Item {posicao} - {moeda(item.valor)}", inicio, parent=marcador)


# --- O que as folhas dizem ---


def _p(texto, estilo=TEXTO):
    return Paragraph(escape(imprimivel(str(texto))).replace("\n", "<br/>"), estilo)


def _paginas(quantas):
    return f"{quantas} página{'s' if quantas != 1 else ''}"


def _tabela(cabecalho, linhas, larguras, valores=(), total=False):
    """`valores`: colunas alinhadas à direita. `total`: a última linha é a soma."""
    def linha(celulas, forte):
        estilos = (FORTE, FORTE_VALOR) if forte else (TEXTO, VALOR)
        return [_p(celula, estilos[coluna in valores]) for coluna, celula in enumerate(celulas)]

    soma = sum(larguras)
    corpo = [linha(cabecalho, True), *(linha(c, total and n == len(linhas)) for n, c in enumerate(linhas, 1))]
    return Table(corpo, [LARGURA * parte / soma for parte in larguras], repeatRows=1, splitInRow=1, style=LINHAS)


def _folhas(historia, filtros, numero):
    saida = BytesIO()
    nome = imprimivel(f"Relatório do projeto {filtros.centro_custo}")

    def rodape(c, _):
        c.setFont("Helvetica", 7)
        c.drawString(MARGEM + 6, 10 * mm, f"{nome} - parte {numero}")

    SimpleDocTemplate(
        saida, pagesize=A4, leftMargin=MARGEM, rightMargin=MARGEM, topMargin=16 * mm, bottomMargin=18 * mm, title=nome,
    ).build(historia, onFirstPage=rodape, onLaterPages=rodape)
    return saida.getvalue()


def _resumo(filtros, quem, pedidos):
    quantos = sum(1 for p in pedidos for _, item in p.itens if item.anexo)
    linhas = [_p(f"Relatório do projeto {filtros.centro_custo}", TITULO)]
    marca = empresa.atual().nome
    if marca:
        linhas.append(_p(marca, FORTE))
    linhas.append(_p(f"Gerado em {localtime():%d/%m/%Y às %H:%M} por {nome_de(quem)}."))
    outros = [e["texto"] for e in filtros.etiquetas() if e["campo"] != "centro_custo"]
    linhas.append(_p(f"Filtros: {'; '.join(outros)}." if outros else "Todos os pedidos que o gestor aprovou, de qualquer data."))
    linhas.append(_p(f"{len(pedidos)} pedido{'s' if len(pedidos) != 1 else ''} e {quantos} comprovante{'s' if quantos != 1 else ''}."))

    somas = {nome: (sum(p.sol.grupo == chave for p in pedidos), sum((p.valor for p in pedidos if p.sol.grupo == chave), Decimal()))
             for chave, nome in SITUACOES.items()}
    linhas += [_p("Por situação", SUBTITULO), _tabela(
        ("Situação", "Pedidos", "Valor"),
        [*((nome, n, moeda(v)) for nome, (n, v) in somas.items()), ("Total", len(pedidos), moeda(sum((p.valor for p in pedidos), Decimal())))],
        (5, 2, 3), (1, 2), total=True,
    )]
    descricoes = {}  # projetos diferentes podem usar o mesmo código: vale a descrição deste
    cadastro = CentroCusto.objects.order_by("pk").values_list("PROGRAMA", "CODIGO", "DESCRICAO")
    for _, codigo, descricao in sorted(cadastro, key=lambda c: (c[0] or "").strip() != filtros.centro_custo.strip()):
        descricoes.setdefault((codigo or "").strip(), descricao)
    tipos = pedidos[0].tipos
    for titulo, campo, nome in (
        ("Por código do orçamento", "cod_despesa",
         lambda c: (f"{c} - {descricoes[c.strip()]}" if descricoes.get(c.strip()) else c) or "Sem código"),
        ("Por tipo de despesa", "tipo_despesa", lambda t: tipos.get(t, t)),
    ):
        linhas += [_p(titulo, SUBTITULO), _por(pedidos, campo, nome)]
    somados = [(p.sol.pk, p.valor - sum((i.valor for _, i in p.itens), Decimal())) for p in pedidos]
    diferentes = [f"pedido {pk}, {moeda(quanto)}" for pk, quanto in somados if quanto]
    if diferentes:
        resto = f"; e mais {len(diferentes) - 30}" if len(diferentes) > 30 else ""
        linhas.append(_p(
            "Em pedidos antigos, o total e a soma dos itens podem não ser iguais. Diferença: "
            f"{'; '.join(diferentes[:30])}{resto}."
        ))
    linhas += [_p("Pedidos", SUBTITULO), _tabela(
        ("Pedido", "Data", "Quem pediu", "Situação", "Valor"),
        [(p.sol.pk, f"{localtime(p.sol.criado_em):%d/%m/%Y}", p.nome, p.situacao, moeda(p.valor)) for p in pedidos],
        (1.4, 1.8, 5, 4.5, 2.4), (4,),
    )]
    return linhas


def _por(pedidos, campo, nome):
    somas = defaultdict(lambda: dict.fromkeys(SITUACOES, Decimal()))
    for pedido in pedidos:
        for _, item in pedido.itens:
            somas[getattr(item, campo) or ""][pedido.sol.grupo] += item.valor
    linhas = [
        (nome(chave), *(moeda(v) for v in valores.values()), moeda(sum(valores.values())))
        for chave, valores in sorted(somas.items(), key=lambda par: -sum(par[1].values()))
    ]
    return _tabela(("", *SITUACOES.values(), "Total"), linhas, (5, 2.3, 2.3, 2.3, 2.3), (1, 2, 3, 4))


def _continuacao(filtros, numero, primeiro):
    return [
        _p(f"Relatório do projeto {filtros.centro_custo}", TITULO),
        _p(f"Parte {numero}. O resumo está na parte 1. Esta começa no pedido {primeiro}."),
    ]


def _folha_do_pedido(pedido, notas):
    sol, tipos = pedido.sol, pedido.tipos
    pago = f" Pago em {localtime(sol.pago_em):%d/%m/%Y}." if sol.pago and sol.pago_em else ""
    return [
        _p(f"Pedido {sol.pk}", TITULO),
        _p(pedido.nome, FORTE),
        _p(f"Enviado em {localtime(sol.criado_em):%d/%m/%Y}. {pedido.situacao}.{pago}"),
        Spacer(1, 3 * mm),
        _tabela(
            ("Item", "Data", "Despesa", "Descrição", "Comprovante", "Valor"),
            [
                *((
                    numero, f"{item.data_despesa:%d/%m/%Y}" if item.data_despesa else "-",
                    " / ".join(filter(None, (tipos.get(item.tipo_despesa, item.tipo_despesa), item.cod_despesa))),
                    item.descricao, notas.get(numero, "em outra parte" if item.anexo else "sem comprovante"), moeda(item.valor),
                ) for numero, item in pedido.itens),
                ("", "", "Total", "", "", moeda(pedido.valor)),
            ],
            (0.9, 1.9, 3.2, 4.6, 2.6, 2.2), (5,), total=True,
        ),
        Spacer(1, 2 * mm),
        _p("Os comprovantes vêm depois desta folha, na ordem dos itens." if notas else "Nenhum comprovante depois desta folha."),
    ]
