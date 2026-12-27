"""Marca e regras da empresa. Responde 404 enquanto PERSONALIZACAO_ATIVA estiver desligada."""
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render

from .. import empresa, uso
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
    config = empresa.atual()
    versao = empresa.versao(config)
    form = ConfiguracaoForm(request.POST or None, request.FILES or None, instance=config)
    if request.method == "POST" and form.is_valid():
        if not empresa.salvar(form, request.user, request.POST.get("versao", "")):
            messages.error(
                request, "Outra pessoa mudou as configurações enquanto esta tela estava aberta. "
                "Nada foi gravado: confira os valores de agora e faça a sua mudança de novo.",
            )
            return redirect("intra:configuracao")
        escurecida = " A cor foi escurecida para o texto branco ficar legível." if form.cor_mudou else ""
        messages.success(request, f"Configurações salvas.{escurecida}")
        return redirect("intra:configuracao")
    return render(request, "intra/configuracao.html", {
        # Depois de um erro, a tela continua com a versão que leu.
        "form": form, "versao": request.POST.get("versao", versao), "trocas": MudancaRegra.objects.all()[:10],
        "uso": uso.por_mes(),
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
