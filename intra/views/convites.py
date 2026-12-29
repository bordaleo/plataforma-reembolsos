"""Convite: mandar, para o financeiro, e criar a senha pelo link, para quem recebeu."""
from functools import partial

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect
from django.views.decorators.http import require_POST

from .. import convites, segundo_plano
from ..models import RegraUsuario
from ..permissao import tem_papel
from ..textos import numero
from .acesso import RedefinirSenhaConfirmView


def pedir_e_enviar(request, contas):
    """Grava o pedido e manda em segundo plano. Devolve o que dizer a quem pediu."""
    quantos = convites.pedir(contas)
    if quantos:
        transaction.on_commit(partial(segundo_plano.depois, convites.enviar, request))
    return f"{quantos} convite{'s' if quantos != 1 else ''} por e-mail saindo agora."


@login_required
@require_POST
def convidar(request):
    """Uma pessoa, ou todas as cadastradas pelo financeiro que ainda não foram convidadas."""
    if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
        raise PermissionDenied("Acesso restrito ao financeiro.")
    pessoa = numero(request.POST.get("pessoa"))
    contas = convites.pode_convidar().filter(pk=pessoa) if "pessoa" in request.POST else convites.faltam()
    if settings.DEMO:
        messages.info(request, "Na demonstração, nenhum e-mail é enviado.")
    elif not contas.exists():
        messages.info(request, "Não há ninguém para convidar: quem falta já foi convidado ou já criou a senha.")
    else:
        messages.success(request, pedir_e_enviar(request, contas))
    if pessoa and contas.exists():
        return redirect("intra:gestao_cadastro_editar", user_id=pessoa)
    return redirect("intra:gestao_cadastros")


class ConviteView(RedefinirSenhaConfirmView):
    token_generator = convites.token

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        # Quem virou financeiro ou administrador depois do convite só recebe senha no painel.
        return user if user and convites.pode_convidar().filter(pk=user.pk).exists() else None
