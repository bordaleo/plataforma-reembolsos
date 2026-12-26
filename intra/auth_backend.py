from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.db.models.functions import Upper

from . import tentativas

User = get_user_model()


def _contas_por_email():
    """Quantas contas tem o e-mail mais repetido da plataforma. Quase sempre uma."""
    repetidos = User.objects.exclude(email="").order_by().values(igual=Upper("email")).annotate(contas=Count("pk"))
    return repetidos.filter(contas__gt=1).order_by("-contas").values_list("contas", flat=True).first() or 1


class EmailAuthBackend(ModelBackend):
    """Permite login com e-mail em vez de username."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        email = kwargs.get("email") or username
        if not email or not password:
            return None
        if tentativas.bloqueado(tentativas.SENHA, email, por_nome=not kwargs.get("email")):
            raise PermissionDenied  # interrompe também os outros backends
        # Antes de conferir a senha, para a resposta não dizer se ela está certa.
        if tentativas.senha_bloqueada(password):
            raise PermissionDenied
        contada = []
        if request is not None:
            # Antes de conferir: muitas ao mesmo tempo não passam do limite.
            request.tentativa_contada = True
            contada = tentativas.registrar(tentativas.SENHA, email, por_nome=not kwargs.get("email"))
            if not contada:
                raise PermissionDenied
            request.tentativas_a_desfazer = contada  # o painel desfaz se a senha está certa e a conta não é de lá
            # Só conta se nenhum backend aceitar: veja `_login_errado`.
            request.marca_do_par = tentativas.marca_do_par(password, email)
        # O painel já deixou duas contas com o mesmo e-mail: entra a que tiver esta senha.
        contas = list(User.objects.filter(email__iexact=email).order_by("-is_active", "pk"))
        for user in contas:
            if tentativas.senha_confere(user, password) and self.user_can_authenticate(user):
                tentativas.desfazer(contada)
                return user
        # As senhas conferidas são sempre as mesmas em número: com conta, sem conta e com o e-mail repetido.
        # Senão, a demora diria quem tem conta.
        for _ in range(_contas_por_email() - len(contas)):
            tentativas.senha_confere(User(), password)
        return None
