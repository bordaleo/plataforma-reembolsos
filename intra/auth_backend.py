from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied

from . import tentativas

User = get_user_model()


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
        if request is not None:
            # Só conta se nenhum backend aceitar: veja `_login_errado`.
            request.marca_do_par = tentativas.marca_do_par(password, email)
        # O painel já deixou duas contas com o mesmo e-mail: entra a que tiver esta senha.
        contas = list(User.objects.filter(email__iexact=email).order_by("-is_active", "pk"))
        for user in contas:
            if tentativas.senha_confere(user, password) and self.user_can_authenticate(user):
                return user
        if not contas:
            User().set_password(password)  # mesmo tempo de resposta de uma conta real
        return None
