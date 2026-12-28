"""Limite de tentativas de senha e de pedidos de link, por conta, e da mesma senha em muitas contas.

São dois contadores: o do texto digitado e o da conta que ele alcança. O da conta soma o e-mail
e, no painel, o nome de usuário. O do texto faz a resposta ser a mesma com e sem conta. Quem já
conhece o e-mail e o nome de usuário de alguém ainda pode descobrir que são da mesma conta.

Fica no banco para valer em todos os processos e depois de reiniciar. O limite não
considera o endereço IP, porque atrás de um proxy ele pode ser forjado.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db import connection, transaction
from django.db.models import Count, Q
from django.dispatch import receiver
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import TentativaAcesso

SENHA = "senha"
LINK = "link"
CODIGO = "codigo"  # código do celular errado, com a senha certa
REPETIDA = "repetida"  # a mesma senha errada em contas diferentes
SITE = "site"  # pedidos de assinatura e de demonstração feitos no site
TETO = "teto"  # a última vez que o primeiro acesso parou no limite de contas novas
JANELAS = {
    SENHA: timedelta(minutes=15),
    LINK: timedelta(minutes=15),
    # Longa: quem chega aqui já sabe a senha, e em 15 minutos poderia recomeçar a adivinhar.
    CODIGO: timedelta(hours=24),
    REPETIDA: timedelta(hours=24),
    TETO: timedelta(hours=24),
    SITE: timedelta(hours=1),
}
SITE_POR_EMAIL, SITE_TOTAL = 5, 60
SITE_SAIU, SITE_SAINDO, SITE_CHEIO = "saiu", "saindo", "cheio"
SITE_ESPERA = timedelta(minutes=1)  # depois disso, um envio interrompido no meio não segura o próximo
LIMITES = {SENHA: 10, LINK: 5, CODIGO: 15, REPETIDA: 10}
AVISO = "Muitas tentativas. Espere 15 minutos e tente de novo."
# Igual para todos: citar o financeiro só na conta dele revelaria quem é.
AVISO_REPETIDA = (
    "Por segurança, esta senha foi bloqueada. Crie outra em "
    "“Primeiro acesso ou esqueceu a senha?”. Se você é do financeiro, fale com o administrador."
)
TAMANHO_MARCA = 32


def _igualar(texto):
    # Passa por maiúsculas como a busca por e-mail no banco: "ı" vira "i" e "ſ" vira "s".
    return (texto or "").strip().lower().upper().lower()


def _chave(texto):
    return _igualar(texto)[:254]


def _chave_da_conta(user):
    # Em maiúsculas, para nenhum texto digitado virar a chave de uma conta.
    return f"CONTA:{user.pk}"


def chaves_da_conta(user):
    """Tudo o que fica guardado sobre as tentativas desta pessoa."""
    return [c for c in (_chave_da_conta(user), _chave(user.email), _chave(user.get_username())) if c]


def _alvos(quem, por_nome):
    """A chave do texto e a de cada conta que ele alcança. `por_nome`: o painel aceita o nome de usuário."""
    if not isinstance(quem, str):
        return [_chave_da_conta(quem)] if quem else []
    if not _chave(quem):
        return []
    busca = Q(email__iexact=quem)  # a mesma busca da entrada
    if por_nome:
        busca |= Q(username=quem)
    contas = get_user_model().objects.filter(busca).only("pk")
    return [_chave(quem), *map(_chave_da_conta, contas)]


def _recentes(tipo):
    return TentativaAcesso.objects.filter(
        tipo=tipo, criada_em__gt=timezone.now() - JANELAS[tipo]
    )


def _algum_cheio(tipo, chaves, sobra=0):
    contagem = _recentes(tipo).filter(chave__in=chaves).order_by().values("chave").annotate(vezes=Count("pk"))
    return contagem.filter(vezes__gte=LIMITES[tipo] + sobra).exists()


def bloqueado(tipo, quem, por_nome=False):
    """`quem` é a conta ou o que foi digitado para entrar."""
    return _algum_cheio(tipo, _alvos(quem, por_nome))


def _apagar_velhas():
    agora, velhas = timezone.now(), Q()
    for tipo, janela in JANELAS.items():
        velhas |= Q(tipo=tipo, criada_em__lte=agora - janela)
    TentativaAcesso.objects.filter(velhas).delete()


def registrar(tipo, quem, por_nome=False):
    """Conta a tentativa antes de ela acontecer. Devolve o que gravou, para poder desfazer, ou nada, se passou do limite."""
    # Quem já está bloqueado não soma, para o bloqueio terminar mesmo sob ataque.
    chaves = _alvos(quem, por_nome)
    if not chaves or _algum_cheio(tipo, chaves):
        return []
    _apagar_velhas()
    gravadas = TentativaAcesso.objects.bulk_create(TentativaAcesso(tipo=tipo, chave=chave) for chave in chaves)
    # Conta de novo com a própria já gravada: de várias que chegaram juntas, só passam as que cabem no limite.
    if _algum_cheio(tipo, chaves, sobra=1):
        desfazer(gravadas)
        return []
    return gravadas


def _marca(sal, texto):
    """Só reconhece um texto repetido. Não dá para voltar ao texto."""
    return salted_hmac(f"intra.tentativas.{sal}", texto, algorithm="sha256").hexdigest()[
        :TAMANHO_MARCA
    ]


def anotar_teto():
    agora = timezone.now()
    if not TentativaAcesso.objects.filter(tipo=TETO).update(criada_em=agora):
        TentativaAcesso.objects.create(tipo=TETO, chave=TETO, criada_em=agora)


def teto_cheio_em():
    """Quando o primeiro acesso parou no limite pela última vez, ou None se faz mais de um dia."""
    ultima = _recentes(TETO).order_by("-criada_em").first()
    return ultima and ultima.criada_em


def _um_por_vez():
    """Até o fim da transação, o próximo pedido do site espera. No SQLite, a própria gravação já faz isso."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ["intra.tentativas.site"])


@transaction.atomic
def anotar_pedido_do_site(email, conteudo):
    """Devolve o que anotou e o motivo da recusa: um dos dois vem vazio.

    Guarda só marcas, sem o e-mail nem o texto. O "?" no fim é de quem ainda não saiu: veja `confirmar_pedido_do_site`.
    """
    _um_por_vez()
    _apagar_velhas()
    da_pessoa = _marca("site", _chave(email))
    chave = da_pessoa + _marca("site", conteudo)
    recentes = _recentes(SITE)
    anotado = TentativaAcesso.objects.create(tipo=SITE, chave=chave + "?")
    if recentes.filter(chave=chave).exists():
        desfazer([anotado])
        return None, SITE_SAIU
    # Confere já com a própria gravada, e um pedido por vez: dos iguais que chegam juntos, só o primeiro sai.
    iguais = recentes.filter(chave=chave + "?", pk__lt=anotado.pk, criada_em__gt=timezone.now() - SITE_ESPERA)
    if iguais.exists():
        desfazer([anotado])
        return None, SITE_SAINDO
    if recentes.count() > SITE_TOTAL or recentes.filter(chave__startswith=da_pessoa).count() > SITE_POR_EMAIL:
        desfazer([anotado])
        return None, SITE_CHEIO
    return anotado, ""


def confirmar_pedido_do_site(anotado):
    TentativaAcesso.objects.filter(pk=anotado.pk).update(chave=anotado.chave.removesuffix("?"))


def pedido_do_site_falhou(anotado):
    """A pessoa pode tentar de novo, mas a falha conta no total: com o correio parado, cada envio ocupa o servidor."""
    TentativaAcesso.objects.filter(pk=anotado.pk).update(chave="falhou")


def desfazer(gravadas):
    TentativaAcesso.objects.filter(pk__in=[t.pk for t in gravadas]).delete()


def _marca_da_senha(senha):
    # Com ou sem espaço nas pontas é a mesma senha: veja `senha_confere`.
    return _marca("senha", senha.strip())


def marca_do_par(senha, email):
    return _marca_da_senha(senha) + _marca("email", _chave(email))


def _contas_com_a_senha(marca_senha):
    # Faixa em vez de "começa com", para o PostgreSQL usar o índice.
    faixa = (marca_senha + "0" * TAMANHO_MARCA, marca_senha + "f" * TAMANHO_MARCA)
    return set(_recentes(REPETIDA).filter(chave__range=faixa).values_list("chave", flat=True))


def senha_bloqueada(senha):
    """A mesma senha errada já foi tentada em muitas contas, existentes ou não.

    Na demonstração não vale: todas as contas usam a mesma senha, que os visitantes
    conhecem, e dez e-mails errados trancariam todo mundo.
    """
    if settings.DEMO:
        return False
    return len(_contas_com_a_senha(_marca_da_senha(senha))) >= LIMITES[REPETIDA]


def _registrar_repetida(par):
    # Bloqueada não soma, para o bloqueio terminar mesmo sob ataque.
    contas = _contas_com_a_senha(par[:TAMANHO_MARCA])
    if par not in contas and len(contas) < LIMITES[REPETIDA]:
        TentativaAcesso.objects.create(tipo=REPETIDA, chave=par)


def limpar(user):
    TentativaAcesso.objects.filter(tipo=SENHA, chave__in=chaves_da_conta(user)).delete()


def limpar_codigos(user):
    """Só depois de um código certo: a senha certa ou trocada não abre novas tentativas."""
    TentativaAcesso.objects.filter(tipo=CODIGO, chave=_chave_da_conta(user)).delete()


def formas_da_senha(senha):
    """A senha nova é guardada sem espaço nas pontas; a criada no painel, ou antiga, pode ter."""
    senha = senha or ""
    return [senha] if senha == senha.strip() else [senha, senha.strip()]


def senha_confere(user, senha):
    # Confere todas as formas, mesmo depois de acertar: o tempo de resposta não pode variar.
    return any([user.check_password(forma) for forma in formas_da_senha(senha)])


def erro_na_senha(user, senha):
    """Confere a senha de quem já entrou. Devolve a mensagem de erro, ou vazio.

    A senha bloqueada por repetição vale aqui, para a pessoa conseguir trocá-la.
    """
    if bloqueado(SENHA, user):
        return AVISO
    if not registrar(SENHA, user):
        return AVISO
    if not senha_confere(user, senha):
        return "Senha incorreta."
    limpar(user)
    return ""


@receiver(user_login_failed)
def _login_errado(sender, credentials, request=None, **kwargs):
    email = credentials.get("email")
    if not getattr(request, "tentativa_contada", False):  # veja `auth_backend.py`
        registrar(SENHA, email or credentials.get("username"), por_nome=not email)
    # O Django esconde a senha neste aviso; a marca vem de `auth_backend.py`.
    par = getattr(request, "marca_do_par", None)
    if par:
        _registrar_repetida(par)


@receiver(user_logged_in)
def _login_certo(sender, user, **kwargs):
    limpar(user)
