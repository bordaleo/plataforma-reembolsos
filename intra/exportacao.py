"""Tudo o que é da empresa, para ela levar quando sai: uma planilha e os arquivos, abertos, que abrem sem o sistema.

Não vão senhas, segredos do código do celular nem o que é do servidor. Uma tabela nova entra sozinha.
"""
import os
import re
import tempfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.db import connection, models, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from . import assinaturas, copia, docusign_integration, protecao
from .models import DocumentoAssinatura, HistoricoReembolso, ItemReembolso, SegundoFator, SolicitacaoReembolso
from .pessoas import foi_excluida, nome_de
from .textos import FORA_DO_XML

User = get_user_model()

NAO_SAEM = (Permission, Group, ContentType, SegundoFator)
CAMPOS_FORA = {(User, "password")}
MAIOR_CELULA = 32_000
MAIS_LINHAS = 1_048_575  # o Excel não abre mais que isso numa aba
FALHAS_SEGUIDAS = 3
PLANILHA = "dados.xlsx"


class NaoDeu(Exception):
    """A exportação não foi feita. O texto já serve para mostrar a quem rodou o comando."""


def tabelas():
    return [m for m in copia._modelos() if m not in NAO_SAEM and not m._meta.auto_created]


class _Pasta:
    """Onde a exportação é escrita, com o que faltou."""

    def __init__(self, raiz):
        self.raiz, self.arquivos, self.faltam, self.cortados, self.erro = raiz, 0, [], 0, None

    def gravar(self, nome, ler, o_que):
        """`ler` devolve o conteúdo. O que não abrir entra na lista do que falta, e o resto segue."""
        try:
            dados = ler()
        except Exception as erro:  # rede, chave ou arquivo perdido
            self.faltam.append(f"{o_que} ({type(erro).__name__})")
            self.erro = erro
            return False
        destino = self.raiz / nome
        destino.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(destino, "xb") as saida:  # x: dois arquivos nunca ficam com o mesmo nome
            saida.write(dados)
        self.arquivos += 1
        return True


def exportar(pasta, com_docusign=True):
    """Escreve em `pasta`, que não pode existir, e devolve o resumo. Se parar no meio, sobra só a pasta `.parcial`."""
    destino = _conferir_pasta(pasta)
    parcial = destino.with_name(destino.name + ".parcial")
    if parcial.exists():
        raise NaoDeu(f"Sobrou uma exportação incompleta em {parcial}. Apague essa pasta e rode de novo.")
    parcial.mkdir(mode=0o700)
    saida = _Pasta(parcial)
    try:
        linhas = _escrever(saida, com_docusign)
    except protecao.ChaveErrada as erro:
        raise NaoDeu(
            f"DADOS_CHAVE não abre um dado pessoal gravado, e a exportação sairia sem ele. Confira a chave e apague {parcial}."
        ) from erro
    _conferir_planilha(parcial / PLANILHA, linhas)
    _leia_me(saida, linhas)
    parcial.rename(destino)
    return {"linhas": linhas, "arquivos": saida.arquivos, "faltam": saida.faltam, "cortados": saida.cortados}


def _escrever(saida, com_docusign):
    with transaction.atomic(durable=True):
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:  # todas as tabelas como estavam no mesmo instante
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        linhas = _planilha(saida)
        _assinados(saida, com_docusign)
    return linhas


def _conferir_pasta(pasta):
    destino = Path(pasta)
    if not destino.is_absolute():
        raise NaoDeu("Diga o caminho inteiro da pasta.")
    destino = destino.resolve()
    if destino.exists():
        raise NaoDeu("Essa pasta já existe. Diga uma pasta nova, para nada se misturar.")
    if not destino.parent.is_dir():
        raise NaoDeu(f"A pasta {destino.parent} não existe.")
    for proibida in (settings.MEDIA_ROOT, settings.STATIC_ROOT, settings.BASE_DIR):
        if proibida and destino.is_relative_to(Path(proibida).resolve()):
            raise NaoDeu("A pasta não pode ficar dentro do sistema: os dados saem abertos. Escolha outro lugar.")
    return destino


# --- Planilha ---


def _planilha(saida):
    anterior, tempfile.tempdir = tempfile.tempdir, str(saida.raiz)  # se o processo cair, sobra uma pasta só para apagar
    try:
        return _montar_planilha(saida)
    finally:
        tempfile.tempdir = anterior


def _montar_planilha(saida):
    livro, linhas = Workbook(write_only=True), {}
    for modelo in tabelas():
        titulo = str(modelo._meta.verbose_name_plural).capitalize()[:31]
        campos = [c for c in modelo._meta.local_concrete_fields if (modelo, c.name) not in CAMPOS_FORA]
        aba = livro.create_sheet(titulo)
        aba.freeze_panes = "A2"
        for numero, campo in enumerate(campos, 1):
            aba.column_dimensions[get_column_letter(numero)].width = 12 if campo.primary_key else 24
        titulos = []
        for campo in campos:
            titulos.append("Número" if campo.primary_key else str(campo.verbose_name).capitalize())
            if campo.related_model is User:  # o e-mail pode se repetir, e a conta excluída não tem mais o dela
                titulos.append(f"{titulos[-1]} - número da conta")
        aba.append([_negrito(aba, titulo) for titulo in titulos])
        contas = [c.name for c in campos if c.is_relation and c.related_model is User]
        total = 0
        for objeto in modelo._base_manager.select_related(*contas).order_by("pk").iterator(chunk_size=500):
            linha = []
            for campo in campos:
                linha.append(_celula(saida, aba, objeto, campo))
                if campo.related_model is User:
                    linha.append(getattr(objeto, campo.attname))
            aba.append(linha)
            total += 1
            if total > MAIS_LINHAS:
                raise NaoDeu(f"A tabela {titulo} tem linhas demais para uma planilha.")
        linhas[titulo] = total
    livro.save(saida.raiz / PLANILHA)
    return linhas


def _negrito(aba, texto):
    celula = WriteOnlyCell(aba, value=texto)
    celula.font = Font(bold=True)
    return celula


def _celula(saida, aba, objeto, campo):
    if isinstance(campo, models.FileField):
        return _arquivo_do_campo(saida, objeto, campo)
    if isinstance(campo, models.BinaryField):
        return _binario(saida, objeto, campo)
    if campo.is_relation:
        dela = getattr(objeto, campo.name) if campo.related_model in (User, ContentType) else getattr(objeto, campo.attname)
        if not isinstance(dela, User):
            return dela.name if isinstance(dela, ContentType) else dela
        valor = f"{nome_de(dela)} (conta excluída)" if foi_excluida(dela) else dela.email or dela.username
    else:
        exibir = getattr(objeto, f"get_{campo.name}_display", None)
        valor = exibir() if exibir else getattr(objeto, campo.name)
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if isinstance(valor, date) and valor.year < 1900:  # o Excel não conhece: sai como texto
        return f"{valor:%d/%m/}{valor.year:04}"
    if isinstance(valor, datetime):
        return timezone.make_naive(valor) if timezone.is_aware(valor) else valor
    if valor is None or isinstance(valor, (int, float, Decimal, date)):
        return valor
    texto = FORA_DO_XML.sub("", str(valor))
    if len(texto) > MAIOR_CELULA:
        saida.cortados += 1
        texto = texto[:MAIOR_CELULA]
    celula = WriteOnlyCell(aba, value=texto)
    celula.data_type = "s"  # "=..." digitado por alguém é texto, não fórmula
    return celula


def _conferir_planilha(caminho, linhas):
    livro = load_workbook(caminho, read_only=True)
    try:
        lidas = {aba.title: sum(1 for _ in aba.iter_rows(values_only=True)) - 1 for aba in livro.worksheets}
    finally:
        livro.close()
    if lidas != linhas:
        raise NaoDeu("A planilha gravada não tem as mesmas linhas do banco. Confira o espaço em disco e rode de novo.")


# --- Arquivos ---


def _nome(texto):
    """Um nome que qualquer computador aceita, com a extensão."""
    base, extensao = os.path.splitext(os.path.basename(texto))
    return re.sub(r"[^\w-]+", "_", base).strip("_")[:60] + re.sub(r"[^\w.]", "", extensao)[:10].lower()


def _arquivo_do_campo(saida, objeto, campo):
    arquivo = getattr(objeto, campo.name)
    if not arquivo:
        return None
    if isinstance(objeto, ItemReembolso):
        nome = f"comprovantes/pedido-{objeto.solicitacao_id}/item-{objeto.pk}-{_nome(arquivo.name)}"
        o_que = f"comprovante do item {objeto.pk}, pedido {objeto.solicitacao_id}"
    elif isinstance(objeto, DocumentoAssinatura):
        nome = f"documentos/pedido-{objeto.solicitacao_id}-original-{objeto.pk}.pdf"
        o_que = f"documento {objeto.pk}, pedido {objeto.solicitacao_id}"
    else:
        nome = f"arquivos/{objeto._meta.model_name}-{objeto.pk}-{_nome(arquivo.name)}"
        o_que = f"{objeto._meta.verbose_name} {objeto.pk}"

    def ler():
        with arquivo.storage.open(arquivo.name, "rb") as aberto:
            return aberto.read()

    return nome if saida.gravar(nome, ler, o_que) else "não abriu"


def _binario(saida, objeto, campo):
    dados = bytes(getattr(objeto, campo.name) or b"")
    if not dados:
        return None
    tipo = ".pdf" if dados.startswith(b"%PDF") else ".png" if dados.startswith(b"\x89PNG") else ".bin"
    nome = f"empresa/{objeto._meta.model_name}-{campo.name}{tipo}"
    saida.gravar(nome, lambda: dados, nome)
    return nome


def _assinados(saida, com_docusign):
    """O documento com o comprovante de assinaturas, que o sistema monta na hora, e o que ficou no DocuSign."""
    com_assinatura = DocumentoAssinatura.objects.filter(substituido_em=None, assinaturas__isnull=False).distinct()
    for doc in com_assinatura.select_related("solicitacao__user").order_by("solicitacao_id").iterator(chunk_size=100):
        sol = doc.solicitacao
        saida.gravar(
            f"documentos/pedido-{sol.pk}-assinado.pdf", lambda: assinaturas.pdf_final(sol, doc),
            f"documento assinado do pedido {sol.pk}",
        )
    seguidas = 0
    no_docusign = SolicitacaoReembolso.objects.exclude(envelope_id_docusign=None).exclude(envelope_id_docusign="")
    for pk, envelope in no_docusign.order_by("pk").values_list("pk", "envelope_id_docusign"):
        o_que = f"documento do pedido {pk}, que está no DocuSign"
        if not com_docusign or seguidas == FALHAS_SEGUIDAS:
            saida.faltam.append(f"{o_que} (não tentado{': o DocuSign não estava respondendo' if com_docusign else ''})")
        elif saida.gravar(
            f"documentos/pedido-{pk}-docusign.pdf", lambda: docusign_integration.baixar_pdf_assinado(envelope), o_que
        ):
            seguidas = 0
        elif isinstance(saida.erro, docusign_integration.EnvelopeRecusado):
            seguidas = 0  # ele respondeu: o problema é deste envelope
        else:
            seguidas += 1


def _substituidos_no_docusign():
    """O que deixou de valer quando o pedido mudou. O número do envelope só ficou no histórico."""
    historico = HistoricoReembolso.objects.filter(descricao__contains="Envelope do DocuSign: ").order_by("pk")
    return [
        f"pedido {pk}, envelope {achado[1]}" for pk, descricao in historico.values_list("solicitacao_id", "descricao")
        if (achado := re.search(r"Envelope do DocuSign: ([\w-]+)", descricao))
    ]


def _leia_me(saida, linhas):
    ultima = MigrationRecorder.Migration.objects.filter(app="intra").order_by("-name").values_list("name", flat=True).first()
    texto = [
        f"Exportação completa, feita em {timezone.localtime():%d/%m/%Y às %H:%M}. Versão dos dados: {ultima}.", "",
        "ATENÇÃO: tem CPF, dados bancários e comprovantes de pessoas, sem senha. Guarde em lugar protegido.", "",
        f"{PLANILHA}: uma aba para cada tabela. A coluna Número liga uma aba à outra. O número da conta é o da aba de usuários.",
        "comprovantes: uma pasta por pedido. A coluna Anexo dos itens diz qual é cada um.",
        "documentos: o original é o que foi enviado para assinar; o assinado traz também o comprovante das assinaturas.",
        "empresa: o logo e a política, se houver.", "",
        "Não vão: senhas, códigos do celular, grupos e permissões do painel administrativo e registros do servidor. Quem usar outro sistema cria senha nova.", "",
        "Quantos registros há em cada aba:", *(f"- {titulo}: {total}" for titulo, total in linhas.items()), "",
        f"Arquivos: {saida.arquivos}.",
    ]
    if saida.cortados:
        texto += ["", f"{saida.cortados} texto(s) passavam do limite de uma célula do Excel e foram cortados."]
    if substituidos := _substituidos_no_docusign():
        texto += ["", "Documentos que deixaram de valer e continuam só no DocuSign:", *(f"- {item}" for item in substituidos)]
    if saida.faltam:
        texto += ["", "Faltam estes arquivos, que não foram achados ou não abriram:", *(f"- {item}" for item in saida.faltam)]
    (saida.raiz / "LEIA-ME.txt").write_text("\n".join(texto) + "\n", encoding="utf-8-sig")
