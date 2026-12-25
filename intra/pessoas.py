"""Nome de cada pessoa, igual em telas, e-mails e PDF."""
from django.contrib.auth import get_user_model


SEM_CONTA = "excluido-"


def foi_excluida(user):
    return not user.is_active and user.username.startswith(SEM_CONTA)


def nome_de(user):
    perfil = getattr(user, "perfil_solicitante", None)
    nome = (getattr(perfil, "nome_solicitante", "") or "").strip()
    return nome or user.get_full_name().strip() or user.email


def conta_do_email(email):
    """Conta ativa com este e-mail, ou nada."""
    email = (email or "").strip()
    if not email:
        return None
    return get_user_model().objects.filter(email__iexact=email, is_active=True).order_by("pk").first()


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
