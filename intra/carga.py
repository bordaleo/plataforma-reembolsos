"""Carga de pessoas, programas e códigos por planilha.

Confere tudo antes e grava tudo ou nada. Só acrescenta: não muda nem apaga o que já existe.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import gestores
from .catalogo import _programas_centro_custo
from .formulario import MAIOR_CENTRO_DE_CUSTO, MAIOR_TEXTO
from .forms import EmailQueRecebe
from .models import CentroCusto, GestorAutorizado, PerfilSolicitante, Programa, RegraUsuario
from .pessoas import CONTA_PARADA, travar_contas
from .textos import nome_visivel

User = get_user_model()

PESSOAS, PROGRAMAS, CODIGOS = "Pessoas", "Programas", "Códigos"
ABAS = {PESSOAS: ("Nome", "E-mail", "Gestor"), PROGRAMAS: ("Programa",), CODIGOS: ("Programa", "Código", "Descrição")}
MAIS_LINHAS = 1000  # por aba
MAIOR_ARQUIVO_MB = 2
MAIOR_ABERTO = 20_000_000  # o xlsx é um zip: o tamanho que conta é o de depois de abrir
MAIOR_NOME = PerfilSolicitante._meta.get_field("nome_solicitante").max_length
MAIOR_DESCRICAO = 200
SIM_OU_NAO = {"sim": True, "s": True, "x": True, "nao": False, "n": False, "": False}
VALIDADE = timedelta(hours=1)
SELO = "intra.carga"
NAO_ABRE = "O arquivo não abre como planilha do Excel (.xlsx). Baixe o modelo, preencha e envie de novo."


class NaoDa(Exception):
    """Por que a carga parou, para mostrar à pessoa."""


@dataclass
class Plano:
    """O que a planilha vai fazer. Com um erro, nada é gravado."""

    pessoas: list = field(default_factory=list)  # (nome, e-mail, é gestor)
    viram_gestor: list = field(default_factory=list)  # e-mail de quem já tem conta
    programas: list = field(default_factory=list)
    codigos: list = field(default_factory=list)  # (programa, código, descrição)
    ja_existem: int = 0
    avisos: list = field(default_factory=list)
    erros: list = field(default_factory=list)

    @property
    def tem_novo(self):
        return bool(self.pessoas or self.viram_gestor or self.programas or self.codigos)


def modelo():
    """A planilha vazia. As colunas são texto, para o Excel não trocar um código por data ou número."""
    livro = Workbook()
    ajuda = livro.active
    ajuda.title = "Como preencher"
    for linha in (
        "Preencha as abas Pessoas, Programas e Códigos. A aba que você não usar pode ficar vazia.",
        "Não mude o nome das abas nem os títulos da primeira linha.",
        "",
        "Pessoas: nome, e-mail e, na coluna Gestor, sim para quem faz a primeira aprovação. Vazio é não.",
        "Programas: um nome por linha. É o centro de custo escolhido no pedido.",
        "Códigos: o programa, o código do orçamento e a descrição. O programa pode estar na aba Programas ou já existir.",
        "",
        "Cada pessoa completa os dados de pagamento no primeiro acesso. Não ponha CPF, PIX nem conta aqui.",
        f"Até {MAIS_LINHAS} linhas em cada aba. O que já existe na plataforma não é mudado.",
    ):
        ajuda.append([linha])
    ajuda.column_dimensions["A"].width = 110
    for nome, colunas in ABAS.items():
        aba = livro.create_sheet(nome)
        aba.freeze_panes = "A2"
        for n, titulo in enumerate(colunas, 1):
            celula = aba.cell(1, n, titulo)
            celula.font, celula.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2C3E50")
            aba.column_dimensions[get_column_letter(n)].width = 40 if titulo != "Gestor" else 12
            for linha in range(2, MAIS_LINHAS + 2):
                aba.cell(linha, n).number_format = "@"
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


# --- Ler ---


def _igual(texto):
    """Para comparar títulos: sem acento, maiúscula nem sinal."""
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode().lower())


def _texto(celula):
    """O que a pessoa vê na célula. Levanta ValueError se o Excel trocou o que ela digitou."""
    valor = celula.value
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "sim" if valor else "não"
    if isinstance(valor, (date, datetime, time, timedelta)):
        raise ValueError("o Excel transformou o texto em data. Formate a coluna como Texto e digite de novo.")
    if isinstance(valor, float) and not valor.is_integer():
        raise ValueError("o Excel guardou como número, e um zero no fim se perde. Formate a coluna como Texto e digite de novo.")
    if isinstance(valor, (int, float)):
        zeros = re.fullmatch("0+", celula.number_format or "")
        return str(int(valor)).zfill(len(zeros[0]) if zeros else 0)
    return nome_visivel(str(valor))


def ler(arquivo):
    """As linhas preenchidas de cada aba, com o número da linha, e os erros da leitura."""
    if arquivo.size > MAIOR_ARQUIVO_MB * 1024 * 1024:
        raise NaoDa(f"A planilha passa de {MAIOR_ARQUIVO_MB} MB. Use o modelo, só com os dados pedidos.")
    try:
        with ZipFile(arquivo) as pacote:
            aberto = sum(parte.file_size for parte in pacote.infolist())
    except (BadZipFile, ValueError, OSError) as erro:
        raise NaoDa(NAO_ABRE) from erro
    if aberto > MAIOR_ABERTO:
        raise NaoDa("A planilha é grande demais por dentro. Copie só os dados para o modelo e envie de novo.")
    arquivo.seek(0)
    try:
        livro = load_workbook(arquivo, read_only=True, data_only=True)
        return _ler_abas(livro)
    except NaoDa:
        raise
    except Exception as erro:  # o openpyxl levanta de tudo com arquivo estragado
        raise NaoDa(NAO_ABRE) from erro


def _ler_abas(livro):
    abas = {_igual(aba.title): aba for aba in livro.worksheets}
    dados, erros = {nome: [] for nome in ABAS}, []
    if not any(_igual(nome) in abas for nome in ABAS):
        raise NaoDa(f"A planilha não tem as abas {', '.join(ABAS)}. Baixe o modelo e preencha nele.")
    for nome, colunas in ABAS.items():
        aba = abas.get(_igual(nome))
        if aba is None:
            continue
        aba.reset_dimensions()  # o tamanho escrito no arquivo pode estar errado, e as linhas sumiriam
        linhas = aba.iter_rows(max_col=len(colunas))
        titulos = [_igual(celula.value) for celula in next(linhas, ())]
        if titulos != [_igual(coluna) for coluna in colunas]:
            raise NaoDa(f"Na aba {nome}, a primeira linha precisa ter: {', '.join(colunas)}. Baixe o modelo e preencha nele.")
        for numero, celulas in enumerate(linhas, 2):
            if all(celula.value is None or not str(celula.value).strip() for celula in celulas):
                continue
            if len(dados[nome]) == MAIS_LINHAS:
                raise NaoDa(f"A aba {nome} tem mais de {MAIS_LINHAS} linhas. Divida em mais de uma planilha.")
            textos = []
            for coluna, celula in zip(colunas, celulas):
                try:
                    textos.append(_texto(celula))
                except ValueError as erro:
                    erros.append((nome, numero, f"{coluna}: {erro}"))
                    textos.append(None)
            textos += [""] * (len(colunas) - len(textos))
            dados[nome].append([numero, *textos])
    if not any(dados.values()):
        raise NaoDa("A planilha está vazia.")
    return dados, erros


# --- Conferir ---


def conferir(dados, erros=()):
    """O plano com o que é novo, o que já existe e os erros por linha. Não grava nada."""
    plano = Plano(erros=list(erros))
    _conferir_pessoas(dados[PESSOAS], plano)
    programas = _conferir_programas(dados[PROGRAMAS], plano)
    _conferir_codigos(dados[CODIGOS], programas, plano)
    ordem = list(ABAS)
    plano.erros.sort(key=lambda erro: (ordem.index(erro[0]), erro[1]))
    return plano


def _email(texto):
    try:
        email = EmailQueRecebe(max_length=254, error_messages={"required": "falta o e-mail."}).clean(texto).lower()
    except ValidationError as erro:
        return "", " ".join(erro.messages)
    return email, ""


def _conferir_pessoas(linhas, plano):
    if not linhas:
        return
    contas = {}
    for pk, email, ativa in User.objects.order_by("is_active", "-pk").values_list("pk", "email", "is_active"):
        if email:
            contas[gestores.normalizar(email)] = (pk, ativa)  # com o e-mail repetido, vale a ativa mais antiga
    usuarios = {nome.lower() for nome in User.objects.values_list("username", flat=True)}
    papeis = {}
    for email, papel in RegraUsuario.objects.values_list("user__email", "role"):
        papeis.setdefault(gestores.normalizar(email), set()).add(papel)
    recusados = set(GestorAutorizado.objects.filter(situacao=GestorAutorizado.RECUSADO).values_list("email", flat=True))
    vistos = {}
    for numero, nome, escrito, marca in linhas:
        erro = lambda texto: plano.erros.append((PESSOAS, numero, texto))  # noqa: B023, E731
        if None in (nome, escrito, marca):
            continue  # a leitura já disse o que houve
        email, motivo = _email(escrito)
        if motivo:
            erro(f"{escrito[:80]}: {motivo}" if escrito else motivo)
            continue
        if email in vistos:
            erro(f"{email} já está na linha {vistos[email]}.")
            continue
        vistos[email] = numero
        gestor = SIM_OU_NAO.get(_igual(marca))
        if gestor is None:
            erro(f'Gestor: escreva sim ou não. Está "{marca[:40]}".')
            continue
        dele = papeis.get(email, set())
        if gestor and RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO in dele and RegraUsuario.ROLE_GESTOR not in dele:
            erro(gestores.SO_FINANCEIRO.format(email))
            continue
        if email in contas:
            plano.ja_existem += 1
            if not contas[email][1]:
                plano.avisos.append(f"{email}: a conta está desativada e continua assim.")
            elif gestor and RegraUsuario.ROLE_GESTOR not in dele:
                plano.viram_gestor.append(email)
            elif not gestor and RegraUsuario.ROLE_GESTOR in dele:
                plano.avisos.append(f"{email} já é gestor e continua. Para tirar, use a tela Gestores.")
        elif not nome:
            erro("falta o nome.")
            continue
        elif len(nome) > MAIOR_NOME:
            erro(f"o nome pode ter até {MAIOR_NOME} letras.")
            continue
        elif email[:150] in usuarios:
            erro(f"{email} é o nome de usuário de uma conta sem este e-mail. Peça ao administrador para completar a conta.")
            continue
        else:
            plano.pessoas.append((nome, email, gestor))
        if gestor and email in recusados:
            plano.avisos.append(f"{email} estava como não autorizado e passa a ser gestor.")


def _conferir_programas(linhas, plano):
    """Devolve {nome em minúsculas: nome como está ou vai ficar gravado}."""
    programas = {nome.lower(): nome for nome in reversed(_programas_centro_custo())}
    vistos = {}
    for numero, nome in linhas:
        if nome is None:
            continue
        if not nome or len(nome) > MAIOR_CENTRO_DE_CUSTO:
            plano.erros.append((PROGRAMAS, numero, f"o nome pode ter até {MAIOR_CENTRO_DE_CUSTO} letras." if nome else "falta o nome."))
        elif nome.lower() in vistos:
            plano.erros.append((PROGRAMAS, numero, f"{nome} já está na linha {vistos[nome.lower()]}."))
        else:
            vistos[nome.lower()] = numero
            if nome.lower() in programas:
                plano.ja_existem += 1
            else:
                programas[nome.lower()] = nome
                plano.programas.append(nome)
    return programas


def _conferir_codigos(linhas, programas, plano):
    if not linhas:
        return
    gravados = {}
    for programa, codigo, descricao in CentroCusto.objects.exclude(CODIGO=None).values_list("PROGRAMA", "CODIGO", "DESCRICAO"):
        gravados.setdefault((programa, codigo.strip()), descricao or "")
    vistos = {}
    for numero, programa, codigo, descricao in linhas:
        if None in (programa, codigo, descricao):
            continue
        maior = MAIOR_TEXTO["cod_despesa"]
        faltam = [nome for nome, texto in zip(ABAS[CODIGOS], (programa, codigo, descricao)) if not texto]
        oficial = programas.get(programa.lower())
        if faltam:
            motivo = f"falta preencher: {', '.join(faltam)}."
        elif oficial is None:
            motivo = f'o programa "{programa[:80]}" não existe nem está na aba {PROGRAMAS}.'
        elif len(codigo) > maior:
            motivo = f"o código pode ter até {maior} letras."
        elif len(descricao) > MAIOR_DESCRICAO:
            motivo = f"a descrição pode ter até {MAIOR_DESCRICAO} letras."
        elif (oficial, codigo) in vistos:
            motivo = f"o código {codigo} de {oficial} já está na linha {vistos[oficial, codigo]}."
        else:
            motivo = ""
        if motivo:
            plano.erros.append((CODIGOS, numero, motivo))
            continue
        vistos[oficial, codigo] = numero
        if (oficial, codigo) not in gravados:
            plano.codigos.append((oficial, codigo, descricao))
            continue
        plano.ja_existem += 1
        if gravados[oficial, codigo].strip() != descricao:
            plano.avisos.append(f"O código {codigo} de {oficial} já existe com outra descrição, que continua a mesma.")


# --- Entre a conferência e a gravação ---


def selar(dados, quem):
    """Os dados conferidos, para a tela devolver ao gravar. Quem mexer no texto invalida o selo."""
    return signing.dumps([quem.pk, dados], salt=SELO, compress=True)


def abrir_selo(texto, quem):
    try:
        dono, dados = signing.loads(texto or "", salt=SELO, max_age=VALIDADE)
    except signing.BadSignature as erro:  # inclui o vencido
        raise NaoDa("A conferência venceu. Envie a planilha de novo.") from erro
    if dono != quem.pk:
        raise NaoDa("Esta planilha foi conferida por outra pessoa. Envie de novo.")
    return dados


# --- Gravar ---


def gravar(dados, quem):
    """Grava tudo ou nada. Devolve o plano feito e os pedidos que passaram a esperar por um gestor."""
    try:
        with transaction.atomic():
            return _gravar(dados, quem)
    except IntegrityError as erro:  # alguém criou a mesma conta ou o mesmo programa neste instante
        raise NaoDa("Alguém mudou os cadastros agora, e nada foi gravado. Envie a planilha de novo.") from erro
    except gestores.NaoPodeAutorizar as erro:
        raise NaoDa(f"{erro} Nada foi gravado.") from erro


def _gravar(dados, quem):
    if connection.vendor == "postgresql":  # uma carga por vez: o código não tem trava no banco contra repetição
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [SELO])
    antes = conferir(dados)
    # A ordem de sempre: lista de gestores, pedidos, contas.
    emails = [email for _, email, _ in antes.pessoas] + antes.viram_gestor
    gestores.travar(*emails, pedidos=True)
    donos = User.objects.filter(email__in=antes.viram_gestor).values_list("pk", flat=True)
    eu = travar_contas(quem.pk, *donos).get(quem.pk)
    if not eu or not eu.is_active:
        raise NaoDa(CONTA_PARADA)
    if not eu.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO).exists():
        raise NaoDa("Acesso restrito ao financeiro.")
    plano = conferir(dados)  # de novo, agora com tudo parado
    if [plano.pessoas, plano.viram_gestor] != [antes.pessoas, antes.viram_gestor]:  # há conta que ninguém travou
        raise NaoDa("Alguém mudou os cadastros agora, e nada foi gravado. Envie a planilha de novo.")
    if plano.erros:
        aba, linha, motivo = plano.erros[0]
        raise NaoDa(f"Algo mudou depois da conferência, e nada foi gravado. {aba}, linha {linha}: {motivo}")

    ordem = Programa.objects.aggregate(maior=Max("ordem"))["maior"] or 0
    Programa.objects.bulk_create(Programa(nome=nome, ordem=min(ordem + n, 32767)) for n, nome in enumerate(plano.programas, 1))
    CentroCusto.objects.bulk_create(CentroCusto(PROGRAMA=p, CODIGO=c, DESCRICAO=d) for p, c, d in plano.codigos)
    for nome, email, _ in plano.pessoas:
        user = User.objects.create_user(username=email[:150], email=email)
        PerfilSolicitante.objects.create(user=user, nome_solicitante=nome)
        gestores.conceder_se_autorizado(user)
        gestores.ligar_pedidos(user)
    esperavam = []
    for email in [email for _, email, gestor in plano.pessoas if gestor] + plano.viram_gestor:
        esperavam += [(sol, email) for sol in gestores.autorizar(email, eu)]
    return plano, esperavam
