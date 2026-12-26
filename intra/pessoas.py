"""Nome de cada pessoa, igual em telas, e-mails e PDF."""
from django.contrib.auth import get_user_model
from django.db.models import CharField, Q, Value
from django.db.models.functions import Cast, Concat

from .textos import nome_visivel


SEM_CONTA = "excluido-"
CONTA_PARADA = "A sua conta não está mais ativa."
# O nome de usuário inteiro, com o número da conta: um e-mail também pode começar com "excluido-".
EXCLUIDA = Q(is_active=False, username=Concat(Value(SEM_CONTA), Cast("pk", CharField())))


def contas_excluidas():
    return get_user_model().objects.filter(EXCLUIDA)


def foi_excluida(user):
    return not user.is_active and user.username == f"{SEM_CONTA}{user.pk}"


def nome_de(user):
    perfil = getattr(user, "perfil_solicitante", None)
    return nome_visivel(getattr(perfil, "nome_solicitante", "")) or nome_visivel(user.get_full_name()) or user.email


def conta_do_email(email):
    """Conta ativa com este e-mail, ou nada. Com o e-mail repetido, vale a de quem é gestor."""
    email = (email or "").strip()
    if not email:
        return None
    contas = get_user_model().objects.filter(email__iexact=email, is_active=True).order_by("pk")
    return contas.filter(regras_usuario__role="gestor").first() or contas.first()


def travar_contas(*pks, no_key=True):
    """As contas, por número, seguras até o fim da transação e sempre na mesma ordem.

    Quem muda ou apaga a conta de outro segura também a própria, porque o registro do que fez aponta para ela.
    """
    contas = get_user_model().objects.select_for_update(no_key=no_key).filter(pk__in=pks).order_by("pk")
    return {conta.pk: conta for conta in contas}


def segurar(user, email=""):
    """Segura até o fim da transação a conta de quem age e a do e-mail indicado. Devolve se quem age segue ativo.

    Vem sempre depois do pedido: a exclusão de conta trava na mesma ordem. `no_key` porque outros registros
    só apontam para a conta, e isso não precisa esperar.
    """
    quais = Q(pk=user.pk) | Q(email__iexact=email.strip()) if email and email.strip() else Q(pk=user.pk)
    contas = get_user_model().objects.select_for_update(no_key=True).filter(quais).order_by("pk")
    return any(conta.pk == user.pk and conta.is_active for conta in contas)


def conta_que_assina_como_gestor(sol):
    """Quem aprovou; na falta, o indicado. Nunca quem fez o pedido."""
    for conta in (sol.aprovado_por_gestor, sol.gestor):
        if conta and conta.pk != sol.user_id:
            return conta
    return None


def gestor_que_assina(sol):
    """E-mail e nome no documento e na assinatura, que precisam ser da mesma pessoa."""
    conta = conta_que_assina_como_gestor(sol)
    return (conta.email, nome_de(conta)) if conta else gestor_indicado(sol)


def gestor_indicado(sol):
    """E-mail e nome do gestor do pedido, mesmo que ele ainda não tenha conta."""
    conta = sol.gestor or conta_do_email(sol.nome_gestor)
    if conta:
        return conta.email, nome_de(conta)
    texto = (sol.nome_gestor or "").strip()
    if not texto:
        return None, None
    # Sem conta: "ana.lima@empresa.com" vira "Ana Lima".
    nome = texto.split("@")[0].replace(".", " ").replace("_", " ").strip().title() if "@" in texto else texto
    return texto, nome or texto
