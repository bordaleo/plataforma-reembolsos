"""Comprovantes e documentos: cifrados ao gravar e abertos ao ler, no disco ou no S3.

Vale para tudo o que passa pelos campos de arquivo. O que foi gravado antes, aberto, continua abrindo.
"""
import os
import secrets
import tempfile
from functools import lru_cache
from io import BytesIO

from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage

from . import protecao

NA_MEMORIA = 2_500_000  # bytes; o que passa disso espera no disco, já cifrado


class Aberto(ContentFile):
    """O conteúdo aberto, na memória só até fechar. Reabrir lê de novo do lugar."""

    def __init__(self, guarda, nome):
        self._ler = lambda: protecao.decifrar_arquivo(guarda.gravado(nome))
        super().__init__(self._ler(), name=nome)

    def open(self, mode=None):
        if self.closed:
            self.file = BytesIO(self._ler())
        return super().open(mode)

    def close(self):
        self.file.close()


class Cifrados:
    """Vem antes da classe que grava: ela só vê o conteúdo cifrado."""

    def _save(self, name, content):
        with tempfile.SpooledTemporaryFile(max_size=NA_MEMORIA) as cifrado:
            protecao.cifrar_em(content.chunks(), cifrado)
            cifrado.seek(0)
            return self.gravar_como_esta(name, File(cifrado))

    def _open(self, name, mode="rb"):
        return Aberto(self, name)

    def gravar_como_esta(self, nome, dados):
        """Sem cifrar. `dados`: bytes ou um File. Devolve o nome usado, que é outro se este já existia."""
        return super()._save(nome, dados if isinstance(dados, File) else ContentFile(dados))

    def gravado(self, nome):
        """O conteúdo como está guardado, sem abrir a cifra."""
        with super()._open(nome) as arquivo:
            return arquivo.read()

    def substituir(self, nome, dados):
        """Troca o conteúdo guardado, no mesmo nome. Se cair no meio, fica o antigo inteiro."""
        self.gravar_como_esta(nome, dados)  # no S3, gravar no mesmo nome já é assim


class NoDisco(Cifrados, FileSystemStorage):
    def gravar_como_esta(self, nome, dados):
        nome = super().gravar_como_esta(nome, b"")  # reserva um nome livre: daqui em diante, o arquivo é só desta gravação
        try:
            with open(self.path(nome), "wb") as arquivo:
                for pedaco in dados.chunks() if isinstance(dados, File) else [dados]:
                    arquivo.write(pedaco)
        except BaseException:
            self.delete(nome)
            raise
        return nome

    def substituir(self, nome, dados):
        # Nome curto: o do arquivo já pode estar no limite do disco.
        novo = os.path.join(os.path.dirname(nome), f"{secrets.token_hex(8)}.troca")
        try:
            self.gravar_como_esta(novo, dados)
            os.replace(self.path(novo), self.path(nome))
        except BaseException:
            self.delete(novo)
            raise


@lru_cache(maxsize=1)
def no_s3():
    from storages.backends.s3boto3 import S3Boto3Storage

    return type("NoS3", (Cifrados, S3Boto3Storage), {})


class Parou(Exception):
    """Um erro que não é do arquivo: rede, permissão ou disco cheio. `nome` diz onde, `__cause__` diz por quê."""

    def __init__(self, nome):
        super().__init__("A troca parou no meio.")
        self.nome = nome


def regravar(guarda, nomes, mudar):
    """Troca o conteúdo guardado por `mudar(conteúdo)`. Devolve quantos mudaram, os que não abrem e os que não existem.

    Só com o sistema parado: um arquivo excluído entre a leitura e a gravação voltaria.
    """
    trocados, nao_abrem, faltam = 0, [], []
    for nome in nomes:
        try:
            try:
                antes = guarda.gravado(nome)
            except FileNotFoundError:
                faltam.append(nome)
                continue
            try:
                depois = mudar(antes)
            except protecao.ChaveErrada:
                nao_abrem.append(nome)
                continue
            if depois != antes:
                guarda.substituir(nome, depois)
                trocados += 1
        except Exception as erro:
            raise Parou(nome) from erro
    return trocados, nao_abrem, faltam
