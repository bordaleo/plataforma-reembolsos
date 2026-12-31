"""O que o XML da nota fiscal diz: preenche a despesa e vira uma página do documento. Foto e PDF não são lidos.

Nada daqui decide: a tela preenche os campos vazios e a pessoa confere.
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from xml.parsers import expat

from django.utils import timezone
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from . import documentos
from .textos import em_uma_linha, imprimivel, moeda

MAIOR_XML = 1_000_000  # bytes; a nota com 990 itens, o máximo, tem perto disso
MAIS_CAMPOS = 60_000
MAIS_FUNDO = 30  # um campo dentro do outro
MAIOR_TEXTO = 500
MAIS_ITENS = 50  # na página do documento; do resto se diz quantos são
MAIOR_ITEM = 200  # letras da descrição de cada um
NAO_CONHECE = "o arquivo não é um comprovante que o sistema conheça. Em XML, só NF-e, NFC-e e NFS-e. Envie a nota em PDF."
MAIS_DE_UMA = "o arquivo traz mais de uma nota. Envie uma por despesa."
CANCELADA = "o próprio XML diz que esta nota foi cancelada ou não foi autorizada."
SUBSTITUIDA = "o próprio XML diz que esta nota foi substituída por outra. Envie a nova."
SEM_VALOR = "o XML não diz o valor da nota. Envie a nota em PDF."
NAO_AUTORIZADA = {"101", "110", "151", "155", "301", "302", "303"}  # cStat do protocolo: cancelada ou denegada
EVENTO_DE_CANCELAMENTO = {"110111", "110112"}
XML_GRANDE = "o XML é grande demais. Envie a nota em PDF."
PRIMEIRA_DATA = date(2000, 1, 1)

# UF, ano e mês, CNPJ de quem emitiu (que desde 2026 pode ter letras), modelo, série, número e dígito.
CHAVE = re.compile(r"[1-5][0-9]{5}[0-9A-Z]{12}[0-9]{2}(?:55|65)[0-9]{22}")
CHAVE_NFSE = re.compile(r"NFS([0-9]{50})")


class NaoLeu(Exception):
    """Por que o XML não serve, para mostrar à pessoa."""


@dataclass
class Nota:
    """Vazio onde a nota não diz."""
    valor: Decimal | None = None
    data: date | None = None
    chave: str = ""
    emitente: str = ""
    documento_do_emitente: str = ""
    destinatario: str = ""
    documento_do_destinatario: str = ""
    numero: str = ""
    protocolo: str = ""
    itens: list = field(default_factory=list)  # (nome, quantidade, valor), como estão escritos


def eh_xml(conteudo):
    return conteudo[:2] in (b"\xff\xfe", b"\xfe\xff") or conteudo[:200].removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<")


def chave_valida(chave):
    if not CHAVE.fullmatch(chave) or not 1 <= int(chave[4:6]) <= 12:
        return False
    pesos = [2 + posicao % 8 for posicao in range(43)][::-1]
    resto = sum((ord(c) - 48) * peso for c, peso in zip(chave, pesos)) % 11
    return chave[43] == ("0" if resto < 2 else str(11 - resto))


# ---------------------------------------------------------------- XML


def do_xml(conteudo):
    """A nota do XML. Levanta `NaoLeu` se não é uma nota, ou se são várias."""
    if len(conteudo) > MAIOR_XML:
        raise NaoLeu(XML_GRANDE)
    campos, notas = _campos(conteudo)
    if len(notas) != 1:
        raise NaoLeu(MAIS_DE_UMA if notas else NAO_CONHECE)
    (tipo, identificacao), = notas

    por_nome = defaultdict(list)
    for dele, texto in campos:
        por_nome[dele[-1]].append((dele, texto))

    def achar(*caminhos):
        """O primeiro campo que passa por estes nomes, nesta ordem, e termina no último."""
        partes = (caminho.split() for caminho in caminhos)
        return next((texto for nomes in partes for dele, texto in por_nome[nomes[-1]] if _passa(dele, nomes)), "")

    def valor_de(*caminhos):
        """O primeiro que não é zero: a prefeitura pode mandar o líquido zerado e o valor só no serviço."""
        return next(filter(None, (_decimal(achar(caminho)) for caminho in caminhos)), None)

    if (
        achar("infprot cstat") in NAO_AUTORIZADA or achar("infevento tpevento") in EVENTO_DE_CANCELAMENTO
        or any("nfsecancelamento" in dele for dele, _ in campos)
    ):
        raise NaoLeu(CANCELADA)
    if any("nfsesubstituidora" in dele for dele, _ in campos):  # a nova diz "substituida", que é a antiga
        raise NaoLeu(SUBSTITUIDA)

    if tipo == "infnfe":
        chave = identificacao.removeprefix("NFe")
        nota = Nota(
            valor=valor_de("total icmstot vnf"), data=_dia(achar("ide dhemi", "ide demi")),
            chave=chave if chave_valida(chave) else "",
            emitente=achar("emit xnome"), documento_do_emitente=achar("emit cnpj", "emit cpf"),
            destinatario=achar("dest xnome"), documento_do_destinatario=achar("dest cnpj", "dest cpf"),
            numero=achar("ide nnf"), protocolo=achar("infprot nprot"), itens=_itens(campos),
        )
    else:
        chave = CHAVE_NFSE.fullmatch(identificacao)
        nota = Nota(
            valor=valor_de(
                "valores vliq", "valoresnfse valorliquidonfse", "servico valores valorliquidonfse", "vservprest vserv",
                "servico valores valorservicos",
            ),
            data=_dia(achar("infdps dhemi", "infnfse dataemissao", "infnfse dhproc")),
            chave=chave[1] if chave else "",
            emitente=achar("infnfse emit xnome", "prestadorservico razaosocial", "prestador razaosocial"),
            documento_do_emitente=achar(
                "infnfse emit cnpj", "infnfse emit cpf", "prestadorservico cnpj", "prestadorservico cpf",
                "prestador cnpj", "prestador cpf",
            ),
            destinatario=achar("toma xnome", "tomadorservico razaosocial", "tomador razaosocial"),
            documento_do_destinatario=achar(
                "toma cnpj", "toma cpf", "tomadorservico cnpj", "tomadorservico cpf", "tomador cnpj", "tomador cpf",
            ),
            numero=achar("infnfse nnfse", "infnfse numero"),
        )
        servico = achar("cserv xdescserv", "servico discriminacao")
        nota.itens = [(servico, "", "")] if servico else []
    if nota.valor is None:
        raise NaoLeu(SEM_VALOR)
    return nota


def _passa(caminho, nomes):
    resto = iter(caminho)
    return all(nome in resto for nome in nomes)


def _campos(conteudo):
    """([(caminho, texto)], [(tipo da nota, Id)]), com os nomes em minúsculas e sem prefixo."""
    campos, notas, caminho, textos = [], [], [], []
    vistos = 0

    def abriu(nome, atributos):
        nonlocal vistos
        vistos += 1
        if vistos > MAIS_CAMPOS or len(caminho) >= MAIS_FUNDO:
            raise NaoLeu(XML_GRANDE)
        caminho.append(nome.rpartition(":")[2].lower()[:60])
        textos.append("")
        # O conhecimento de transporte também tem "infNFe", para citar as notas da carga.
        if caminho[-2:] == ["nfe", "infnfe"] or caminho[-1] == "infnfse":
            notas.append((caminho[-1], atributos.get("Id", "")[:60]))

    def texto(pedaco):
        if textos and len(textos[-1]) < MAIOR_TEXTO:
            textos[-1] += pedaco[:MAIOR_TEXTO]

    def fechou(_):
        lido = em_uma_linha(textos.pop().replace("\n", " "))[:MAIOR_TEXTO]
        if lido:
            campos.append((tuple(caminho), lido))
        caminho.pop()

    def recusar(*_):
        raise NaoLeu(NAO_CONHECE)  # a nota não tem DOCTYPE, que pode mandar repetir um texto sem fim

    leitor = expat.ParserCreate()
    leitor.StartElementHandler, leitor.EndElementHandler, leitor.CharacterDataHandler = abriu, fechou, texto
    leitor.StartDoctypeDeclHandler = recusar
    try:
        leitor.Parse(conteudo, True)
    except (expat.ExpatError, LookupError, ValueError) as erro:
        raise NaoLeu(NAO_CONHECE) from erro
    return campos, notas


def _itens(campos):
    itens = []
    for caminho, texto in campos:
        if caminho[-3:-1] != ("det", "prod"):
            continue
        if caminho[-1] == "xprod":
            itens.append([texto, "", ""])
        elif itens and caminho[-1] in ("qcom", "vprod"):
            itens[-1][1 if caminho[-1] == "qcom" else 2] = texto
    return [tuple(item) for item in itens]


def _decimal(texto):
    if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10})?", texto):
        return None
    valor = Decimal(texto).quantize(Decimal("0.01"))
    return valor if 0 < valor < 10**10 else None


def _dia(texto):
    try:
        return _que_serve(date.fromisoformat(texto[:10]))
    except ValueError:
        return None


def _que_serve(dia):
    """A mesma folga do formulário: o computador de quem emitiu pode estar um dia à frente."""
    return dia if PRIMEIRA_DATA <= dia <= timezone.localdate() + timedelta(days=1) else None


def ler(conteudo):
    """A nota de qualquer comprovante, vazia quando não é um XML que se entenda. Não levanta erro."""
    if b"%PDF-" not in conteudo[:1024] and eh_xml(conteudo):  # o que serve de PDF é PDF, como em `comprovantes`
        try:
            return do_xml(conteudo)
        except NaoLeu:
            pass
    return Nota()


# ---------------------------------------------------------------- a página do documento


def _escrito(documento):
    limpo = documentos.comparavel(documento)
    if len(limpo) == 11:
        return f"CPF {limpo[:3]}.{limpo[3:6]}.{limpo[6:9]}-{limpo[9:]}"
    if len(limpo) == 14:
        return f"CNPJ {limpo[:2]}.{limpo[2:5]}.{limpo[5:8]}/{limpo[8:12]}-{limpo[12:]}"
    return documento


MARGEM, LARGURA = 20 * mm, A4[0] - 40 * mm


def _em_linhas(texto, fonte, corpo):
    """O texto em linhas que cabem na página. Palavra maior que a linha é cortada."""
    for linha in simpleSplit(texto, fonte, corpo, LARGURA):
        while (largura := stringWidth(linha, fonte, corpo)) > LARGURA:
            cabe = max(1, int(len(linha) * LARGURA / largura))
            while cabe > 1 and stringWidth(linha[:cabe], fonte, corpo) > LARGURA:
                cabe -= 1
            yield linha[:cabe]
            linha = linha[cabe:]
        yield linha


def em_pdf(nota, nome):
    """O XML não tem desenho próprio: a página traz o que quem aprova e assina precisa ver.

    Escrita linha a linha, que é o mais rápido: um pedido pode ter muitas, e o documento tem hora para ficar pronto.
    """
    saida = BytesIO()
    folha = canvas.Canvas(saida, pagesize=A4)
    altura = A4[1] - MARGEM

    def linha(texto="", forte=False):
        nonlocal altura
        fonte, corpo = ("Helvetica-Bold", 10) if forte else ("Helvetica", 9)
        for parte in _em_linhas(imprimivel(texto), fonte, corpo) if texto else [""]:
            if altura < MARGEM:
                folha.showPage()
                altura = A4[1] - MARGEM
            folha.setFont(fonte, corpo)
            folha.drawString(MARGEM, altura, parte)
            altura -= 13
        altura -= 6 if forte else 0

    linha(f"Anexo: {nome}", forte=True)
    linha("Página montada pelo sistema com o que está escrito no XML enviado. O sistema não consulta a Receita nem a prefeitura.")
    linha()
    linha(f"Valor da nota: {moeda(nota.valor)}", forte=True)
    for rotulo, texto in (
        ("Número", nota.numero),
        ("Emissão", nota.data.strftime("%d/%m/%Y") if nota.data else ""),
        ("Emitente", " - ".join(filter(None, (nota.emitente, _escrito(nota.documento_do_emitente))))),
        ("Em nome de", " - ".join(filter(None, (nota.destinatario, _escrito(nota.documento_do_destinatario))))),
        ("Chave de acesso", nota.chave), ("Protocolo de autorização", nota.protocolo),
    ):
        linha(f"{rotulo}: {texto or 'não consta'}")
    if nota.itens:
        linha()
        linha("O que foi comprado", forte=True)
    for numero, (item, quantos, valor) in enumerate(nota.itens[:MAIS_ITENS], 1):
        em_reais = _decimal(valor)
        linha(" | ".join(filter(None, (
            f"{numero}. {item if len(item) <= MAIOR_ITEM else item[:MAIOR_ITEM] + '...'}", quantos and f"quantidade {_sem_zeros(quantos)}", em_reais and moeda(em_reais),
        ))))
    if len(nota.itens) > MAIS_ITENS:
        linha(f"E mais {len(nota.itens) - MAIS_ITENS}, que estão no arquivo enviado.")
    folha.save()
    return saida.getvalue()


def _sem_zeros(quantos):
    return re.sub(r"\.?0+$", "", quantos).replace(".", ",") if re.fullmatch(r"\d+\.\d+", quantos) else quantos
