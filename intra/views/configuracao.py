"""Marca e regras da empresa. Responde 404 enquanto PERSONALIZACAO_ATIVA estiver desligada."""
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render

from .. import empresa
from ..forms import ConfiguracaoForm
from ..models import MudancaRegra, RegraUsuario
from ..permissao import tem_papel


def _so_com_personalizacao(view):
    @wraps(view)
    def protegida(request):
        if not settings.PERSONALIZACAO_ATIVA:
            raise Http404
        return view(request)

    return protegida


@_so_com_personalizacao
@login_required
def configuracao(request):
    if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
        raise PermissionDenied("Acesso restrito ao financeiro.")
    form = ConfiguracaoForm(request.POST or None, request.FILES or None, instance=empresa.atual())
    if request.method == "POST" and form.is_valid():
        empresa.salvar(form, request.user)
        escurecida = " A cor foi escurecida para o texto branco ficar legível." if form.cor_mudou else ""
        messages.success(request, f"Configurações salvas.{escurecida}")
        return redirect("intra:configuracao")
    return render(request, "intra/configuracao.html", {
        "form": form, "trocas": MudancaRegra.objects.select_related("quem__perfil_solicitante")[:10],
    })


@_so_com_personalizacao
def marca_logo(request):
    """O logo aparece antes do login e nos e-mails, por isso é público."""
    logo = empresa.atual().logo
    if not logo:
        raise Http404
    resposta = HttpResponse(bytes(logo), content_type="image/png")
    resposta["Cache-Control"] = "public, max-age=86400"
    resposta["X-Content-Type-Options"] = "nosniff"
    return resposta
