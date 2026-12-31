"""Nome, logo, cor e regras da empresa que usa a plataforma.

Só vale com PERSONALIZACAO_ATIVA ligada. Desligada, tudo segue o padrão, mesmo que
já exista uma configuração gravada, e a tela de configurações não existe.
"""
from io import BytesIO

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader

from . import comprovantes, documentos
from .models import Configuracao, MudancaRegra, PoliticaReembolso, SolicitacaoReembolso
from .pessoas import CONTA_PARADA, nome_de, segurar
from .textos import moeda, nome_visivel

LOGO_MAXIMO = 2 * 1024 * 1024
LOGO_PIXELS = 20_000_000
LOGO_GUARDADO = (480, 160)
POLITICA_MB = 10
CONTRASTE_MINIMO = 4.5


def atual():
    """Configuração em uso. O objeto padrão, sem gravar nada, quando não há outra."""
    gravada = Configuracao.objects.first() if settings.PERSONALIZACAO_ATIVA else None
    return gravada or Configuracao()


def nunca_enviado(sol):
    """Rascunho que não passou por ninguém. O devolvido e guardado como rascunho já passou."""
    return sol.status == SolicitacaoReembolso.STATUS_RASCUNHO and not (
        # O pedido antigo pode não ter a data, só o motivo.
        sol.aprovado_em_gestor or sol.motivo_rejeicao_gestor or sol.motivo_rejeicao_gestor_admin
    )


def valor_do_km(sol=None):
    """O km do pedido que já foi enviado uma vez não muda. Pedido novo e rascunho usam o valor de hoje."""
    if sol and sol.pk and not nunca_enviado(sol):
        return sol.valor_km
    return atual().valor_km


def _regras(config):
    """As regras que mexem em dinheiro ou em quem decide, como a pessoa lê."""
    def sim(valor):
        return "sim" if valor else "não"

    return {
        "Financeiro aprova o próprio pedido": sim(config.financeiro_aprova_proprio),
        "Duas pessoas diferentes nas aprovações": sim(config.pessoas_diferentes),
        "Código do celular obrigatório no financeiro": sim(config.exigir_segundo_fator),
        "Limite por pedido": "sem limite" if config.limite_por_pedido is None else moeda(config.limite_por_pedido),
        "Valor do km": moeda(config.valor_km),
        "Nota em nome de": config.get_nota_aceita_display(),
        "CNPJ da empresa": config.cnpj or "nenhum",
    }


def versao(config):
    """A tela devolve a versão que leu. Se outra pessoa salvou depois, ela não vale mais."""
    return config.atualizado_em.isoformat() if config.pk else ""


TELA_VELHA = (
    "As configurações mudaram enquanto esta tela estava aberta. "
    "Nada foi gravado: confira os valores de agora e faça a sua mudança de novo."
)


def salvar(form, quem, versao_da_tela):
    """Grava e deixa registrado quem trocou cada regra. Devolve por que não gravou, ou vazio."""
    with transaction.atomic():
        gravada = Configuracao.objects.select_for_update().first() or Configuracao()
        if versao(gravada) != versao_da_tela:
            return TELA_VELHA
        if not segurar(quem):
            return CONTA_PARADA
        antes = _regras(gravada)
        try:
            with transaction.atomic():
                depois = _regras(form.save())
        except IntegrityError:
            if gravada.pk:
                raise
            return TELA_VELHA  # outra pessoa gravou a primeira configuração neste instante
        for nome, valor in depois.items():
            if valor != antes[nome]:
                registrar(quem, f"{nome}: {antes[nome]} → {valor}")
    return ""


def registrar(quem, descricao):
    MudancaRegra.objects.create(
        quem=quem, quem_nome=(nome_de(quem) or quem.get_username())[:200], descricao=descricao,
    )


# --- Em nome de quem está a nota ---

NOTA_DA_EMPRESA, NOTA_DA_PESSOA, NOTA_DOS_DOIS, NOTA_DE_OUTRO, NOTA_SEM_NOME = "EMPRESA", "PESSOA", "AMBOS", "OUTRO", "SEM"


def pedir_nota_em():
    """O que a tela diz antes de a pessoa gastar, ou vazio se a empresa não confere."""
    config = atual()
    return {
        NOTA_DA_EMPRESA: f"Peça a nota no CNPJ da empresa: {config.cnpj}.",
        NOTA_DA_PESSOA: "Peça a nota no seu CPF.",
        NOTA_DOS_DOIS: f"Peça a nota no CNPJ da empresa ({config.cnpj}) ou no seu CPF.",
    }.get(config.nota_aceita, "")


def _raiz(cnpj):
    return documentos.comparavel(cnpj)[:8]


def regra_da_nota(config):
    """O que se guarda junto da conclusão. Ela só vale enquanto a regra for a mesma, e o CNPJ, da mesma empresa."""
    return f"{config.nota_aceita}:{_raiz(config.cnpj)}" if config.nota_aceita else ""


def depende_do_cpf(regra, nota_de):
    """`regra`: a que foi guardada com a conclusão. Onde os dois valem, a nota da empresa não olha o CPF."""
    aceita = regra.partition(":")[0]
    return aceita == NOTA_DA_PESSOA or aceita == NOTA_DOS_DOIS and nota_de != NOTA_DA_EMPRESA


def em_nome_de(lida, pessoais, config):
    """De quem é a nota, ou vazio quando não dá para saber. `pessoais`: os documentos de quem pediu.

    Filial também é a empresa: o CNPJ dela começa igual.
    """
    if not config.nota_aceita or lida.valor is None:  # sem valor, nada foi lido
        return ""
    destinatario, raiz = documentos.comparavel(lida.documento_do_destinatario), _raiz(config.cnpj)
    cpfs = {documentos.comparavel(doc) for doc in pessoais if documentos.cpf_valido(doc)}
    if raiz and documentos.cnpj_valido(destinatario) and destinatario.startswith(raiz):
        return NOTA_DA_EMPRESA
    if destinatario in cpfs:
        return NOTA_DA_PESSOA
    if not cpfs and len(destinatario) != 14 and config.nota_aceita != NOTA_DA_EMPRESA:
        return ""  # sem o CPF de quem pediu, não dá para dizer que a nota não é dele
    return NOTA_DE_OUTRO if destinatario else NOTA_SEM_NOME


def conclusao(nota_de, regra):
    """O que ficou guardado, em palavras. Só fala do que a regra conferiu: o resto pode ter mudado depois."""
    aceita = regra.partition(":")[0]
    if not nota_de or not aceita:
        return ""
    if nota_de == NOTA_SEM_NOME:
        return "Não achado na nota"
    if nota_de == NOTA_DA_EMPRESA and aceita != NOTA_DA_PESSOA:
        return "CNPJ da empresa"
    if nota_de == NOTA_DA_PESSOA and aceita != NOTA_DA_EMPRESA:
        return "CPF do pedido ou do cadastro"
    return {
        NOTA_DA_EMPRESA: "Não está no CNPJ da empresa", NOTA_DA_PESSOA: "Não está no CPF do pedido ou do cadastro",
    }.get(aceita, "Não está no CNPJ da empresa nem no CPF do pedido ou do cadastro")


def aviso_da_nota(nota_de, regra, config):
    """Por que a nota não segue a regra de agora, ou vazio. Não diz de quem ela é: o sistema só conhece o CPF informado."""
    if not nota_de or regra != regra_da_nota(config):
        return ""
    if config.nota_aceita in ("", nota_de):
        return ""
    if config.nota_aceita == NOTA_DOS_DOIS and nota_de in (NOTA_DA_EMPRESA, NOTA_DA_PESSOA):
        return ""
    achou, esta = {
        NOTA_DA_EMPRESA: ("o CNPJ da empresa", "no CNPJ da empresa"),
        NOTA_DA_PESSOA: ("o CPF informado por quem pede", "no CPF informado por quem pede"),
        NOTA_DOS_DOIS: (
            "o CNPJ da empresa nem o CPF informado por quem pede", "no CNPJ da empresa nem no CPF informado por quem pede",
        ),
    }[config.nota_aceita]
    return f"O sistema não achou na nota {achou}." if nota_de == NOTA_SEM_NOME else f"A nota não está {esta}."


# --- Política de reembolso ---


def endereco_da_politica():
    """O que a tela inicial abre. A de exemplo nunca aparece como se fosse a da empresa."""
    if not settings.PERSONALIZACAO_ATIVA:
        return static("pdfs/politica-de-reembolso.pdf")
    return reverse("intra:politica") if PoliticaReembolso.objects.exists() else ""


POLITICA_MUDOU = "A política mudou enquanto esta tela estava aberta. Nada foi gravado: confira qual é a de agora."


def _paginas_da_politica(conteudo):
    """Só abre e conta: o arquivo é guardado como veio. Levanta `Recusado` se ele não abre."""
    try:
        leitor = PdfReader(BytesIO(conteudo))
        if leitor.is_encrypted and not leitor.decrypt(""):
            raise comprovantes.Recusado(comprovantes.PDF_COM_SENHA)
        paginas = len(leitor.pages)
    except comprovantes.Recusado:
        raise
    except Exception as erro:
        raise comprovantes.Recusado(comprovantes.PDF_COM_DEFEITO) from erro
    if not paginas:
        raise comprovantes.Recusado(comprovantes.PDF_SEM_PAGINA)
    return paginas


def trocar_politica(arquivo, versao_da_tela, quem):
    """Passa a valer para todos na hora. Devolve por que não trocou, ou vazio."""
    if not arquivo:
        return "Escolha o PDF da política."
    if arquivo.size > POLITICA_MB * 1024 * 1024:
        return f"A política pode ter até {POLITICA_MB} MB."
    conteudo = arquivo.read()
    if not comprovantes.eh_pdf(conteudo):
        return "Envie a política em PDF."
    try:
        paginas = _paginas_da_politica(conteudo)
    except comprovantes.Recusado as erro:
        return f"A política não foi gravada: {erro}"
    nome = nome_visivel(arquivo.name)[:200] or "politica.pdf"
    with transaction.atomic():
        if not segurar(quem):
            return CONTA_PARADA
        atual = PoliticaReembolso.objects.select_for_update().defer("arquivo").first()
        if (atual.versao if atual else "") != versao_da_tela:
            return POLITICA_MUDOU
        nova = PoliticaReembolso(pk=1, arquivo=conteudo, nome_arquivo=nome, paginas=paginas, enviado_em=timezone.now())
        try:
            with transaction.atomic():
                nova.save(force_insert=not atual, force_update=bool(atual))
        except IntegrityError:
            return POLITICA_MUDOU  # outra pessoa enviou a primeira neste instante
        registrar(quem, f"Política de reembolso: enviado o arquivo {nome}")
    return ""


def tirar_politica(versao_da_tela, quem):
    """Para o arquivo enviado por engano. Devolve por que não tirou, ou vazio."""
    with transaction.atomic():
        if not segurar(quem):
            return CONTA_PARADA
        atual = PoliticaReembolso.objects.select_for_update().defer("arquivo").first()
        if not atual or atual.versao != versao_da_tela:
            return POLITICA_MUDOU
        atual.delete()
        registrar(quem, f"Política de reembolso: tirado o arquivo {atual.nome_arquivo}")
    return ""


def sem_marca_propria():
    """Sem a personalização ligada, ou antes de a empresa gravar a sua, aparece a marca da Reeflua."""
    return atual().pk is None


def _contraste_com_branco(rgb):
    def linear(canal):
        canal /= 255
        return canal / 12.92 if canal <= 0.04045 else ((canal + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(canal) for canal in rgb)
    return 1.05 / (0.2126 * r + 0.7152 * g + 0.0722 * b + 0.05)


def cor_legivel(cor):
    """Escurece a cor até o texto branco ficar legível em cima dela."""
    rgb = [int(cor[i : i + 2], 16) for i in (1, 3, 5)]
    while _contraste_com_branco(rgb) < CONTRASTE_MINIMO:
        rgb = [int(canal * 0.93) for canal in rgb]
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def preparar_logo(arquivo):
    """Refaz a imagem em PNG pequeno. Assim nada do arquivo enviado é guardado como veio."""
    if arquivo.size > LOGO_MAXIMO:
        raise ValidationError("O logo pode ter até 2 MB.")
    try:
        imagem = Image.open(arquivo, formats=("PNG", "JPEG", "WEBP"))
        if imagem.width * imagem.height > LOGO_PIXELS:
            raise ValueError("imagem grande demais")
        imagem = imagem.convert("RGBA")
        imagem.thumbnail(LOGO_GUARDADO)
        saida = BytesIO()
        imagem.save(saida, "PNG", optimize=True)
    except Exception as erro:
        raise ValidationError("Envie o logo em PNG, JPG ou WebP.") from erro
    return saida.getvalue()


def bloqueia_proprio_pedido(user, sol):
    """O financeiro não dá a segunda aprovação no próprio pedido, se a empresa quiser assim."""
    return sol.user_id == user.pk and not atual().financeiro_aprova_proprio


def bloqueia_segunda_aprovacao(user, sol):
    """Quem deu a primeira aprovação não dá a segunda, se a empresa exigir duas pessoas."""
    return sol.aprovado_por_gestor_id == user.pk and atual().pessoas_diferentes
