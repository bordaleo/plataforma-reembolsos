"""Cópia de segurança do banco e dos arquivos num arquivo cifrado, e a volta dela.

O arquivo é um tar cifrado em blocos com COPIA_CHAVE: `inicio.json`, as linhas de cada tabela, os comprovantes e
documentos, e `fim.json` com as contagens. Cortado, alterado ou fora de ordem, ele não abre.

CPF, PIX e contas entram como estão no banco, ainda cifrados: para usar o que voltou é preciso também a DADOS_CHAVE
que valia no dia da cópia. Os comprovantes e documentos entram abertos, protegidos por COPIA_CHAVE, e a volta os cifra de
novo com a DADOS_CHAVE de agora.
"""
import base64
import json
import logging
import os
import re
import struct
import tarfile
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage
from django.db import connection, models, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import Value
from django.db.models.functions import Cast
from django.utils import timezone

from . import protecao
from .models import (
    ErroDoSistema,
    HistoricoReembolso,
    SinalDoSistema,
    SolicitacaoReembolso,
    TentativaAcesso,
    TipoDespesa,
    get_media_storage,
)
from .registro import motivo

logger = logging.getLogger(__name__)
MARCA = b"REEFLUA-COPIA-1\n"
CONTEXTO = b"reembolsos:copia-de-seguranca:1"  # não mude: outra derivação não abre as cópias já feitas
TAMANHO_DO_INICIO = len(MARCA) + 4 + 16  # a marca da chave e o sal
BLOCO = 1024 * 1024
LINHAS_POR_PARTE = 500
NOME = re.compile(r"copia-(\d{8}-\d{6})-[0-9a-f]{6}\.reeflua")
PARCIAL = ".parcial"
DATA_NO_NOME = "%Y%m%d-%H%M%S"


class Incerto(Exception):
    """A conexão caiu na hora de confirmar: não dá para saber se o banco gravou."""


class NaoDeu(Exception):
    """A cópia ou a volta não foi feita. O texto já serve para mostrar a quem rodou o comando."""


DANIFICADA = "A cópia está incompleta ou danificada. Use outra."


# --- Cifra em blocos ---


def _cofre(chave, sal):
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=sal, info=CONTEXTO).derive(chave.encode()))


def marca(chave):
    """Diz qual chave foi usada, sem revelar a chave."""
    return HKDF(algorithm=hashes.SHA256(), length=4, salt=None, info=CONTEXTO + b":marca").derive(chave.encode())


def _numero(ordem, fim):
    """Nunca se repete na mesma cópia, e cada cópia tem a sua chave, por causa do sal."""
    return ordem.to_bytes(11, "big") + (b"\x01" if fim else b"\x00")


class _Cifrar:
    """Recebe o texto aberto por `write` e grava cifrado. Sem `terminar`, a cópia não abre."""

    def __init__(self, saida):
        sal = os.urandom(16)
        self.saida, self.guardado, self.ordem = saida, bytearray(), 0
        chave = settings.COPIA_CHAVES_SECRETAS[0]
        self.cofre = _cofre(chave, sal)
        self.inicio = MARCA + marca(chave) + sal  # vai junto em cada bloco: mudar o começo também impede de abrir
        saida.write(self.inicio)

    def write(self, dados):
        self.guardado += dados
        while len(self.guardado) > BLOCO:
            self._bloco(bytes(self.guardado[:BLOCO]), fim=False)
            del self.guardado[:BLOCO]
        return len(dados)

    def _bloco(self, dados, fim):
        cifrado = self.cofre.encrypt(_numero(self.ordem, fim), dados, self.inicio)
        self.saida.write(struct.pack(">?I", fim, len(cifrado)) + cifrado)
        self.ordem += 1

    def terminar(self):
        self._bloco(bytes(self.guardado), fim=True)


class _Decifrar:
    """Entrega o texto aberto por `read`, conferindo cada bloco e a ordem deles."""

    def __init__(self, entrada):
        self.entrada, self.aberto, self.ordem, self.acabou = entrada, bytearray(), 0, False
        self.inicio = inicio = entrada.read(TAMANHO_DO_INICIO)
        if len(inicio) != TAMANHO_DO_INICIO or not inicio.startswith(MARCA):
            raise NaoDeu("Este arquivo não é uma cópia de segurança desta plataforma.")
        usada = inicio[len(MARCA):len(MARCA) + 4]
        chaves = [chave for chave in settings.COPIA_CHAVES_SECRETAS if marca(chave) == usada]
        if not chaves:
            raise NaoDeu(
                f"COPIA_CHAVE não abre esta cópia. Ela foi feita com a chave de marca {usada.hex()}, e a de agora tem "
                f"{', '.join(marca(chave).hex() for chave in settings.COPIA_CHAVES_SECRETAS)}."
            )
        self.cofre = _cofre(chaves[0], inicio[-16:])
        self._bloco()

    def _abrir(self, fim, cifrado):
        try:
            return self.cofre.decrypt(_numero(self.ordem, fim), cifrado, self.inicio)
        except InvalidTag as erro:
            raise NaoDeu(DANIFICADA) from erro

    def _bloco(self):
        cabeca = self.entrada.read(5)
        if len(cabeca) != 5:
            raise NaoDeu(DANIFICADA)
        fim, tamanho = struct.unpack(">?I", cabeca)
        if tamanho > BLOCO + 16:
            raise NaoDeu(DANIFICADA)
        self.aberto += self._abrir(fim, self.entrada.read(tamanho))
        self.ordem += 1
        if fim:
            self.acabou = True
            if self.entrada.read(1):
                raise NaoDeu(DANIFICADA)

    def read(self, tamanho):
        while len(self.aberto) < tamanho and not self.acabou:
            self._bloco()
        parte = bytes(self.aberto[:tamanho])
        del self.aberto[:tamanho]
        return parte


# --- O que entra ---


# Entradas abertas e senhas erradas recentes não voltam: depois da restauração, todos entram de novo. Os sinais de saúde
# e os erros são do servidor de antes.
NAO_ENTRAM = (Session, TentativaAcesso, SinalDoSistema, ErroDoSistema)


def _modelos():
    """Todas as tabelas do sistema, menos NAO_ENTRAM. Uma tabela nova entra sozinha."""
    return [
        m for m in apps.get_models(include_auto_created=True)
        if m._meta.managed and not m._meta.proxy and m not in NAO_ENTRAM
    ]


def _campos(modelo):
    return modelo._meta.local_concrete_fields


def _para_json(valor):
    if valor is None or isinstance(valor, (str, int, float)):
        return valor
    if isinstance(valor, Decimal):
        return str(valor)
    if isinstance(valor, (date, datetime)):
        return valor.isoformat()
    if isinstance(valor, (bytes, memoryview)):
        return base64.b64encode(bytes(valor)).decode()
    raise TypeError(f"A cópia não sabe guardar {type(valor).__name__}.")


def _partes_da_tabela(modelo):
    """As linhas em lotes, na ordem da chave. O campo cifrado sai como está gravado, mesmo que não abra."""
    campos = _campos(modelo)
    cifrados = {
        f"{c.attname}_gravado": Cast(c.attname, models.TextField())
        for c in campos if isinstance(c, protecao.CampoProtegido)
    }
    nomes = [f"{c.attname}_gravado" if f"{c.attname}_gravado" in cifrados else c.attname for c in campos]
    tabela, ultimo = modelo._base_manager.order_by("pk").annotate(**cifrados), None
    while True:
        lote = list((tabela if ultimo is None else tabela.filter(pk__gt=ultimo)).values_list("pk", *nomes)[:LINHAS_POR_PARTE])
        if not lote:
            return
        yield {"colunas": [c.attname for c in campos], "linhas": [[_para_json(v) for v in linha[1:]] for linha in lote]}
        ultimo = lote[-1][0]


def arquivos_em_uso():
    """Nome de cada arquivo e onde ele é usado. O nome pode ter o de uma pessoa: não o mostre."""
    return {
        nome: f"{modelo._meta.verbose_name} {pk}"
        for modelo in _modelos() for campo in _campos(modelo) if isinstance(campo, models.FileField)
        for pk, nome in modelo._base_manager.exclude(**{campo.name: ""}).values_list("pk", campo.name) if nome
    }


def _migracoes():
    return sorted(f"{app}.{nome}" for app, nome in MigrationRecorder(connection).applied_migrations())


# --- Numeração: o número de um pedido excluído não pode voltar em outro ---


def _sequencia(cursor, modelo):
    cursor.execute(
        "SELECT pg_get_serial_sequence(%s, %s)",
        [connection.ops.quote_name(modelo._meta.db_table), modelo._meta.pk.column],
    )
    return cursor.fetchone()[0]


def _ultimo_numero(modelo):
    """O maior número já dado nesta tabela, mesmo que a linha tenha saído."""
    if not isinstance(modelo._meta.pk, models.AutoField):
        return 0
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute(f"SELECT last_value, is_called FROM {_sequencia(cursor, modelo)}")
            valor, usado = cursor.fetchone()
            return valor if usado else 0
        cursor.execute("SELECT seq FROM sqlite_sequence WHERE name = %s", [modelo._meta.db_table])
        linha = cursor.fetchone()
        return linha[0] if linha else 0


def _continuar_de(modelo, numero):
    if not isinstance(modelo._meta.pk, models.AutoField):
        return
    numero = max(numero, modelo._base_manager.aggregate(maior=models.Max("pk"))["maior"] or 0)
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            cursor.execute("SELECT setval(%s, %s, %s)", [_sequencia(cursor, modelo), max(numero, 1), numero > 0])
            return
        cursor.execute("DELETE FROM sqlite_sequence WHERE name = %s", [modelo._meta.db_table])
        cursor.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (%s, %s)", [modelo._meta.db_table, numero])


# --- Fazer a cópia ---


def _guardar(pacote, nome, dados):
    if not isinstance(dados, bytes):
        dados = json.dumps(dados, ensure_ascii=False).encode()
    membro = tarfile.TarInfo(nome)
    membro.size = len(dados)
    pacote.addfile(membro, BytesIO(dados))


def _escrever(saida, agora):
    """Escreve a cópia e devolve o que `fim.json` guarda."""
    cifrar = _Cifrar(saida)
    linhas, arquivos, faltam = {}, 0, []
    with tarfile.open(fileobj=cifrar, mode="w|", format=tarfile.PAX_FORMAT, bufsize=BLOCO) as pacote:
        with transaction.atomic(durable=True):
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:  # todas as tabelas como estavam no mesmo instante
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            _guardar(pacote, "inicio.json", {
                "criada_em": agora.isoformat(), "migracoes": _migracoes(), "arquivos_abertos": True,
                "chaves_dos_dados": [marca(chave).hex() for chave in settings.DADOS_CHAVES_SECRETAS],
            })
            for modelo in _modelos():
                total = 0
                for numero, parte in enumerate(_partes_da_tabela(modelo), 1):
                    _guardar(pacote, f"banco/{modelo._meta.label}/{numero:06}.json", parte)
                    total += len(parte["linhas"])
                linhas[modelo._meta.label] = total
            onde = arquivos_em_uso()
            numeros = {modelo._meta.label: _ultimo_numero(modelo) for modelo in _modelos()}
        guarda = get_media_storage()
        for nome in sorted(onde):
            try:
                with guarda.open(nome, "rb") as arquivo:
                    dados = arquivo.read()
            except FileNotFoundError:  # apagado agora, ou já perdido: o resto da cópia vale
                faltam.append(onde[nome])
                continue
            except protecao.ChaveErrada:  # a cópia o levaria sem uso, e uma antiga pode ter ele aberto
                faltam.append(f"{onde[nome]} (não abre com DADOS_CHAVE)")
                continue
            _guardar(pacote, f"arquivos/{nome}", dados)
            arquivos += 1
        fim = {"linhas": linhas, "arquivos": arquivos, "faltam": faltam, "numeros": numeros}
        _guardar(pacote, "fim.json", fim)
    cifrar.terminar()
    return fim


def _exigir_chave():
    if not settings.COPIA_CHAVES_SECRETAS:
        raise NaoDeu("Defina COPIA_CHAVE antes de copiar ou restaurar. Veja .env.example.")


def destino():
    """Onde ficam as cópias: uma pasta ou outro bucket."""
    onde = settings.COPIA_DESTINO
    if not onde:
        raise NaoDeu("Defina COPIA_DESTINO: uma pasta, ou s3://bucket/pasta. Veja .env.example.")
    if not onde.startswith("s3://"):
        if not os.path.isabs(onde):
            raise NaoDeu("COPIA_DESTINO precisa ser o caminho inteiro da pasta, ou s3://bucket/pasta.")
        for proibida in (settings.MEDIA_ROOT, settings.STATIC_ROOT):
            if Path(onde).resolve().is_relative_to(Path(proibida).resolve()):
                raise NaoDeu(
                    "COPIA_DESTINO não pode ficar dentro da pasta dos comprovantes nem da dos arquivos do site: a limpeza "
                    "apagaria as cópias, ou elas ficariam públicas."
                )
        return FileSystemStorage(location=onde, file_permissions_mode=0o600, directory_permissions_mode=0o700)
    balde, _, pasta = onde.removeprefix("s3://").partition("/")
    if not balde or balde == settings.AWS_STORAGE_BUCKET_NAME:
        raise NaoDeu("COPIA_DESTINO precisa de um bucket só para as cópias: o que apagar os comprovantes levaria as duas coisas.")
    from storages.backends.s3boto3 import S3Boto3Storage

    return S3Boto3Storage(
        bucket_name=balde, location=pasta.strip("/"), file_overwrite=False,
        max_memory_size=10 * BLOCO,  # sem isto, ler a cópia de volta a poria inteira na memória
    )


def listar(guarda):
    """Nomes das cópias, da mais nova à mais antiga."""
    try:
        _, nomes = guarda.listdir("")
    except FileNotFoundError:
        return []
    return sorted((nome for nome in nomes if NOME.fullmatch(nome)), reverse=True)


def _apagar_antigas(guarda, agora, nova):
    """Só depois que a nova foi conferida. Devolve quantas saíram e se alguma vencida pode ter ficado."""
    try:
        nomes = guarda.listdir("")[1]
    except Exception:  # a cópia nova já está boa
        logger.exception("Não consegui listar as cópias antigas")
        return 0, True
    limite = timezone.localtime(agora - timedelta(days=settings.COPIA_DIAS)).strftime(DATA_NO_NOME)
    apagadas, ficou = 0, False
    for nome in nomes:
        copia = NOME.fullmatch(nome.removesuffix(PARCIAL))
        if copia and nome != nova and copia[1] < limite:
            try:
                guarda.delete(nome)
                apagadas += 1
            except Exception:
                ficou = True
                logger.exception("Não consegui apagar a cópia antiga %s", nome)
    return apagadas, ficou


def copiar(aceitar_faltando=0):
    """Faz a cópia, lê de volta para conferir e só então apaga as vencidas.

    `aceitar_faltando`: quantos arquivos já se sabe que se perderam.
    """
    _exigir_chave()
    guarda, agora = destino(), timezone.now()
    if not get_user_model()._base_manager.exists():
        # Servidor montado de novo, com o agendador já ligado: a cópia vazia apagaria as boas quando elas vencessem.
        raise NaoDeu(
            "Este banco não tem nenhuma conta. Não fiz a cópia nem apaguei as antigas. Se vai restaurar uma cópia, desligue o "
            "agendador até terminar."
        )
    # O sorteio impede que duas cópias do mesmo segundo tenham o mesmo nome e uma apague a outra.
    nome = f"copia-{timezone.localtime(agora).strftime(DATA_NO_NOME)}-{os.urandom(3).hex()}.reeflua"
    # Numa pasta, só ganha o nome de cópia depois de conferida: um corte de energia não deixa meia cópia na lista.
    numa_pasta = isinstance(guarda, FileSystemStorage)
    gravada = nome + PARCIAL if numa_pasta else nome
    with tempfile.TemporaryFile() as arquivo:  # já cifrado: nada aberto vai para o disco
        fim = _escrever(arquivo, agora)
        tamanho = arquivo.tell()
        arquivo.seek(0)
        try:
            guarda.save(gravada, File(arquivo))
            with guarda.open(gravada, "rb") as salva:
                lida = conferir(salva)
                if lida["fim"] != fim:
                    raise NaoDeu("A cópia gravada não é igual à que foi feita. Rode de novo.")
            if numa_pasta:
                os.replace(guarda.path(gravada), guarda.path(nome))
        except BaseException as erro:
            _desfazer(guarda, [gravada], erro, f" Pode ter ficado uma cópia ruim em COPIA_DESTINO: apague {gravada}.")
            raise
    # Com arquivo faltando, uma cópia antiga pode ser o único lugar onde ele ainda está.
    faltam_demais = len(fim["faltam"]) > aceitar_faltando
    apagadas, ficou = (0, False) if faltam_demais else _apagar_antigas(guarda, agora, nome)
    return {
        "nome": nome, "tamanho": tamanho, "apagadas": apagadas, "vencida_ficou": ficou,
        "faltam_demais": faltam_demais, "nao_abrem": lida["nao_abrem"], **fim,
    }


def _desfazer(guarda, nomes, erro, aviso):
    """Apaga o que esta operação gravou. Se algum ficar, `erro.sobrou` leva o aviso para quem rodou o comando."""
    for nome in nomes:
        try:
            guarda.delete(nome)
        except Exception as outro:  # sem o texto do erro, que traz o nome do comprovante
            logger.error("Não consegui apagar um arquivo que esta operação gravou (%s)", motivo(outro))
            erro.sobrou = aviso


def o_que_sobrou(erro):
    """Para juntar à mensagem do comando: o que pode ter ficado para trás, ou nada."""
    return getattr(erro, "sobrou", "")


COMPROVANTE_FICOU = (
    " Pode ter ficado arquivo desta cópia no lugar dos comprovantes, porque não consegui apagar. Antes de tentar de novo, "
    "use um lugar vazio ou, na volta definitiva, --usar-arquivos-que-ja-estao."
)


# --- Conferir e restaurar ---


def _membros(entrada):
    """Cada parte da cópia, na ordem. Só termina sem erro se o arquivo estiver inteiro."""
    decifrar = _Decifrar(entrada)
    try:
        with tarfile.open(fileobj=decifrar, mode="r|", bufsize=BLOCO) as pacote:
            for membro in pacote:
                pacote.members = []  # senão guardaria todos na memória
                yield membro.name, pacote.extractfile(membro).read()
    except tarfile.TarError as erro:
        raise NaoDeu(DANIFICADA) from erro
    while decifrar.read(BLOCO):
        pass


def _modelo_da_parte(nome):
    try:
        return apps.get_model(nome.split("/")[1])
    except LookupError as erro:
        raise NaoDeu(f"A cópia tem uma tabela que esta versão não conhece ({nome.split('/')[1]}).") from erro


def _nao_abrem(modelo, parte):
    """Quantos dados pessoais desta parte a DADOS_CHAVE de agora não abre."""
    onde = [
        parte["colunas"].index(c.attname) for c in _campos(modelo)
        if isinstance(c, protecao.CampoProtegido) and c.attname in parte["colunas"]
    ]
    total = 0
    for linha in parte["linhas"]:
        for i in onde:
            try:
                protecao.decifrar(linha[i] or "")
            except protecao.ChaveErrada:
                total += 1
    return total


def _abre(dados, inicio):
    """A versão anterior copiava cada arquivo como estava guardado: alguns podem estar cifrados."""
    if (inicio or {}).get("arquivos_abertos"):
        return True
    try:
        protecao.decifrar_arquivo(dados)
    except protecao.ChaveErrada:
        return False
    return True


def conferir(entrada):
    """Lê a cópia inteira sem gravar nada."""
    inicio = fim = None
    linhas, arquivos, nao_abrem = Counter(), 0, 0
    for nome, dados in _membros(entrada):
        if nome == "inicio.json":
            inicio = json.loads(dados)
        elif nome == "fim.json":
            fim = json.loads(dados)
        elif nome.startswith("banco/"):
            parte, modelo = json.loads(dados), _modelo_da_parte(nome)
            linhas[modelo._meta.label] += len(parte["linhas"])
            nao_abrem += _nao_abrem(modelo, parte)
        else:
            arquivos += 1
            nao_abrem += not _abre(dados, inicio)
    if not inicio or not fim or arquivos != fim["arquivos"] or linhas != Counter(fim["linhas"]):
        raise NaoDeu(DANIFICADA)
    return {**inicio, "fim": fim, "nao_abrem": nao_abrem}


def _conferir_versao(da_copia):
    daqui, da_copia = set(_migracoes()), set(da_copia)
    if daqui == da_copia:
        return
    partes = [
        f"{texto}: {', '.join(sorted(nomes))}"
        for texto, nomes in (("só na cópia", da_copia - daqui), ("só neste banco", daqui - da_copia)) if nomes
    ]
    raise NaoDeu(
        "A cópia é de outra versão do sistema. Publique a versão do dia da cópia num banco vazio, restaure e depois "
        f"atualize. Migrações que não batem, {'; '.join(partes)}."
    )


def _exigir_banco_vazio():
    """Só pode ter o que as migrações criam: essas linhas saem e voltam da cópia."""
    com_dados = [
        str(m._meta.verbose_name_plural) for m in _modelos()
        if m not in (ContentType, Permission, Group, TipoDespesa) and m._base_manager.exists()
    ]
    if com_dados:
        raise NaoDeu(
            f"Este banco já tem dados ({', '.join(com_dados)}). Restaure num banco novo, só com as migrações aplicadas."
        )


def _inserir(modelo, parte):
    campos = {c.attname: c for c in _campos(modelo)}
    if set(parte["colunas"]) != set(campos):
        raise NaoDeu(f"As colunas de {modelo._meta.label} não são as desta versão.")
    campos = [campos[nome] for nome in parte["colunas"]]

    def valor(campo, gravado):
        if isinstance(campo, protecao.CampoProtegido) and gravado is not None:
            return Value(gravado, output_field=models.TextField())  # já está cifrado
        if isinstance(campo, models.FileField) and gravado is None:
            return Value(None, output_field=models.TextField())  # senão o Django gravaria vazio
        return campo.to_python(gravado)

    objetos = [
        modelo(**{c.attname: valor(c, v) for c, v in zip(campos, linha)}) for linha in parte["linhas"]
    ]
    lote = max(connection.ops.bulk_batch_size(campos, objetos), 1)
    for i in range(0, len(objetos), lote):
        # `raw`: as datas de criação e de mudança ficam como estavam.
        modelo._base_manager._insert(objetos[i:i + lote], fields=campos, using=connection.alias, raw=True)


def _devolver_arquivo(guarda, nome, dados, usar_os_que_ja_estao, como_esta=False):
    """Grava com o mesmo nome. Devolve se gravou; o que já está lá, igual, só fica se quem restaura pediu.

    `como_esta`: já cifrado, com uma chave que não temos.
    """
    if guarda.exists(nome):
        if not usar_os_que_ja_estao:
            raise NaoDeu(
                "O lugar dos arquivos já tem arquivos desta cópia. Se isto é um teste, use outro bucket ou outra pasta: "
                "excluir um pedido no teste apagaria o comprovante verdadeiro. Se é a volta definitiva, rode com "
                "--usar-arquivos-que-ja-estao."
            )
        if (guarda.gravado(nome) if como_esta else guarda.open(nome).read()) == dados:
            return False
        raise NaoDeu("Já existe outro arquivo com o nome de um da cópia, e ele não foi trocado. Restaure num lugar vazio.")
    try:
        gravado = guarda.gravar_como_esta(nome, dados) if como_esta else guarda.save(nome, ContentFile(dados))
    except BaseException as erro:
        _desfazer(guarda, [nome], erro, COMPROVANTE_FICOU)  # o disco pode ter enchido no meio
        raise
    if gravado != nome:
        erro = NaoDeu("O armazenamento gravou um arquivo com outro nome. Restaure num lugar vazio.")
        _desfazer(guarda, [gravado], erro, COMPROVANTE_FICOU)
        raise erro
    return True


def _tirar_agendamentos():
    """Volta os agendados para "aguardando pagamento" e devolve o número e a data de cada um.

    Senão o sistema os marcaria como pagos sozinho, mesmo que depois da cópia tenham sido adiados, cancelados ou excluídos.
    """
    S = SolicitacaoReembolso
    agendados = S.objects.filter(status=S.STATUS_PAGAMENTO_AGENDADO, pago=False).order_by("pk")
    tirados = list(agendados.values_list("pk", "data_pagamento_programada"))
    for pk, data in tirados:
        HistoricoReembolso.objects.create(
            solicitacao_id=pk, acao="PROGRAMACAO_RETIRADA",
            descricao="Agendamento retirado na restauração da cópia de segurança"
            + (f": estava para {data:%d/%m/%Y}." if data else "."),
        )
    S.objects.filter(pk__in=[pk for pk, _ in tirados]).update(
        status=S.STATUS_AGUARDANDO_PAGAMENTO, data_pagamento_programada=None
    )
    return tirados


def _pode_ter_gravado():
    """Depois de um erro, olha o banco numa conexão nova. Sem conseguir olhar, a resposta é sim."""
    try:
        connection.close()
        return get_user_model()._base_manager.exists() or SolicitacaoReembolso._base_manager.exists()
    except Exception:
        return True


def restaurar(abrir, aceitar_ilegiveis=False, usar_os_que_ja_estao=False):
    """Põe a cópia neste banco vazio. Se algo falhar, o banco e os arquivos ficam como estavam.

    `abrir` devolve a cópia aberta do começo: ela é lida inteira antes de gravar qualquer coisa.
    """
    _exigir_chave()
    with abrir() as entrada:
        lida = conferir(entrada)
    _conferir_versao(lida["migracoes"])
    if lida["nao_abrem"] and not aceitar_ilegiveis:
        tenho = {marca(chave).hex() for chave in settings.DADOS_CHAVES_SECRETAS}
        faltam = [usada for usada in lida["chaves_dos_dados"] if usada not in tenho]
        raise NaoDeu(
            f"DADOS_CHAVE não abre {lida['nao_abrem']} dado(s) desta cópia (CPF, PIX, conta ou arquivo). "
            + (
                f"Acrescente no fim da lista a chave que valia no dia da cópia, de marca {' ou '.join(faltam)}. "
                "Se ela se perdeu, " if faltam else
                "As chaves daquele dia já estão todas aqui: falta uma mais antiga, ou o dado já estava danificado. "
            )
            + "--aceitar-ilegiveis restaura assim mesmo, e as telas que usam esses dados dão erro até serem corrigidos."
        )
    guarda, gravados, modelos, confirmando = get_media_storage(), [], _modelos(), False
    estragados = []  # os que já estão no lugar e não abrem
    try:
        with transaction.atomic(durable=True):
            _exigir_banco_vazio()
            for modelo in [*modelos, *NAO_ENTRAM]:  # o que as migrações criam também está na cópia
                modelo._base_manager.all()._raw_delete(connection.alias)
            with abrir() as entrada:
                for nome, dados in _membros(entrada):
                    if nome.startswith("banco/"):
                        _inserir(_modelo_da_parte(nome), json.loads(dados))
                    elif nome.startswith("arquivos/"):
                        nome = nome.removeprefix("arquivos/")
                        if estragados and not guarda.exists(nome):
                            continue  # já não vai dar: só falta saber quais são os outros
                        fechado = not _abre(dados, lida)  # só com aceitar_ilegiveis
                        if not lida.get("arquivos_abertos") and not fechado:
                            dados = protecao.decifrar_arquivo(dados)
                        try:
                            if _devolver_arquivo(guarda, nome, dados, usar_os_que_ja_estao, como_esta=fechado):
                                gravados.append(nome)
                        except protecao.ChaveErrada:
                            estragados.append(nome)
            if estragados:
                # Os nomes vão só para quem rodou o comando: podem ter dado de pessoa, e não entram no log.
                raise NaoDeu(
                    f"{len(estragados)} arquivo(s) que já estão no lugar não abrem com DADOS_CHAVE:\n"
                    + "\n".join(estragados)
                    + "\nO que está vazio ou danificado, tire de lá. Para os outros, acrescente no fim da lista a chave com que "
                    "foram gravados. Ou restaure num lugar vazio."
                )
            for modelo in modelos:
                _continuar_de(modelo, lida["fim"]["numeros"][modelo._meta.label])
            agendados = _tirar_agendamentos()
            connection.check_constraints()
            confirmando = True
    except BaseException as erro:
        if confirmando and _pode_ter_gravado():
            raise Incerto(
                f"A conexão com o banco falhou ({motivo(erro)}), e não sei se ele gravou. Os arquivos ficaram. Não abra "
                "o sistema assim: comece de novo num banco novo, com --usar-arquivos-que-ja-estao."
            ) from erro
        _desfazer(guarda, gravados, erro, COMPROVANTE_FICOU)
        raise
    return {**lida, "agendados": agendados}
