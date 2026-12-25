"""Limite de tentativas de senha e de pedidos de link, por conta, e da mesma senha em muitas contas.

O que foi digitado leva à conta, e o contador é dela: e-mail e nome de usuário somam juntos.
Sem conta, conta o texto. A resposta é a mesma nos dois casos, para não revelar quem existe.

Fica no banco para valer em todos os processos e depois de reiniciar. O limite não
considera o endereço IP, porque atrás de um proxy ele pode ser forjado.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db.models import Q
from django.dispatch import receiver
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import TentativaAcesso

SENHA = "senha"
LINK = "link"
REPETIDA = "repetida"  # a mesma senha errada em contas diferentes
JANELAS = {
    SENHA: timedelta(minutes=15),
    LINK: timedelta(minutes=15),
    REPETIDA: timedelta(hours=24),
}
LIMITES = {SENHA: 10, LINK: 5, REPETIDA: 10}
AVISO = "Muitas tentativas. Espere 15 minutos e tente de novo."
# Igual para todos: citar o financeiro só na conta dele revelaria quem é.
AVISO_REPETIDA = (
    "Por segurança, esta senha foi bloqueada. Crie outra em "
    "“Primeiro acesso ou esqueceu a senha?”. Se você é do financeiro, fale com o administrador."
)
TAMANHO_MARCA = 32


def _igualar(texto):
    # Passa por maiúsculas como a busca por e-mail no banco: "ı" vira "i" e "ſ" vira "s".
    return (texto or "").strip().upper().lower()


def _chave(texto):
    return _igualar(texto)[:254]


def chaves_da_conta(user):
    """A chave da conta e os textos que já contavam antes de ela existir."""
    # Em maiúsculas, para nenhum texto digitado virar a chave de uma conta.
    textos = {_chave(user.email), _chave(user.get_username())} - {""}
    return [f"CONTA:{user.pk}", *sorted(textos)]


def _alvos(quem):
    """As chaves de cada conta que este texto alcança no login, ou só a do texto."""
    if not isinstance(quem, str):
        return [chaves_da_conta(quem)] if quem else []
    texto = quem.strip()
    if not texto:
        return []
    contas = get_user_model().objects.filter(
        Q(email__iexact=texto) | Q(email__iexact=_igualar(texto)) | Q(username=texto)
    ).only("pk", "email", "username")
    return [chaves_da_conta(conta) for conta in contas] or [[_chave(texto)]]


def _recentes(tipo):
    return TentativaAcesso.objects.filter(
        tipo=tipo, criada_em__gt=timezone.now() - JANELAS[tipo]
    )


def _cheio(tipo, chaves):
    return _recentes(tipo).filter(chave__in=chaves).count() >= LIMITES[tipo]


def bloqueado(tipo, quem):
    """`quem` é a conta ou o que foi digitado para entrar."""
    return any(_cheio(tipo, chaves) for chaves in _alvos(quem))


def _apagar_velhas():
    agora, velhas = timezone.now(), Q()
    for tipo, janela in JANELAS.items():
        velhas |= Q(tipo=tipo, criada_em__lte=agora - janela)
    TentativaAcesso.objects.filter(velhas).delete()


def registrar(tipo, quem):
    # Quem já está bloqueado não soma, para o bloqueio terminar mesmo sob ataque.
    alvos = _alvos(quem)
    if any(_cheio(tipo, chaves) for chaves in alvos):
        return
    _apagar_velhas()
    TentativaAcesso.objects.bulk_create(TentativaAcesso(tipo=tipo, chave=chaves[0]) for chaves in alvos)


def _marca(sal, texto):
    """Só reconhece um texto repetido. Não dá para voltar ao texto."""
    return salted_hmac(f"intra.tentativas.{sal}", texto, algorithm="sha256").hexdigest()[
        :TAMANHO_MARCA
    ]


def marca_do_par(senha, email):
    return _marca("senha", senha) + _marca("email", _chave(email))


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
    return len(_contas_com_a_senha(_marca("senha", senha))) >= LIMITES[REPETIDA]


def _registrar_repetida(par):
    # Bloqueada não soma, para o bloqueio terminar mesmo sob ataque.
    contas = _contas_com_a_senha(par[:TAMANHO_MARCA])
    if par not in contas and len(contas) < LIMITES[REPETIDA]:
        TentativaAcesso.objects.create(tipo=REPETIDA, chave=par)


def limpar(user):
    TentativaAcesso.objects.filter(tipo=SENHA, chave__in=chaves_da_conta(user)).delete()


def erro_na_senha(user, senha):
    """Confere a senha de quem já entrou. Devolve a mensagem de erro, ou vazio.

    A senha bloqueada por repetição vale aqui, para a pessoa conseguir trocá-la.
    """
    if bloqueado(SENHA, user):
        return AVISO
    if not user.check_password(senha or ""):
        registrar(SENHA, user)
        return "Senha incorreta."
    limpar(user)
    return ""


@receiver(user_login_failed)
def _login_errado(sender, credentials, request=None, **kwargs):
    registrar(SENHA, credentials.get("email") or credentials.get("username"))
    # O Django esconde a senha neste aviso; a marca vem de `auth_backend.py`.
    par = getattr(request, "marca_do_par", None)
    if par:
        _registrar_repetida(par)


@receiver(user_logged_in)
def _login_certo(sender, user, **kwargs):
    limpar(user)
