"""Comprovantes e documentos: cifrados ao gravar e abertos ao ler, no disco ou no S3.

Vale para tudo o que passa pelos campos de arquivo. O que foi gravado antes, aberto, continua abrindo.
"""
import os
import secrets
import tempfile
import time
from contextlib import contextmanager
from functools import lru_cache
from io import UnsupportedOperation

from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage

from . import protecao

NA_MEMORIA = 2_500_000  # bytes; o que passa disso fica num arquivo temporário, que some ao fechar
# No S3: segundos para conectar, segundos à espera de resposta e quantas vezes perguntar.
PARA_CONECTAR, PARA_RESPONDER, TENTATIVAS = 3, 10, 2
ABRIR_ATE = 34  # segundos desde o começo da página: um que não responde leva 21, e o servidor derruba a página aos 60


class SemPastaTemporaria(OSError):
    """O Python diz FileNotFoundError também quando o servidor não tem onde pôr o temporário. O arquivo guardado não se perdeu."""


class Temporario(tempfile.SpooledTemporaryFile):
    """Na memória até `max_size` e, daí em diante, no disco. Some ao fechar."""

    def fileno(self):
        # O gunicorn pergunta por ele em toda resposta, e o do Python responde passando para o disco até o que cabe na memória.
        if not self._rolled:
            raise UnsupportedOperation("fileno")
        return super().fileno()


class Aberto(File):
    """O conteúdo aberto, só até fechar. Reabrir lê de novo do lugar."""

    def __init__(self, guarda, nome):
        self._abrir = lambda: guarda.aberto(nome)
        super().__init__(self._abrir(), name=nome)

    def open(self, mode=None):
        if self.closed:
            self.file = self._abrir()
        return super().open(mode)

    def close(self):
        self.file.close()


class Cifrados:
    """Vem antes da classe que grava: ela só vê o conteúdo cifrado."""

    remoto = False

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

    def aberto(self, nome):
        """Um arquivo temporário com o conteúdo já conferido. Quem chama fecha."""
        temporario = Temporario(max_size=NA_MEMORIA)
        try:
            with self._como_esta(nome) as gravado:
                protecao.decifrar_em(gravado, temporario)
            temporario.seek(0)
        except BaseException:
            temporario.close()
            raise
        return temporario

    def gravado(self, nome):
        """O conteúdo como está guardado, sem abrir a cifra."""
        with self._como_esta(nome) as arquivo:
            return arquivo.read()

    @contextmanager
    def _como_esta(self, nome):
        with super()._open(nome) as arquivo:  # se ele não existe, o erro sai daqui
            try:
                yield arquivo
            except FileNotFoundError as erro:
                raise SemPastaTemporaria("O servidor está sem pasta temporária.") from erro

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
    from botocore.config import Config
    from storages.backends.s3boto3 import S3Boto3Storage

    class NoS3(Cifrados, S3Boto3Storage):
        remoto = True
        max_memory_size = NA_MEMORIA  # sem isto, a biblioteca baixaria o arquivo inteiro para a memória

        def __init__(self, **opcoes):
            super().__init__(**opcoes)
            # Somado ao que a biblioteca montou: AWS_S3_CLIENT_CONFIG tomaria o lugar da assinatura, do endereço e do proxy.
            self.client_config = self.client_config.merge(Config(
                connect_timeout=PARA_CONECTAR, read_timeout=PARA_RESPONDER, retries={"total_max_attempts": TENTATIVAS},
            ))
            self.transfer_config.num_download_attempts = 1  # as tentativas acima já valem para cada pedido

    return NoS3


def nao_respondeu(erro):
    """O S3 está fora, e os outros arquivos também não abririam. O arquivo que falta ou não abre não conta."""
    from botocore.exceptions import BotoCoreError, ClientError
    from s3transfer.exceptions import RetriesExceededError

    if isinstance(erro, ClientError):
        return erro.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) >= 500
    return isinstance(erro, (BotoCoreError, RetriesExceededError))


class EmSequencia:
    """Vários arquivos na mesma página: quando o S3 não responde, ou o tempo está no fim, os outros não são tentados."""

    def __init__(self, comeco=None):
        self.comeco = time.monotonic() if comeco is None else comeco
        self.parou = False

    def ha_tempo(self, guarda):
        return not guarda.remoto or time.monotonic() - self.comeco < ABRIR_ATE

    def segue(self, guarda):
        return not self.parou and self.ha_tempo(guarda)

    def falhou(self, erro):
        self.parou = self.parou or nao_respondeu(erro)


def da_pagina(request):
    """Um só para a página inteira: medir, conferir, guardar e apagar dividem o mesmo tempo."""
    if not hasattr(request, "seguidos"):
        request.seguidos = EmSequencia()
    return request.seguidos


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
