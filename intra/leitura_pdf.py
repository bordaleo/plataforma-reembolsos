"""Leitura de PDF enviado por alguém, com um teto para o trabalho e a memória de cada arquivo e para o tempo de todos juntos.

O pypdf limita cada lista e cada fluxo, mas não a soma deles: um arquivo pequeno pode pedir muito.
"""
import re
import tempfile
import time
from io import BytesIO

from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PdfStreamError
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, NullObject, StreamObject, read_object

# Leituras: o mesmo arquivo gasta sempre o mesmo. Um relatório de 300 páginas gasta 95 mil; o PDF real mais pesado
# que medimos, 1,6 milhão.
MAIOR_TRABALHO = 2_500_000
# Segundos de relógio para todos os comprovantes juntos: o servidor derruba o pedido que passa de 60. O documento tem
# folga sobre o envio, porque o que foi aceito precisa aparecer nele, e guarda o fim para juntar as páginas.
SEGUNDOS_NO_ENVIO = 20
SEGUNDOS_NO_DOCUMENTO = 45  # uma folha digitalizada leva quase o dobro do envio, porque também é gravada de novo
SEGUNDOS_PARA_JUNTAR = 50  # desde o começo
MAIOR_FLUXO = 5_000_000  # bytes de uma tabela ou de um grupo de objetos, já aberto; as imagens não são abertas
MAIOR_ABERTO = 15_000_000  # a soma deles num arquivo; o PDF real mais pesado abre 1,4 milhão
MENOR_LINHA = 3  # bytes de cada linha da tabela, quando a compressão olha a linha de cima
SOBRA_DE_LEITURA = 10_000_000
MAIOR_RECUPERACAO = 200_000  # bytes de um fluxo estragado, que o pypdf tenta salvar um por um
MAIS_ENTRADAS = 5_000  # páginas e grupos de páginas
MAIS_OBJETOS = 300_000
ANTIGOS = {"/LZWDecode", "/LZW", "/RunLengthDecode", "/RL"}
NA_MEMORIA = 2_500_000  # bytes de um documento em arquivo; o que passa disso vai para o disco
ESPACOS = re.compile(rb"[\s\x00]*")
LIMITES = {
    "zlib_maximum_output_length": MAIOR_FLUXO, "lzw_maximum_output_length": MAIOR_FLUXO,
    "run_length_maximum_output_length": MAIOR_FLUXO, "ascii85_maximum_output_length": MAIOR_FLUXO,
    "brotli_maximum_output_length": MAIOR_FLUXO, "stream_decoding_work_maximum_length": MAIOR_FLUXO * 6 // 5,
    "page_tree_maximum_entries": MAIS_ENTRADAS, "zlib_maximum_recovery_input_length": MAIOR_RECUPERACAO,
}


# Pronta de antemão: um arquivo pode ter milhões de letras em nomes.
LETRAS = {chr(n): NameObject("/" + chr(n)).renumber()[1:] if n < 0x7F else b"#%02X" % n for n in range(0x100)}


def _nome_como_veio(nome, escrever=NameObject.renumber):
    if nome.isascii():
        return escrever(nome)
    return escrever(nome[:1]) + b"".join(LETRAS.get(letra) or escrever(NameObject("/" + letra))[1:] for letra in nome[1:])


# O desenho da página chama a imagem e a fonte pelo nome, e o pypdf não mexe nele. Por isso o nome é lido e escrito byte a
# byte: em UTF-8, a letra com acento mudaria só na lista da página, e a imagem sumiria. Só vale para o nome bem
# formado: o que traz "#" sem dois dígitos hexadecimais depois ainda muda, e a imagem pode sumir.
NameObject.CHARSETS = ("latin1",)
NameObject.renumber = _nome_como_veio


class Conta:
    """O tempo é um só, do primeiro arquivo ao último. O trabalho e a memória recomeçam a cada um."""

    def __init__(self, segundos, comeco=None):
        self.comeco = time.monotonic() if comeco is None else comeco
        self.ate = self.comeco + segundos
        self.demorou = False
        self.comecar(0)

    def comecar(self, tamanho, so_o_tempo=False):
        """Um arquivo novo. `so_o_tempo`: foi o próprio sistema que o escreveu."""
        self.resta = 10**15 if so_o_tempo else MAIOR_TRABALHO
        # Um arquivo certo é lido uma vez. Com dois defeitos, o pypdf o lê inteiro até cinco vezes.
        self.bytes = 10**15 if so_o_tempo else 6 * tamanho + SOBRA_DE_LEITURA
        self.aberto = MAIOR_ABERTO
        self.olhar = self.resta

    def dar_mais(self, segundos):
        """Muda o prazo, contado do começo."""
        self.ate = self.comeco + segundos
        self.demorou = False

    def gastar(self, quanto):
        self.resta -= quanto
        if self.resta < self.olhar:
            self.olhar = self.resta - 5_000
            self.conferir()

    def ler(self, quantos):
        if quantos > 256:  # os miúdos já pesam na contagem
            self.bytes -= quantos
        # O texto em hexadecimal vem em pedaços de 256 e custa pelo tamanho, também ao ser escrito.
        self.gastar(1 + (quantos // 2 if quantos == 256 else 0))
        if self.bytes < 0:
            self.conferir()

    def acabou(self):
        self.demorou = time.monotonic() > self.ate
        return self.demorou

    def abrir(self, fluxo, guardar=False):
        """Abre uma tabela ou um grupo de objetos. Guardado em cada um, o conteúdo de muitos ocuparia a memória."""
        self.conferir()
        self.recusar_filtro_lento(fluxo)
        dados = fluxo.get_data()
        if not guardar:
            fluxo.decoded_self = None
        self.aberto -= len(dados)
        self.conferir()
        return dados

    def recusar_filtro_lento(self, fluxo):
        try:
            _recusar_filtro_lento(fluxo)
        except LimitReachedError:
            self.resta = -1  # o pypdf às vezes engole o erro e tenta de outro jeito
            raise

    def conferir(self):
        if self.acabou() or min(self.resta, self.bytes, self.aberto) < 0:
            raise LimitReachedError("O PDF pede trabalho demais.")


def _valor(dicionario, chave):
    valor = dicionario.get(chave)
    return valor.get_object() if valor is not None else None


def _recusar_filtro_lento(fluxo):
    """O preditor é desfeito linha a linha. Repetido ou com linhas de um byte, um arquivo mínimo levaria meio minuto.

    O mesmo vale para um filtro antigo por cima de outro: os programas usam só o Flate em tabelas e grupos.
    """
    filtros = _valor(fluxo, "/Filter")
    filtros = [filtro.get_object() for filtro in filtros] if isinstance(filtros, ArrayObject) else []
    if len(filtros) > 1 and ANTIGOS.intersection(filtros):
        raise LimitReachedError("O PDF usa um filtro lento demais.")
    lista = _valor(fluxo, "/DecodeParms")
    com_preditor = 0
    for item in lista if isinstance(lista, ArrayObject) else [lista]:
        item = item.get_object() if item is not None else None
        if not isinstance(item, DictionaryObject) or (_valor(item, "/Predictor") or 1) == 1:
            continue
        com_preditor += 1
        padroes = {"/Columns": 1, "/Colors": 1, "/BitsPerComponent": 8}
        colunas, cores, bits = (_valor(item, chave) or padrao for chave, padrao in padroes.items())
        if com_preditor > 1 or colunas * cores * bits < 8 * MENOR_LINHA:
            raise LimitReachedError("O PDF usa um filtro lento demais.")


class Fonte(BytesIO):
    """Conta cada leitura."""

    def __init__(self, dados, conta):
        super().__init__(dados)
        self.conta = conta

    def read(self, *quanto):
        lido = super().read(*quanto)
        self.conta.ler(len(lido))
        return lido


class _NoPrazo:
    """Olha o tempo enquanto o resultado é escrito."""

    def __init__(self, conta, **opcoes):
        super().__init__(**opcoes)
        self.conta = conta
        self.vezes = 0

    def write(self, dados):
        self.vezes += 1
        if self.vezes % 100 == 0 or len(dados) > 10_000:
            self.conta.conferir()
        return super().write(dados)


class Saida(_NoPrazo, BytesIO):
    """Na memória."""


class SaidaEmArquivo(_NoPrazo, tempfile.SpooledTemporaryFile):
    """Num arquivo temporário, que some ao fechar."""

    def __init__(self, conta):
        super().__init__(conta, max_size=NA_MEMORIA)


class Leitor(PdfReader):
    def __init__(self, conteudo, conta):
        self.conta = conta
        self._grupos, self._refazendo = set(), False
        super().__init__(
            Fonte(conteudo, conta), xref_stream_maximum_entries=MAIS_OBJETOS, xref_rebuild_maximum_entries=MAIS_OBJETOS,
        )

    def read_object_header(self, stream):
        self.conta.conferir()  # antes de cada tabela e de cada grupo, que abrem sem passar pela contagem
        cabecalho = super().read_object_header(stream)
        if self._refazendo:  # aqui o pypdf abre os grupos por conta própria
            # A leitura a mais não pesa na conta: a de verdade vem em seguida.
            posicao, resta, lidos = stream.tell(), self.conta.resta, self.conta.bytes
            objeto = read_object(stream, self)
            self.conta.resta, self.conta.bytes = resta, lidos
            if isinstance(objeto, StreamObject) and objeto.get("/Type") == "/ObjStm":
                self.conta.recusar_filtro_lento(objeto)
            stream.seek(posicao)
        return cabecalho

    def _rebuild_xref_table(self, stream):
        self._refazendo = True
        try:
            super()._rebuild_xref_table(stream)
        finally:
            self._refazendo = False

    def close(self):
        """O documento montado continua a apontar para o leitor, e o arquivo ficaria na memória com ele."""
        super().close()
        self.stream.close()

    def _sanitize_pdf15_xref_stream_index_pairs(self, index_pairs, entry_sizes, xref_stream):
        self.conta.abrir(xref_stream, guardar=True)  # é aqui que o pypdf abre a tabela, e ele a solta depois
        return super()._sanitize_pdf15_xref_stream_index_pairs(
            index_pairs=index_pairs, entry_sizes=entry_sizes, xref_stream=xref_stream
        )

    def get_object(self, indirect_reference):
        ref = indirect_reference
        if isinstance(ref, int):
            ref = IndirectObject(ref, 0, self)
        if ref.generation == 0 and ref.idnum in self.xref_objStm and (0, ref.idnum) not in self.resolved_objects:
            self._abrir_grupo(self.xref_objStm[ref.idnum][0])
            return self.resolved_objects.get((0, ref.idnum), NullObject())  # 0 e lista vazia também valem
        return super().get_object(ref)

    def _abrir_grupo(self, numero):
        """Lê os objetos de um grupo comprimido pela contagem. O pypdf os lê por fora dela."""
        if numero in self._grupos or numero in self.xref_objStm:
            return
        self._grupos.add(numero)
        grupo = IndirectObject(numero, 0, self).get_object()
        if not isinstance(grupo, StreamObject) or grupo.get("/Type") != "/ObjStm":
            return
        dados = self.conta.abrir(grupo)
        primeiro, quantos = int(grupo["/First"]), int(grupo["/N"])
        if not 0 <= quantos <= MAIS_OBJETOS:
            raise LimitReachedError("O grupo diz ter objetos demais.")
        self.conta.gastar(2 * quantos)
        numeros = [int(n) for n in numeros_do_cabecalho(dados[:primeiro], quantos)[:2 * quantos]]
        fonte = Fonte(dados, self.conta)
        for objeto, posicao in zip(numeros[::2], numeros[1::2]):
            if self.xref_objStm.get(objeto, (None,))[0] != numero or (0, objeto) in self.resolved_objects:
                continue
            fonte.seek(ESPACOS.match(dados, primeiro + posicao).end())
            try:
                lido = read_object(fonte, self)
            except PdfStreamError:
                lido = NullObject()
            self.cache_indirect_object(0, objeto, lido)


def numeros_do_cabecalho(cabecalho, quantos):
    """O byte zero também separa. O que vem depois do último número fica num pedaço só, para não encher a memória."""
    return cabecalho.replace(b"\0", b" ").split(None, 2 * quantos)


def pesar(objeto, conta):
    """Gasta pelo que será copiado com o objeto: o que está nele, sem seguir as referências."""
    falta = [objeto]
    while falta:
        atual = falta.pop()
        if isinstance(atual, (DictionaryObject, ArrayObject)):
            conta.gastar(3 * len(atual))
            falta.extend(atual.values() if isinstance(atual, DictionaryObject) else atual)
        elif isinstance(atual, (str, bytes)):
            conta.gastar(len(atual))


def limites():
    return apply_configuration(**LIMITES)
