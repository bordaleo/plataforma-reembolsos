"""Leitura de PDF enviado por alguém, com um teto para o trabalho e a memória do arquivo inteiro.

O pypdf limita cada lista e cada fluxo, mas não a soma deles: um arquivo pequeno pode pedir muito.
"""
import re
import time
from io import BytesIO

from pypdf import PdfReader, apply_configuration
from pypdf.errors import LimitReachedError, PdfStreamError
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NullObject, StreamObject, read_object

# Leituras: o mesmo arquivo gasta sempre o mesmo. Um relatório de 300 páginas gasta 95 mil; o PDF real mais pesado
# que medimos, 1,6 milhão.
MAIOR_TRABALHO = 2_500_000
# Segundos de processador, para o que não passa pela contagem. O documento tem folga sobre o envio: o que foi
# aceito precisa aparecer nele.
SEGUNDOS_NO_ENVIO = 10
SEGUNDOS_NO_DOCUMENTO = 40
MAIOR_FLUXO = 10_000_000  # bytes de uma tabela ou de um grupo de objetos, já aberto; as imagens não são abertas
MAIS_ENTRADAS = 5_000  # páginas e grupos de páginas
MAIS_OBJETOS = 300_000
ESPACOS = re.compile(rb"[\s\x00]*")
LIMITES = {
    "zlib_maximum_output_length": MAIOR_FLUXO, "lzw_maximum_output_length": MAIOR_FLUXO,
    "run_length_maximum_output_length": MAIOR_FLUXO, "ascii85_maximum_output_length": MAIOR_FLUXO,
    "brotli_maximum_output_length": MAIOR_FLUXO, "stream_decoding_work_maximum_length": 3 * MAIOR_FLUXO,
    "page_tree_maximum_entries": MAIS_ENTRADAS,
}


class Conta:
    def __init__(self, segundos, tamanho):
        self.resta = MAIOR_TRABALHO
        self.bytes = 3 * tamanho + 3 * MAIOR_FLUXO  # cada parte do arquivo é lida uma vez, ou duas se há defeito
        self.ate = time.thread_time() + segundos
        self.olhar = self.resta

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

    def conferir(self):
        if self.resta < 0 or self.bytes < 0 or time.thread_time() > self.ate:
            self.resta = -1  # quem engolir o erro o recebe de novo na leitura seguinte
            raise LimitReachedError("O PDF pede trabalho demais.")


class Fonte(BytesIO):
    """Conta cada leitura."""

    def __init__(self, dados, conta):
        super().__init__(dados)
        self.conta = conta

    def read(self, *quanto):
        lido = super().read(*quanto)
        self.conta.ler(len(lido))
        return lido


class Saida(BytesIO):
    """Olha o tempo enquanto o resultado é escrito."""

    def __init__(self, conta):
        super().__init__()
        self.conta = conta
        self.vezes = 0

    def write(self, dados):
        self.vezes += 1
        if self.vezes % 100 == 0 or len(dados) > 10_000:
            self.conta.conferir()
        return super().write(dados)


class Leitor(PdfReader):
    def __init__(self, conteudo, conta):
        self.conta = conta
        self._grupos = set()
        super().__init__(
            Fonte(conteudo, conta), xref_stream_maximum_entries=MAIS_OBJETOS, xref_rebuild_maximum_entries=MAIS_OBJETOS,
        )

    def read_object_header(self, stream):
        self.conta.conferir()  # antes de cada tabela e de cada grupo, que abrem sem passar pela contagem
        return super().read_object_header(stream)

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
        dados = grupo.get_data()
        primeiro = int(grupo["/First"])
        numeros = [int(n) for n in dados[:primeiro].split()[:2 * int(grupo["/N"])]]
        self.conta.gastar(len(numeros))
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
