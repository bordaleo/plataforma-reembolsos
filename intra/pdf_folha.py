"""Folha de rosto do pedido: dados, tabela de despesas, pagamento e assinaturas.

A folha é desenhada de cima para baixo. `self.y` é a altura da próxima linha.
"""
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree

from django.utils.timezone import localtime
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.lib.colors import HexColor, black
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import documentos, empresa
from .docusign_integration import DOCUSIGN_ANCHOR_GESTOR, DOCUSIGN_ANCHOR_SOLICITANTE
from .models import CentroCusto, TipoDespesa
from .pessoas import gestor_que_assina, nome_de
from .textos import CARTEIRA, imprimivel, moeda

LARGURA, ALTURA = A4
MARGEM = 20 * mm
SEM_DOCUMENTO = "XXX.XXX.XXX-XX"
VERDE = HexColor("#17694c")
LOGO = Path(__file__).parent / "static" / "marca" / "nome-escuro.svg"
SVG = "{http://www.w3.org/2000/svg}"

# Nome no PDF quando o tipo não está mais cadastrado.
ROTULOS_TIPO = {
    "REFEICAO": "REFEIÇÃO",
    "LOCOMACAO": "LOCOMOÇÃO",
    "PASSAGENS": "PASSAGENS DE ÔNIBUS",
    "PEDAGIO": "PEDÁGIO",
    "ESTACIONAMENTO": "ESTACIONAMENTO",
    "DESLOCAMENTO": "DESLOCAMENTO KM",
    "OUTROS_MATERIAIS": "OUTROS",
}
CLASSIFICACOES = [
    "HOSPEDAGEM", "REFEIÇÃO", "LOCOMOÇÃO", "PASSAGENS", "TELEFONIA FIXA", "TELEFONIA MÓVEL",
    "MATERIAL ESCRITÓRIO", "TREINAMENTO", "ESTACIONAMENTO", "DESLOCAMENTO KM", "PEDÁGIO", "OUTROS",
]
MESES = (
    "janeiro", "fevereiro", "março", "abril", "maio", "junho",
    "julho", "agosto", "setembro", "outubro", "novembro", "dezembro",
)

# Tabela: título e início de cada coluna.
COLUNAS = [
    ("Programa:", MARGEM),
    ("CÓD. DESP.", MARGEM + 23 * mm),
    ("DATA", MARGEM + 65 * mm),
    ("CLASSIF.", MARGEM + 81 * mm),
    ("DESCRIÇÃO", MARGEM + 108 * mm),
    ("km", MARGEM + 151 * mm),
    ("VALOR", MARGEM + 160 * mm),
]
X_PROGRAMA, X_COD, X_DATA, X_CLASSIF, X_DESC, X_KM, X_VALOR = (x for _, x in COLUNAS)
FONTE_ITEM = ("Helvetica", 5.2)
ENTRE_LINHAS = 3 * mm
TOPO_DAS_ORIENTACOES = 60 * mm


def _formatar_valor(valor):
    try:
        return f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return "-"


def _formatar_km(km):
    try:
        v = Decimal(str(km))
        return str(int(v)) if v == v.to_integral_value() else f"{v:.2f}".replace(".", ",")
    except (InvalidOperation, TypeError, ValueError):
        return "-"


def _km_do_item(item, exige_km):
    """Pedidos antigos não guardavam o km: nesses, ele é calculado pelo valor."""
    if item.km is not None:
        return item.km
    codigo = (item.tipo_despesa or "").strip()
    com_km = {outro.upper() for outro, usa in exige_km.items() if usa}
    if exige_km.get(codigo, codigo.upper() in com_km) and item.valor is not None:
        return (Decimal(str(item.valor)) / item.solicitacao.valor_km).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return None


class Papel(canvas.Canvas):
    def drawString(self, x, y, text, *args, **kwargs):
        super().drawString(x, y, imprimivel(text), *args, **kwargs)


def _quebrar(c, texto, largura, fonte, tamanho):
    """Divide o texto em linhas que cabem na coluna, partindo palavras longas."""
    cabe = lambda t: c.stringWidth(t, fonte, tamanho) <= largura  # noqa: E731
    linhas, atual = [], ""
    for palavra in imprimivel(texto).split():
        teste = f"{atual} {palavra}" if atual else palavra
        if cabe(teste):
            atual = teste
            continue
        if atual:
            linhas.append(atual)
        atual = palavra
        if not cabe(palavra):
            atual = ""
            for letra in palavra:
                if atual and not cabe(atual + letra):
                    linhas.append(atual)
                    atual = ""
                atual += letra
    if atual:
        linhas.append(atual)
    return linhas or ["-"]


def _nomes_do_catalogo():
    """Descrição de cada código, nome de cada tipo no PDF e se ele usa km."""
    codigos = {}
    for codigo, descricao in CentroCusto.objects.exclude(CODIGO=None).values_list("CODIGO", "DESCRICAO"):
        if codigo.strip() and descricao:
            codigos.setdefault(codigo.strip(), descricao)
    tipos, exige_km = dict(ROTULOS_TIPO), {"DESLOCAMENTO": True}
    for tipo in TipoDespesa.objects.all():
        tipos[tipo.codigo] = (tipo.rotulo_pdf or tipo.nome or tipo.codigo).strip().upper()
        exige_km[tipo.codigo] = tipo.exige_km or tipo.codigo in exige_km
    return codigos, tipos, exige_km


class Folha:
    def __init__(self, sol):
        self.sol = sol
        self.data = localtime(sol.criado_em)  # o dia de Brasília: às 21h já é amanhã no banco
        self.perfil = getattr(sol.user, "perfil_solicitante", None)
        self.nome = nome_de(sol.user) or "-"
        self.saida = BytesIO()
        self.c = Papel(self.saida, pagesize=A4)
        self.y = ALTURA

    def gerar(self):
        self.cabecalho()
        self.tabela()
        self.pagamento()
        self.orientacoes()
        self.assinaturas()
        self.c.showPage()
        self.c.save()
        return self.saida.getvalue()

    def linha(self, texto, desce=0.0, fonte=None):
        """Escreve na margem e desce. O tamanho da fonte continua valendo depois."""
        if fonte:
            self.c.setFont(*fonte)
        self.c.drawString(MARGEM, self.y, texto)
        self.y -= desce

    # --- Cabeçalho ---

    def logo(self, x, y, largura):
        """O nome da Reeflua, lido de `static/marca/nome-escuro.svg`. `y` é a linha em que as letras se apoiam."""
        c, escala = self.c, largura / 711
        # Texto invisível: o desenho não teria como ser lido em voz alta nem achado numa busca.
        texto = c.beginText(x, y)
        texto.setFont("Helvetica", 12)
        texto.setTextRenderMode(3)
        texto.textOut("Reeflua")
        c.saveState()
        c.drawText(texto)
        c.translate(x + 16.5 * escala, y + 15.75 * escala)
        c.scale(escala, -escala)
        desenho = ElementTree.parse(LOGO).getroot()
        for grupo in desenho.iter(SVG + "g"):
            c.setStrokeColor(HexColor(grupo.get("stroke")))
            for traco in grupo:
                c.setLineWidth(float(traco.get("stroke-width")))
                caminho = c.beginPath()
                for letra, numeros in re.findall(r"([MLC])([^MLC]+)", traco.get("d")):
                    comando = {"M": caminho.moveTo, "L": caminho.lineTo, "C": caminho.curveTo}[letra]
                    comando(*map(float, numeros.split()))
                c.drawPath(caminho)
        ponto = desenho.find(SVG + "circle")
        c.setFillColor(HexColor(ponto.get("fill")))
        c.circle(*(float(ponto.get(medida)) for medida in ("cx", "cy", "r")), stroke=0, fill=1)
        c.restoreState()

    def cabecalho(self):
        c, sol = self.c, self.sol
        self.y = ALTURA - 15 * mm
        marca = empresa.atual()
        if marca.logo:
            c.drawImage(
                ImageReader(BytesIO(bytes(marca.logo))), LARGURA - MARGEM - 40 * mm, self.y - 2 * mm,
                40 * mm, 10 * mm, mask="auto", preserveAspectRatio=True, anchor="e",
            )
        c.setFillColor(HexColor(marca.cor))
        if empresa.sem_marca_propria():
            self.logo(MARGEM, self.y, 34 * mm)
            self.y -= 8 * mm
        else:
            self.linha(marca.nome, 8 * mm, ("Helvetica-Bold", 10))
        c.setFillColor(black)
        c.setFont("Helvetica-Bold", 12)
        titulo = f"NOTA DE DÉBITO / REEMBOLSO - N° {sol.pk:02d}/{self.data.year}"
        c.drawString((LARGURA - c.stringWidth(titulo, "Helvetica-Bold", 12)) / 2, self.y, titulo)
        self.y -= 15 * mm
        self.linha("Reembolso de Despesas", 8 * mm, ("Helvetica-Bold", 11))
        self.linha("Solicito o reembolso do valor de:", 0, ("Helvetica", 10))
        c.setFont("Helvetica-Bold", 10)
        x = MARGEM + c.stringWidth("Solicito o reembolso do valor de: ", "Helvetica", 10)
        c.drawString(x, self.y, f"R$ {_formatar_valor(sol.valor_total)}")
        self.y -= 8 * mm
        self.linha(
            "Referente ao reembolso de despesas relacionadas aos seguintes eventos:", 8 * mm, ("Helvetica", 9)
        )
        self.linha("Nota de débito para Reembolso de Despesas", 6 * mm, ("Helvetica-Bold", 10))

    # --- Tabela de despesas ---

    def titulos_da_tabela(self):
        self.c.setFont("Helvetica-Bold", 6)
        for titulo, x in COLUNAS:
            self.c.drawString(x, self.y, titulo)
        self.y -= 5 * mm
        self.c.line(MARGEM, self.y, X_VALOR + 10 * mm, self.y)
        self.y -= 3 * mm

    def tabela(self):
        self.titulos_da_tabela()
        itens = list(self.sol.itens.all())
        if itens:
            self.itens(itens)
        else:
            self.sem_itens()
        # Completa o espaço com traços, como no modelo impresso.
        self.c.setFont("Helvetica", 7)
        while self.y > 120 * mm:
            for _, x in COLUNAS:
                self.c.drawString(x, self.y, "-")
            self.y -= 4 * mm

    def itens(self, itens):
        c = self.c
        codigos, tipos, exige_km = _nomes_do_catalogo()
        c.setFont(*FONTE_ITEM)
        limite = 125 * mm
        for item in itens:
            codigo = item.cod_despesa or "-"
            textos = [
                (X_PROGRAMA, X_COD, self.sol.centro_custo or "-"),
                (X_COD, X_DATA, f"{codigo} - {codigos[codigo]}" if codigo in codigos else codigo),
                (X_CLASSIF, X_DESC, tipos.get(item.tipo_despesa, item.tipo_despesa.replace("_", " ").title())),
                (X_DESC, X_KM, item.descricao or "-"),
            ]
            colunas = [(x, _quebrar(c, texto, fim - x - 3 * mm, *FONTE_ITEM)) for x, fim, texto in textos]
            altura = max(4 * mm, max(len(linhas) for _, linhas in colunas) * ENTRE_LINHAS)
            if self.y - altura < limite:
                self.continuar_em_outra_pagina()
                limite = 35 * mm
            for x, linhas in colunas:
                for n, texto in enumerate(linhas):
                    c.drawString(x, self.y - n * ENTRE_LINHAS, texto)
            c.drawString(X_DATA, self.y, f"{item.data_despesa or self.data:%d/%m/%Y}")
            c.drawString(X_KM, self.y, _formatar_km(_km_do_item(item, exige_km)))
            c.drawString(X_VALOR, self.y, _formatar_valor(item.valor))
            self.y -= altura

    def continuar_em_outra_pagina(self):
        self.c.showPage()
        self.y = ALTURA - 30 * mm
        self.linha("Reembolso - itens (continuação)", 6 * mm, ("Helvetica-Bold", 8))
        self.titulos_da_tabela()
        self.c.setFont(*FONTE_ITEM)

    def sem_itens(self):
        c, programa, largura = self.c, self.sol.centro_custo or "-", X_COD - X_PROGRAMA - 5 * mm
        c.setFont("Helvetica", 7)
        if c.stringWidth(programa, "Helvetica", 7) > largura:
            while programa and c.stringWidth(programa + "...", "Helvetica", 7) > largura:
                programa = programa[:-1]
            programa += "..."
        valores = [programa, "-", f"{self.data:%d/%m/%Y}", "-", "-", "-", _formatar_valor(self.sol.valor_total)]
        for (_, x), valor in zip(COLUNAS, valores):
            c.drawString(x, self.y, valor)
        self.y -= 4 * mm

    # --- Dados para o depósito ---

    def pagamento(self):
        perfil = self.perfil
        self.cnpj = (perfil.cnpj or "").strip() if perfil else ""
        self.empresa = bool(perfil and (perfil.tipo_pessoa or "").strip() == "PJ")
        quem = [f"Razão Social: {self.nome}", f"CNPJ: {self.cnpj or '-'}"] if self.empresa else [f"Nome: {self.nome}"]
        fonte = ("Helvetica", 9)
        linhas = [
            linha for texto in (*quem, *self.dados_de_pagamento())
            for linha in _quebrar(self.c, texto, LARGURA - 2 * MARGEM, *fonte)
        ]
        # O bloco vai inteiro para outra página se for encostar nas orientações.
        if self.y - (13 + 5 * len(linhas)) * mm < TOPO_DAS_ORIENTACOES + 5 * mm:
            self.c.showPage()
            self.y = ALTURA - 20 * mm
        self.y -= 10 * mm
        self.linha(
            "Solicito providenciar depósito em minha conta corrente, conforme dados abaixo:",
            8 * mm,
            ("Helvetica", 10),
        )
        self.c.setFont(*fonte)
        for n, texto in enumerate(linhas):
            self.y -= 5 * mm * bool(n)
            self.linha(texto)
        self.y -= 10 * mm

    def dados_de_pagamento(self):
        sol, perfil = self.sol, self.perfil
        if sol.forma_pagamento == "PIX":
            return [
                f"PIX: {sol.pix_chave or '-'}",
                *self.documento(sol.pix_cpf),
                f"Banco: {sol.pix_banco or '-'}",
            ]
        if sol.forma_pagamento == "TRANSFERENCIA":
            linhas = [
                *self.documento(sol.transf_cpf),
                f"Banco: {sol.transf_banco or '-'}",
            ]
            if sol.transf_banco == CARTEIRA:
                if sol.transf_conta_numero:
                    linhas.append(f"Chave (E-mail, CPF ou Telefone): {sol.transf_conta_numero}")
                return linhas
            if sol.transf_agencia:
                linhas.append(f"Agência: {sol.transf_agencia}")
            if sol.transf_conta_tipo:
                tipo = "Conta Corrente" if sol.transf_conta_tipo == "CORRENTE" else "Poupança"
                linhas.append(f"Tipo de Conta: {tipo}")
            if sol.transf_conta_numero:
                linhas.append(f"Conta: {sol.transf_conta_numero}")
            return linhas
        # Pedido antigo, sem forma de pagamento: usa o cadastro.
        if not perfil:
            return ["PIX: -", f"CPF/CNPJ: {SEM_DOCUMENTO}", "Banco: YYYY", "Agência: XXXX-X", "Conta: XXXXX-X"]
        if perfil.banco == CARTEIRA and perfil.forma_pagamento != "PIX":
            return [
                *self.documento(perfil.cpf_transferencia),
                f"Banco: {perfil.banco}",
                f"Chave (E-mail, CPF ou Telefone): {perfil.conta_numero or '-'}",
            ]
        return [
            f"PIX: {perfil.chave_pix or '-'}",
            *self.documento(perfil.cpf_pix if perfil.forma_pagamento == "PIX" else perfil.cpf_transferencia),
            f"Banco: {perfil.banco or 'YYYY'}",
            f"Agência: {perfil.agencia or 'XXXX-X'}",
            f"Conta: {perfil.conta_numero or 'XXXXX-X'}",
        ]

    def documento(self, doc):
        """Documento de quem recebe. Não repete o CNPJ que já apareceu acima."""
        doc = (doc or "").strip() or SEM_DOCUMENTO
        da_empresa = documentos.comparavel(self.cnpj)
        if self.empresa and da_empresa and documentos.comparavel(doc) == da_empresa:
            return []
        return [f"CPF/CNPJ: {doc}"]

    # --- Rodapé ---

    def orientacoes(self):
        c, x_fator = self.c, MARGEM + 110 * mm
        self.y = max(self.y, TOPO_DAS_ORIENTACOES)
        self.linha("ORIENTAÇÕES", 5 * mm, ("Helvetica-Bold", 8))
        self.linha("CLASSIFICAÇÃO:", 4 * mm, ("Helvetica-Bold", 7))

        c.setFont("Helvetica-Bold", 7)
        c.drawString(x_fator, self.y, "FATOR MULTIPLICADOR:")
        c.setFont("Helvetica", 6)
        c.drawString(x_fator, self.y - 4 * mm, "PARA REEMBOLSO DE KM:")
        fim_do_fator = self.y - 4 * mm - 3.5 * mm
        c.drawString(x_fator, fim_do_fator, f"MULTIPLICAR POR {moeda(self.sol.valor_km)}")

        c.setFont("Helvetica", 6)
        for i, nome in enumerate(CLASSIFICACOES):
            if i and i % 3 == 0:
                self.y -= 3 * mm
            c.drawString(MARGEM + (i % 3) * 35 * mm, self.y, nome)
        self.y = max(min(self.y, fim_do_fator) - 40 * mm, 20 * mm)

    def assinaturas(self):
        c, data, x_gestor = self.c, self.data, MARGEM + 70 * mm
        c.setFont("Helvetica", 9)
        c.drawRightString(
            LARGURA - 15 * mm, self.y - 10 * mm,
            imprimivel(f"{empresa.atual().cidade}, {data.day} de {MESES[data.month - 1]} de {data.year}"),
        )
        self.espaco_para_assinar(MARGEM, DOCUSIGN_ANCHOR_SOLICITANTE, self.nome)
        _, gestor = gestor_que_assina(self.sol)
        if gestor:
            self.espaco_para_assinar(x_gestor, DOCUSIGN_ANCHOR_GESTOR, gestor)
            return
        # Sem gestor não vai a marca do DocuSign, que ficaria sem ninguém para assinar.
        c.line(x_gestor, self.y + 5 * mm, x_gestor + 50 * mm, self.y + 5 * mm)
        c.setFont("Helvetica", 8)
        c.setFillColorRGB(0.45, 0.45, 0.45)
        c.drawString(x_gestor, self.y, "Aprovador (segunda assinatura): não informado")
        c.setFillColorRGB(0, 0, 0)

    def espaco_para_assinar(self, x, marca, nome):
        """Linha, nome e a marca invisível que diz ao DocuSign onde assinar."""
        c, y_linha = self.c, self.y + 5 * mm
        c.line(x, y_linha, x + 50 * mm, y_linha)
        c.saveState()
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica", 1)
        c.drawString(x, y_linha, marca)
        c.restoreState()
        c.setFont("Helvetica", 9)
        # Nome comprido desce para a linha de baixo, sem invadir a assinatura ao lado.
        for n, texto in enumerate(_quebrar(c, f"Assinatura — {nome}", 65 * mm, "Helvetica", 9)):
            c.drawString(x, self.y - n * 4 * mm, texto)


def gerar_folha(sol):
    return Folha(sol).gerar()


def _linhas_de_assinatura(paginas):
    """A página e o lugar de cada linha, pelas marcas invisíveis. As duas ficam na mesma página, antes dos comprovantes."""
    for n, pagina in enumerate(paginas):
        achadas = {}

        def ver(texto, cm, tm, fonte, tamanho, achadas=achadas):
            # Só a marca tem letra de tamanho 1: o mesmo texto digitado numa descrição não conta.
            if tamanho == 1 and texto.strip() in (DOCUSIGN_ANCHOR_SOLICITANTE, DOCUSIGN_ANCHOR_GESTOR):
                achadas[texto.strip()] = (tm[4], tm[5])

        pagina.extract_text(visitor_text=ver)
        if achadas:
            return n, achadas
    return None, {}


def escrever_assinaturas(paginas, feitas):
    """Escreve sobre a linha de cada um quem assinou e quando. `feitas`: marca da linha, nome e data."""
    n, lugares = _linhas_de_assinatura(paginas)
    feitas = [(lugares[marca], nome, quando) for marca, nome, quando in feitas if marca in lugares]
    if not feitas:
        return
    saida = BytesIO()
    c = Papel(saida, pagesize=A4)
    c.setFillColor(VERDE)
    for (x, y), nome, quando in feitas:
        c.setFont("Helvetica", 6)
        c.drawString(x, y + 1.2 * mm, f"Assinado eletronicamente em {localtime(quando):%d/%m/%Y às %H:%M}")
        # Nome comprido sobe, sem invadir a assinatura ao lado. Se passar de três linhas, a letra diminui.
        for tamanho in range(9, 4, -1):
            linhas = _quebrar(c, nome, 65 * mm, "Helvetica-Bold", tamanho)
            if len(linhas) <= 3:
                break
        c.setFont("Helvetica-Bold", tamanho)
        for i, texto in enumerate(reversed(linhas)):
            c.drawString(x, y + 4 * mm + i * tamanho / 9 * 4 * mm, texto)
    c.save()
    paginas[n].merge_page(PdfReader(BytesIO(saida.getvalue())).pages[0])
