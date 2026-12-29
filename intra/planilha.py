"""Leitura de uma planilha .xlsx enviada por alguém.

Abre só as abas pedidas e, delas, só as células: gráfico, vínculo, imagem e nome definido nem são lidos. Assim, um arquivo
pequeno não consegue pedir muito trabalho, e uma parte que não interessa não impede a leitura.
"""
import posixpath
import re
from dataclasses import dataclass
from io import BytesIO
from xml.etree.ElementTree import TreeBuilder
from xml.parsers import expat
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from openpyxl.styles.numbers import BUILTIN_FORMATS, is_date_format

# O xlsx é um zip de XML: o que pesa é o tamanho depois de abrir e a quantidade de marcas, de atributos e de pedaços de texto.
MAIOR_ABERTO = 10_000_000
SINAIS = (b"<", b"=", b"&", b"\n", b"\r")
MAIS_SINAIS = 300_000  # somados; o modelo cheio tem perto de 75 mil
ULTIMA_LINHA = 1_048_576  # a última que o Excel tem
MAIOR_FORMATO = 255  # letras
MAIOR_TEXTO = 300  # letras numa célula, mais que o maior campo; um texto guardado uma vez pode ser usado por milhares delas
MAIS_ABAS = 1000
CODIFICACAO = re.compile(rb"encoding\s*=\s*[\"']([^\"']*)")
# Nestas, os sinais do XML são os mesmos bytes que a contagem procura.
CODIFICACOES = {b"utf-8", b"utf8", b"us-ascii", b"ascii", b"iso-8859-1", b"windows-1252"}
ESCAPADO = re.compile("_x([0-9A-Fa-f]{4})_")  # como o Excel guarda um caractere de controle
CERTO_OU_NAO = {"1": True, "true": True, "0": False, "false": False}


class NaoAbre(Exception):
    """Não é uma planilha, ou está com defeito."""


class Grande(Exception):
    """Por dentro, passa do que o sistema aceita ler."""


@dataclass
class Celula:
    valor: object = None
    formato: str = "General"
    erro: bool = False  # a fórmula deu erro
    data: bool = False
    sem_resultado: bool = False  # tem fórmula, e o arquivo não traz o valor dela
    comprido: bool = False  # passa de MAIOR_TEXTO
    mesclada: bool = False  # com células de outras linhas, que aparecem com este valor e estão vazias


VAZIA = Celula()


class Planilha:
    """`abas`: [(nome, onde está)], na ordem; `linhas` lê uma. Levanta `NaoAbre` ou `Grande`."""

    def __init__(self, conteudo):
        self.resta, self.sinais = MAIOR_ABERTO, MAIS_SINAIS
        self._textos = self._formatos = None
        try:
            self.pacote = ZipFile(BytesIO(conteudo))
            self.livro = _parte("", next(alvo for tipo, alvo in self._ligadas("").values() if tipo == "officeDocument"))
            self.ligadas = self._ligadas(self.livro)
            self.abas = []
            for aba in _filhos(_filho(self._abrir(self.livro), "sheets"), "sheet"):
                # O número da ligação vem com o prefixo dela: r:id.
                ligacao = next(valor for chave, valor in aba.items() if chave.endswith(":id"))
                tipo, alvo = self.ligadas[ligacao]
                if tipo == "worksheet":  # a folha só com gráfico não tem células
                    self.abas.append((aba.get("name", ""), alvo))
            if len(self.abas) > MAIS_ABAS:
                raise Grande
        except Grande:
            raise
        except Exception as erro:  # um arquivo estragado dá erro de todo tipo
            raise NaoAbre from erro

    def linhas(self, alvo, colunas):
        """[(número da linha, as primeiras `colunas` células)], só das linhas que o arquivo traz."""
        try:
            return self._linhas(alvo, colunas)
        except Grande:
            raise
        except Exception as erro:
            raise NaoAbre from erro

    def _linhas(self, alvo, colunas):
        if self._textos is None:
            self._textos, self._formatos = self._ler_textos(), self._ler_formatos()
        numero, linhas, folha = 0, [], self._abrir(_parte(self.livro, alvo))
        mescladas = {_mesclada(mescla.get("ref", "")) for mescla in _filhos(_filho(folha, "mergeCells"), "mergeCell")}
        for linha in _filhos(_filho(folha, "sheetData"), "row"):
            numero = int(linha.get("r") or numero + 1)
            if not 0 < numero <= ULTIMA_LINHA:
                raise NaoAbre
            coluna, celulas = 0, [VAZIA] * colunas
            for celula in _filhos(linha, "c"):
                coluna = _coluna(celula.get("r")) or coluna + 1
                if coluna <= colunas:
                    celulas[coluna - 1] = self._celula(celula, (numero, coluna) in mescladas)
            linhas.append((numero, celulas))
        return linhas

    def _celula(self, celula, mesclada):
        tipo, partes = celula.get("t") or "n", {_nome(parte): parte for parte in celula}
        texto = partes["v"].text if "v" in partes else None
        formato, data = self._formatos.get(int(celula.get("s") or 0), ("General", False))
        valor = None
        if tipo == "inlineStr":
            valor = _texto(partes["is"]) if "is" in partes else None
        elif tipo == "str":
            valor = _sem_escape(texto or "") if "v" in partes else None  # o resultado de uma fórmula pode ser um texto vazio
        elif texto is None or not texto.strip():
            pass
        elif tipo == "s":
            valor = self._textos[int(texto)]
        elif tipo == "b":
            valor = CERTO_OU_NAO[texto.strip()]
        elif tipo in ("e", "d"):
            valor = texto
        else:
            valor = float(texto) if re.search("[.eE]", texto) else int(texto)
        return Celula(
            valor, formato, comprido=isinstance(valor, str) and len(valor) > MAIOR_TEXTO, erro=tipo == "e", data=valor is not None and (tipo == "d" or (tipo == "n" and data)),
            sem_resultado="f" in partes and valor is None, mesclada=mesclada,
        )

    def _ler_textos(self):
        alvo = self._alvo("sharedStrings")
        return [_texto(texto) for texto in _filhos(self._abrir(alvo), "si")] if alvo else []

    def _ler_formatos(self):
        """{número do estilo: (como o número aparece, se é data)}"""
        alvo = self._alvo("styles")
        if not alvo:
            return {}
        estilos = self._abrir(alvo)
        proprios = {int(f.get("numFmtId")): f.get("formatCode", "")[:MAIOR_FORMATO] for f in _filhos(_filho(estilos, "numFmts"), "numFmt")}
        usados = [int(xf.get("numFmtId") or 0) for xf in _filhos(_filho(estilos, "cellXfs"), "xf")]
        formatos = {n: proprios.get(n) or BUILTIN_FORMATS.get(n, "General") for n in set(usados)}
        prontos = {n: (formato, is_date_format(formato)) for n, formato in formatos.items()}
        return {estilo: prontos[n] for estilo, n in enumerate(usados)}

    def _alvo(self, tipo_pedido):
        return next((_parte(self.livro, alvo) for tipo, alvo in self.ligadas.values() if tipo == tipo_pedido), None)

    def _ligadas(self, parte):
        """{número da ligação: (tipo, onde está a parte ligada)}"""
        pasta, nome = posixpath.split(parte)
        ligacoes = _filhos(self._abrir(posixpath.join(pasta, "_rels", f"{nome}.rels")), "Relationship")
        return {
            ligacao.get("Id"): (ligacao.get("Type", "").rpartition("/")[2], ligacao.get("Target", ""))
            for ligacao in ligacoes
        }

    def _abrir(self, parte):
        """O XML de uma parte. O que já foi lido conta, também se for a mesma parte de novo."""
        info = self.pacote.getinfo(parte)
        if info.compress_type not in (ZIP_STORED, ZIP_DEFLATED):  # as únicas do Excel; outra pode pedir muita memória
            raise NaoAbre
        self.resta -= info.file_size
        if self.resta < 0:
            raise Grande
        with self.pacote.open(info) as aberta:  # sem dizer quanto, viria tudo, mesmo que o arquivo minta o tamanho
            conteudo = aberta.read(info.file_size + 1)
        # O Excel grava em UTF-8. Outra codificação esconderia os sinais da contagem.
        comeco = conteudo[:500].removeprefix(b"\xef\xbb\xbf").lstrip()
        declaracao, fechada, _ = comeco.partition(b"?>")
        declarada = CODIFICACAO.search(declaracao) if comeco.startswith(b"<?xml") else None
        if comeco.startswith(b"<?xml") and not fechada or declarada and declarada[1].lower() not in CODIFICACOES:
            raise NaoAbre
        if b"\0" in conteudo:  # UTF-16 ou UTF-32
            raise NaoAbre
        self.sinais -= sum(map(conteudo.count, SINAIS))
        if self.sinais < 0:
            raise Grande
        return _montar(conteudo)


def _montar(conteudo):
    """O XML com os nomes como estão no arquivo, x:row. O leitor comum troca o prefixo pelo endereço dele, em cada nome."""
    leitor, montador = expat.ParserCreate(), TreeBuilder()
    leitor.buffer_text = True
    leitor.StartElementHandler, leitor.EndElementHandler = montador.start, montador.end
    leitor.CharacterDataHandler, leitor.StartDoctypeDeclHandler = montador.data, _com_doctype
    leitor.Parse(conteudo, True)
    return montador.close()


def _com_doctype(*_):
    """O Excel não grava. É onde um arquivo declara entidades, que crescem ao abrir."""
    raise NaoAbre


def _parte(base, alvo):
    """O nome, no pacote, do que `base` aponta. Só para o que vai ser aberto: há arquivo com milhares de ligações."""
    return posixpath.normpath(posixpath.join("/", posixpath.dirname(base), alvo)).lstrip("/")


def _nome(elemento):
    return elemento.tag.rpartition(":")[2]


def _filhos(elemento, nome):
    return [filho for filho in elemento if _nome(filho) == nome] if elemento is not None else []


def _filho(elemento, nome):
    return next(iter(_filhos(elemento, nome)), None)


def _texto(elemento):
    """O texto pode vir em pedaços, um para cada formatação. A pronúncia, que o Excel japonês guarda junto, fica fora."""
    pedacos = _filhos(elemento, "t") + [t for trecho in _filhos(elemento, "r") for t in _filhos(trecho, "t")]
    return _sem_escape("".join(pedaco.text or "" for pedaco in pedacos))


def _sem_escape(texto):
    if len(texto) > MAIOR_TEXTO * len("_x0000_"):  # passa do limite mesmo se for todo de trocas
        return texto

    def trocar(achado):
        letra = chr(int(achado[1], 16))
        return achado[0] if "\ud800" <= letra <= "\udfff" else letra  # metade de uma letra não pode ser gravada

    return ESCAPADO.sub(trocar, texto)


MESCLA = re.compile(r"\$?([A-Za-z]{1,3})\$?([0-9]{1,7}):\$?[A-Za-z]{1,3}\$?([0-9]{1,7})")


def _mesclada(faixa):
    """(linha, coluna) do começo de uma mescla que pega mais de uma linha, ou None."""
    pontas = MESCLA.fullmatch(faixa)
    if not pontas or pontas[2] == pontas[3]:
        return None
    return int(pontas[2]), _coluna(pontas[1] + pontas[2])


def _coluna(referencia):
    """O número da coluna de uma referência, como B7."""
    achado = re.match("[A-Z]{1,3}(?=[0-9])", referencia or "", re.IGNORECASE)
    if not achado:
        return 0
    numero = 0
    for letra in achado[0].upper():
        numero = numero * 26 + ord(letra) - ord("A") + 1
    return numero
