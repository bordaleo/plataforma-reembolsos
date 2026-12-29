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
    """Grava o pedido e manda a fila em segundo plano. Devolve o que dizer a quem pediu."""
    convites.pedir(contas)
    esperam, cabem = convites.na_fila().count(), convites.cabem_hoje()
    agora = min(esperam, cabem)
    if agora:
        transaction.on_commit(partial(segundo_plano.depois, convites.enviar, request))
    texto = f"{agora} convite{'s' if agora != 1 else ''} por e-mail saindo agora."
    if esperam > agora:
        texto += f" Para não passar do limite do serviço de e-mail, saem {convites.POR_DIA} por dia: {esperam - agora} ficam para os próximos dias."
    return texto


def _so_uma(request, pessoa):
    if not convites.pode_convidar().filter(pk=pessoa).exists():
        messages.info(request, "Esta pessoa não precisa de convite.")
        return redirect("intra:gestao_cadastros")
    convites.pedir(convites.pode_convidar().filter(pk=pessoa))
    transaction.on_commit(partial(segundo_plano.depois, convites.enviar_a, request, pessoa))
    messages.success(request, "Convite por e-mail saindo agora.")
    return redirect("intra:gestao_cadastro_editar", user_id=pessoa)


@login_required
@require_POST
def convidar(request):
    """Uma pessoa, ou todas as que faltam: as cadastradas pelo financeiro sem convite e as que estão na fila."""
    if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
        raise PermissionDenied("Acesso restrito ao financeiro.")
    if settings.DEMO:
        messages.info(request, "Na demonstração, nenhum e-mail é enviado.")
    elif "pessoa" in request.POST:
        return _so_uma(request, numero(request.POST["pessoa"]))
    elif not convites.faltam().exists() and not convites.na_fila().exists():
        messages.info(request, "Não há ninguém para convidar: quem falta já foi convidado ou já criou a senha.")
    else:
        messages.success(request, pedir_e_enviar(request, convites.faltam()))
    return redirect("intra:gestao_cadastros")


class ConviteView(RedefinirSenhaConfirmView):
    token_generator = convites.token
    extra_context = {"convite": True}
    pronto = "Senha criada. Agora entre com o seu e-mail."

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        # Quem virou financeiro ou administrador depois do convite só recebe senha no painel.
        return user if user and convites.pode_convidar().filter(pk=user.pk).exists() else None
