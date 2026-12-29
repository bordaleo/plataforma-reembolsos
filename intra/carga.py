"""Carga de pessoas, programas e códigos por planilha.

Confere tudo antes e grava tudo ou nada. Só acrescenta: não muda nem apaga o que já existe.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from io import BytesIO
from itertools import repeat
from zipfile import ZipFile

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
MAIS_GESTORES = 100  # novos em cada planilha: autorizar um pede perto de 30 consultas
MAIOR_ARQUIVO_MB = 2
# O xlsx é um zip de XML: o que pesa é o tamanho depois de abrir e a quantidade de marcas.
MAIOR_ABERTO = 10_000_000
MAIS_MARCAS = 300_000  # o modelo cheio tem perto de 40 mil
MAIS_ABAS = 20  # o openpyxl lê a folha de cada uma já ao abrir, e várias abas podem apontar para a mesma
MAIS_LEITURAS = 1_200_000  # as marcas da maior folha vezes as abas, que podem ser todas ela
ABA = re.compile(rb"<(?:[^\s<>/:]+:)?sheet[\s/>]")  # o prefixo aceita qualquer letra
FORMULA = re.compile(rb"<(?:[^\s<>/:]+:)?f[\s/>]")
CODIFICACAO = re.compile(rb"encoding\s*=\s*[\"']([^\"']*)")
# Nestas, os sinais do XML são os mesmos bytes que as contagens procuram.
CODIFICACOES = {b"utf-8", b"utf8", b"us-ascii", b"ascii", b"iso-8859-1", b"windows-1252"}
OUTROS_INICIOS = (b"\xff\xfe", b"\xfe\xff", b"<\0", b"\0<", b"\0\0\0<", b"\x4c\x6f\xa7\x94")  # UTF-16, UTF-32 e EBCDIC
GRANDE = "A planilha é grande demais por dentro. Copie só os dados para o modelo e envie de novo."
ULTIMA_LINHA = 1_048_576  # a última que o Excel tem
MAIOR_NOME = PerfilSolicitante._meta.get_field("nome_solicitante").max_length
MAIOR_DESCRICAO = 200
AJUDA = "Como preencher"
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
    ajuda.title = AJUDA
    for linha in (
        "Preencha as abas Pessoas, Programas e Códigos. A aba que você não usar pode ficar vazia.",
        "Não mude o nome das abas nem os títulos da primeira linha.",
        "",
        "Pessoas: nome, e-mail e, na coluna Gestor, sim para quem faz a primeira aprovação. Vazio é não.",
        "Programas: um nome por linha. É o centro de custo escolhido no pedido.",
        "Códigos: o programa, o código do orçamento e a descrição. O programa pode estar na aba Programas ou já existir.",
        "",
        "Cada pessoa completa os dados de pagamento no primeiro acesso. Não ponha CPF, PIX nem conta aqui.",
        f"Até {MAIS_LINHAS} linhas em cada aba e {MAIS_GESTORES} gestores novos por planilha. O que já existe não é mudado.",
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


def _chave(nome):
    """Para comparar nomes de programa: os gravados pela tela podem ter dois espaços ou o acento solto da letra."""
    return unicodedata.normalize("NFC", nome_visivel(nome) or nome).lower()


def _texto(celula):
    """O que a pessoa vê na célula. Levanta ValueError se o Excel trocou o que ela digitou."""
    valor = celula.value
    if celula.data_type == "e":
        raise ValueError("a fórmula desta célula deu erro. Corrija ou digite o valor.")
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "sim" if valor else "não"
    if isinstance(valor, (date, datetime, time, timedelta)):
        raise ValueError("o Excel transformou o texto em data. Formate a coluna como Texto e digite de novo.")
    if isinstance(valor, float) and not valor.is_integer():
        raise ValueError("o Excel guardou como número, e um zero no fim se perde. Formate a coluna como Texto e digite de novo.")
    if isinstance(valor, (int, float)):
        formato = celula.number_format or "General"
        if not re.fullmatch("General|@|0+", formato):  # aparece 1.100 e está guardado 1100
            raise ValueError("a célula mostra o número de um jeito e guarda de outro. Formate a coluna como Texto e digite de novo.")
        return str(int(valor)).zfill(len(formato) if formato[0] == "0" else 0)
    texto = unicodedata.normalize("NFC", nome_visivel(str(valor)))
    if not texto and (sobra := "".join(c for c in str(valor) if unicodedata.category(c)[0] not in "CZ")):
        raise ValueError(f'só tem "{sobra[:20]}". Escreva com letras ou números.')
    return texto


def ler(arquivo):
    """As linhas preenchidas de cada aba, com o número da linha, os erros da leitura e os avisos."""
    if arquivo.size > MAIOR_ARQUIVO_MB * 1024 * 1024:
        raise NaoDa(f"A planilha passa de {MAIOR_ARQUIVO_MB} MB. Use o modelo, só com os dados pedidos.")
    try:
        tem_formula = _conferir_por_dentro(arquivo)
        arquivo.seek(0)
        conteudo = arquivo.read()
        livro = load_workbook(BytesIO(conteudo), read_only=True, data_only=True)
        # Só com o resultado, a fórmula que ninguém calculou pareceria uma célula vazia.
        return _ler_abas(livro, load_workbook(BytesIO(conteudo), read_only=True) if tem_formula else None)
    except NaoDa:
        raise
    except Exception as erro:  # o openpyxl levanta de tudo com arquivo estragado
        raise NaoDa(NAO_ABRE) from erro


def _conferir_por_dentro(arquivo):
    """Antes do openpyxl, que monta tudo na memória: um arquivo de poucos KB pode virar centenas de MB.

    Devolve se há fórmula.
    """
    with ZipFile(arquivo) as pacote:
        partes = pacote.infolist()
        grande, marcas = sum(parte.file_size for parte in partes) > MAIOR_ABERTO, 0
        abas, maior, tem_formula = 0, 0, False
        for parte in [] if grande else partes:
            conteudo = pacote.read(parte)
            # O Excel grava em UTF-8 e sem entidades. Outra codificação as esconderia desta busca.
            comeco = conteudo[:500].removeprefix(b"\xef\xbb\xbf").lstrip()
            declaracao, fechada, _ = comeco.partition(b"?>")
            declarada = CODIFICACAO.search(declaracao) if comeco.startswith(b"<?xml") else None
            if (comeco.startswith(b"<?xml") and not fechada) or (b"<!DOCTYPE" in conteudo or b"<!ENTITY" in conteudo or conteudo.startswith(OUTROS_INICIOS)
                    or (declarada and declarada[1].lower() not in CODIFICACOES)):
                raise NaoDa(NAO_ABRE)
            marcas_daqui = conteudo.count(b"<")
            marcas, maior = marcas + marcas_daqui, max(maior, marcas_daqui)
            abas += len(ABA.findall(conteudo))
            tem_formula = tem_formula or bool(FORMULA.search(conteudo))
    if grande or marcas > MAIS_MARCAS or abas > MAIS_ABAS or maior * abas > MAIS_LEITURAS:
        raise NaoDa(GRANDE)
    return tem_formula


def _sem_resultado(celula, escrita):
    """A fórmula foi gravada sem o valor que ela dá. Com resultado vazio, o Excel grava o tipo do texto."""
    return escrita.data_type == "f" and celula.value is None and celula.data_type != "str"


def _ler_abas(livro, formulas=None):
    abas = {_igual(aba.title): aba for aba in livro.worksheets}
    for nome in ABAS:
        if sum(_igual(aba.title) == _igual(nome) for aba in livro.worksheets) > 1:
            raise NaoDa(f"A planilha tem mais de uma aba {nome}, contando sem acento. Deixe só uma e envie de novo.")
    dados, erros = {nome: [] for nome in ABAS}, []
    if not any(_igual(nome) in abas for nome in ABAS):
        raise NaoDa(f"A planilha não tem as abas {', '.join(ABAS)}. Baixe o modelo e preencha nele.")
    conhecidas = {_igual(nome) for nome in (*ABAS, AJUDA)}
    avisos = [
        f'A aba "{aba.title[:40]}" não foi lida. Só valem as abas {", ".join(ABAS)}, com esses nomes.'
        for chave, aba in abas.items() if chave not in conhecidas
    ][:10]
    for nome, colunas in ABAS.items():
        aba = abas.get(_igual(nome))
        if aba is None:
            continue
        aba.reset_dimensions()  # o tamanho escrito no arquivo pode estar errado, e as linhas sumiriam
        linhas = aba.iter_rows(max_col=len(colunas))
        escritas = repeat(None)
        if formulas:
            formulas[aba.title].reset_dimensions()
            escritas = formulas[aba.title].iter_rows(max_col=len(colunas))
        titulos = [_igual(celula.value) for celula in next(linhas, ())]
        next(escritas, None)
        if titulos != [_igual(coluna) for coluna in colunas]:
            raise NaoDa(f"Na aba {nome}, a primeira linha precisa ter: {', '.join(colunas)}. Baixe o modelo e preencha nele.")
        for numero, (celulas, escrita) in enumerate(zip(linhas, escritas), 2):
            if numero > ULTIMA_LINHA:  # o openpyxl devolve uma linha vazia para cada número que falta
                raise NaoDa(NAO_ABRE)
            faltam = [_sem_resultado(*par) for par in zip(celulas, escrita)] if escrita else [False] * len(celulas)
            if not any(faltam) and all(celula.value is None or not str(celula.value).strip() for celula in celulas):
                continue
            if len(dados[nome]) == MAIS_LINHAS:
                raise NaoDa(f"A aba {nome} tem mais de {MAIS_LINHAS} linhas. Divida em mais de uma planilha.")
            textos = []
            for coluna, celula, falta in zip(colunas, celulas, faltam):
                try:
                    if falta:
                        raise ValueError("a fórmula desta célula está sem resultado. Abra e salve no Excel, ou digite o valor.")
                    textos.append(_texto(celula))
                except ValueError as erro:
                    erros.append((nome, numero, f"{coluna}: {erro}"))
                    textos.append(None)
            textos += [""] * (len(colunas) - len(textos))
            dados[nome].append([numero, *textos])
    if not any(dados.values()):
        raise NaoDa("A planilha está vazia.")
    return dados, erros, avisos


# --- Conferir ---


def conferir(dados, erros=(), avisos=()):
    """O plano com o que é novo, o que já existe e os erros por linha. Não grava nada."""
    plano = Plano(erros=list(erros), avisos=list(avisos))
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
    if len(email) > 254:  # há letra que vira duas ao passar para minúscula
        return "", "o e-mail pode ter até 254 letras."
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
    situacoes = dict(GestorAutorizado.objects.values_list("email", "situacao"))
    vistos, curtos, gestores_novos = {}, {}, 0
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
        gestor = SIM_OU_NAO.get(_igual(marca) or marca)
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
        elif email[:150] in curtos:  # o nome de usuário, que não se repete, tem só estas letras
            erro(f"{email} começa igual ao e-mail da linha {curtos[email[:150]]}. Os dois não cabem no sistema: use outro e-mail para um deles.")
            continue
        else:
            curtos[email[:150]] = numero
            plano.pessoas.append((nome, email, gestor))
            if not gestor and situacoes.get(email) == GestorAutorizado.AUTORIZADO:
                plano.avisos.append(f"{email} já está autorizado em Gestores e entra como gestor. Para tirar, use a tela Gestores.")
        vira = gestor and (email not in contas or email in plano.viram_gestor[-1:])
        gestores_novos += bool(vira)
        if vira and gestores_novos == MAIS_GESTORES + 1:
            erro(f"daqui em diante passa de {MAIS_GESTORES} gestores novos. Divida em mais de uma planilha.")
        if vira and situacoes.get(email) == GestorAutorizado.RECUSADO:
            plano.avisos.append(f"{email} estava como não autorizado e passa a ser gestor.")


def _conferir_programas(linhas, plano):
    """Devolve {nome para comparar: nome como está ou vai ficar gravado}."""
    programas = {_chave(nome): nome for nome in reversed(_programas_centro_custo())}
    vistos = {}
    for numero, nome in linhas:
        if nome is None:
            continue
        if not nome or len(nome) > MAIOR_CENTRO_DE_CUSTO:
            plano.erros.append((PROGRAMAS, numero, f"o nome pode ter até {MAIOR_CENTRO_DE_CUSTO} letras." if nome else "falta o nome."))
        elif _chave(nome) in vistos:
            plano.erros.append((PROGRAMAS, numero, f"{nome} já está na linha {vistos[_chave(nome)]}."))
        else:
            vistos[_chave(nome)] = numero
            if _chave(nome) in programas:
                plano.ja_existem += 1
            else:
                programas[_chave(nome)] = nome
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
        oficial = programas.get(_chave(programa))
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


def selar(dados, plano, quem):
    """Os dados conferidos e quem a tela mostrou, para ela devolver ao gravar. Quem mexer no texto invalida o selo."""
    return signing.dumps([quem.pk, dados, [email for _, email, _ in plano.pessoas], plano.viram_gestor], salt=SELO, compress=True)


def abrir_selo(texto, quem):
    try:
        dono, dados, *mostrados = signing.loads(texto or "", salt=SELO, max_age=VALIDADE)
    except signing.BadSignature as erro:  # inclui o vencido
        raise NaoDa("A conferência venceu. Envie a planilha de novo.") from erro
    if dono != quem.pk:
        raise NaoDa("Esta planilha foi conferida por outra pessoa. Envie de novo.")
    return dados, mostrados


# --- Gravar ---


def gravar(dados, mostrados, quem):
    """Grava tudo ou nada. Devolve o plano feito e os pedidos que passaram a esperar por um gestor."""
    try:
        with transaction.atomic():
            return _gravar(dados, mostrados, quem)
    except IntegrityError as erro:  # alguém criou a mesma conta ou o mesmo programa neste instante
        raise NaoDa("Alguém mudou os cadastros agora, e nada foi gravado. Envie a planilha de novo.") from erro
    except gestores.NaoPodeAutorizar as erro:
        raise NaoDa(f"{erro} Nada foi gravado.") from erro


def _gravar(dados, mostrados, quem):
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
    if not {email for _, email, _ in plano.pessoas} <= set(mostrados[0]) or not set(plano.viram_gestor) <= set(mostrados[1]):
        raise NaoDa("Os cadastros mudaram depois da conferência, e nada foi gravado. Envie a planilha de novo e confira.")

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
