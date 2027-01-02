"""CPF, chave PIX, agência, conta, o segredo do código do celular e os arquivos: guardados cifrados, abertos só dentro do sistema.

As chaves vêm de DADOS_CHAVE: a primeira cifra, todas decifram. Para trocar, ponha a nova
na frente, rode `python manage.py trocar_chave` e só depois tire a antiga.
"""
import base64
import os
import re
import shutil
from functools import lru_cache
from io import BytesIO

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import algorithms, Cipher, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.core.exceptions import FieldError
from django.db import models
from django.db.models import Value
from django.db.models.functions import Cast

PREFIXO = "c1:"
FORMATO = re.compile(PREFIXO + r"gAAAA[\w-]{93,}={0,2}")  # só o prefixo não basta: alguém pode ter digitado "c1:"
INICIO = PREFIXO + "gAAAA"  # todo texto cifrado começa assim
CONTEXTO = b"reembolsos:dados-pessoais:1"  # não mude: outra derivação não abre o que já foi gravado
LOTE = 500
MARCA_ARQUIVO = b"REEFLUA-ARQUIVO-1\n"  # todo arquivo cifrado começa assim
CONTEXTO_ARQUIVO = b"reembolsos:arquivos:1"  # não mude, pelo mesmo motivo
SORTEIO = 12
PROVA = 16  # bytes no fim do arquivo cifrado, que conferem o conteúdo
A_MAIS = len(MARCA_ARQUIVO) + SORTEIO + PROVA  # bytes que a cifra acrescenta a cada arquivo
PEDACO = 64 * 1024
NAO_ABRE = "Um arquivo guardado não abre: falta a chave dele em DADOS_CHAVE, ou ele foi danificado."
# Os campos cifrados de cada modelo.
CAMPOS = {
    "PerfilSolicitante": ("chave_pix", "cpf_pix", "agencia", "conta_numero", "cpf_transferencia"),
    "SegundoFator": ("segredo", "reservas"),
    "SolicitacaoReembolso": ("pix_chave", "pix_cpf", "transf_agencia", "transf_conta_numero", "transf_cpf"),
}


class ChaveErrada(Exception):
    """O dado gravado não abre: falta a chave dele em DADOS_CHAVE, ou ele foi danificado."""


@lru_cache(maxsize=4)
def _cofre(chaves):
    return MultiFernet([
        Fernet(base64.urlsafe_b64encode(
            HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CONTEXTO).derive(chave.encode())
        ))
        for chave in chaves
    ])


def _cofre_atual():
    return _cofre(tuple(settings.DADOS_CHAVES_SECRETAS))


def cifrado(texto):
    return FORMATO.fullmatch(texto) is not None


def cifrar(texto):
    return PREFIXO + _cofre_atual().encrypt(texto.encode()).decode()


def decifrar(texto):
    """Texto aberto. Sem o formato de cifrado, é um valor antigo e volta como está."""
    if not cifrado(texto):
        if texto.startswith(INICIO):
            # Mostrar ou cifrar de novo esconderia o estrago.
            raise ChaveErrada("Um dado pessoal gravado está danificado: o texto cifrado foi cortado ou alterado.")
        return texto
    try:
        return _cofre_atual().decrypt(texto[len(PREFIXO):].encode()).decode().replace("\x00", "")
    except InvalidToken:
        raise ChaveErrada(
            "Não consegui abrir um dado pessoal gravado. Confira DADOS_CHAVE: "
            "a chave usada para gravar precisa estar na lista."
        ) from None


@lru_cache(maxsize=8)
def _chave_de_arquivos(chave):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=CONTEXTO_ARQUIVO).derive(chave.encode())


def cifrar_em(pedacos, destino):
    """Cifra um pedaço de cada vez, para o arquivo grande não ocupar a memória. Quem abre é `decifrar_em` ou `decifrar_arquivo`."""
    sorteio = os.urandom(SORTEIO)
    chave = _chave_de_arquivos(settings.DADOS_CHAVES_SECRETAS[0])
    cifra = Cipher(algorithms.AES(chave), modes.GCM(sorteio)).encryptor()
    cifra.authenticate_additional_data(MARCA_ARQUIVO)
    destino.write(MARCA_ARQUIVO + sorteio)
    for pedaco in pedacos:
        destino.write(cifra.update(pedaco))
    destino.write(cifra.finalize() + cifra.tag)


def cifrar_arquivo(dados):
    cifrado = BytesIO()
    cifrar_em([dados], cifrado)
    return cifrado.getvalue()


def _abrir_arquivo(dados, chave):
    """O conteúdo aberto, ou None se não é desta chave ou foi danificado."""
    inicio = len(MARCA_ARQUIVO) + SORTEIO
    try:
        # memoryview: sem ela, o corte copiaria o arquivo inteiro.
        return AESGCM(_chave_de_arquivos(chave)).decrypt(
            dados[len(MARCA_ARQUIVO):inicio], memoryview(dados)[inicio:], MARCA_ARQUIVO
        )
    except (InvalidTag, ValueError):  # ValueError: cortado no sorteio
        return None


def _tem_marca(comeco):
    """Sem a marca, é um arquivo antigo, gravado aberto."""
    if len(comeco) < len(MARCA_ARQUIVO) and MARCA_ARQUIVO.startswith(comeco):
        raise ChaveErrada("Um arquivo guardado está vazio ou foi cortado no começo.")
    return comeco.startswith(MARCA_ARQUIVO)


def _abrir_em(origem, destino, chave):
    """Devolve se abriu. Se não é desta chave ou foi danificado, `destino` volta a ficar vazio."""
    origem.seek(len(MARCA_ARQUIVO))
    sorteio = origem.read(SORTEIO)
    if len(sorteio) < SORTEIO:
        return False
    cifra = Cipher(algorithms.AES(_chave_de_arquivos(chave)), modes.GCM(sorteio)).decryptor()
    cifra.authenticate_additional_data(MARCA_ARQUIVO)
    fim = b""
    while pedaco := origem.read(PEDACO):
        fim += pedaco
        destino.write(cifra.update(fim[:-PROVA]))
        fim = fim[-PROVA:]
    try:
        cifra.finalize_with_tag(fim)
    except (InvalidTag, ValueError):  # ValueError: cortado antes do fim da prova
        destino.seek(0)
        destino.truncate()
        return False
    return True


def decifrar_em(origem, destino):
    """O mesmo que `decifrar_arquivo`, de um arquivo para outro, sem ocupar a memória com o conteúdo.

    Só use `destino` depois que esta função voltar: antes do fim, ainda não se sabe se o conteúdo é o que foi gravado.
    """
    comeco = origem.read(len(MARCA_ARQUIVO))
    if not _tem_marca(comeco):
        destino.write(comeco)
        shutil.copyfileobj(origem, destino, PEDACO)
    elif not any(_abrir_em(origem, destino, chave) for chave in settings.DADOS_CHAVES_SECRETAS):
        raise ChaveErrada(NAO_ABRE)


def decifrar_arquivo(dados):
    """Conteúdo aberto. Sem a marca, é um arquivo antigo e volta como está."""
    if not _tem_marca(dados):
        return dados
    for chave in settings.DADOS_CHAVES_SECRETAS:
        if (aberto := _abrir_arquivo(dados, chave)) is not None:
            return aberto
    raise ChaveErrada(NAO_ABRE)


def recifrar_arquivo(dados):
    """Cifrado com a primeira chave. O que já está assim volta igual."""
    if dados.startswith(MARCA_ARQUIVO) and _abrir_arquivo(dados, settings.DADOS_CHAVES_SECRETAS[0]) is not None:
        return dados
    return cifrar_arquivo(decifrar_arquivo(dados))


class CampoProtegido(models.CharField):
    """Texto cifrado no banco. `max_length` vale para o texto digitado, não para o gravado."""

    def db_type(self, connection):
        return "text"

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value and "\x00" in value:
            # Cifrado passaria pelo PostgreSQL, que depois não aceitaria o texto aberto na volta da migração.
            raise ValueError(f"{self.name}: caractere nulo não é aceito.")
        return cifrar(value) if value else value

    def from_db_value(self, value, expression, connection):
        return decifrar(value) if value else value

    def get_lookup(self, nome):
        # O mesmo texto cifrado duas vezes dá resultados diferentes: a busca nunca acharia nada.
        if nome != "isnull":
            raise FieldError(f"{self.name} é cifrado no banco: use só isnull, não dá para buscar por ele.")
        return super().get_lookup(nome)


def regravar(modelo, campos, mudar, banco="default"):
    """Troca o texto gravado por `mudar(texto)`, sem `save()`. Devolve quantos registros mudaram.

    Chame dentro de uma transação: as linhas ficam presas até o fim.
    """
    registros = modelo._base_manager.using(banco)
    gravados = {f"{campo}_gravado": Cast(campo, models.TextField()) for campo in campos}
    ultimo = total = 0
    while True:
        lote = list(
            registros.select_for_update().filter(pk__gt=ultimo).order_by("pk")
            .annotate(**gravados).values("pk", *gravados)[:LOTE]
        )
        if not lote:
            return total
        for linha in lote:
            novos = {}
            for campo in campos:
                texto = linha[f"{campo}_gravado"]
                try:
                    novo = mudar(texto) if texto else texto
                except ChaveErrada as erro:
                    raise ChaveErrada(f"{modelo.__name__} nº {linha['pk']}, campo {campo}: {erro}") from None
                if novo != texto:
                    novos[campo] = Value(novo, output_field=models.TextField())
            if novos:
                registros.filter(pk=linha["pk"]).update(**novos)
                total += 1
        ultimo = lote[-1]["pk"]
