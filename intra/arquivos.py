"""Comprovantes e documentos: cifrados ao gravar e abertos ao ler, no disco ou no S3.

Vale para tudo o que passa pelos campos de arquivo. O que foi gravado antes, aberto, continua abrindo.
"""
import os
import secrets
from functools import lru_cache

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage

from . import protecao


class Cifrados:
    """Vem antes da classe que grava: ela só vê o conteúdo cifrado."""

    def _save(self, name, content):
        return self._gravar(name, protecao.cifrar_arquivo(b"".join(content.chunks())))

    def _open(self, name, mode="rb"):
        return ContentFile(protecao.decifrar_arquivo(self.gravado(name)), name=name)

    def _gravar(self, nome, dados):
        return super()._save(nome, ContentFile(dados))

    def gravado(self, nome):
        """O conteúdo como está guardado, sem abrir a cifra."""
        with super()._open(nome) as arquivo:
            return arquivo.read()

    def substituir(self, nome, dados):
        """Troca o conteúdo guardado, no mesmo nome. Se cair no meio, fica o antigo inteiro."""
        self._gravar(nome, dados)  # no S3, gravar no mesmo nome já é assim


class NoDisco(Cifrados, FileSystemStorage):
    def substituir(self, nome, dados):
        # Nome curto: o do arquivo já pode estar no limite do disco.
        novo = self._gravar(os.path.join(os.path.dirname(nome), f"{secrets.token_hex(8)}.troca"), dados)
        try:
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
            antes = guarda.gravado(nome)
            depois = mudar(antes)
            if depois != antes:
                guarda.substituir(nome, depois)
                trocados += 1
        except FileNotFoundError:
            faltam.append(nome)
        except protecao.ChaveErrada:
            nao_abrem.append(nome)
        except Exception as erro:
            raise Parou(nome) from erro
    return trocados, nao_abrem, faltam
