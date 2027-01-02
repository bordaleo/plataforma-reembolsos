"""Marca, regras e política da empresa. Responde 404 enquanto PERSONALIZACAO_ATIVA estiver desligada."""
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render

from .. import decisoes, empresa, uso
from ..forms import ConfiguracaoForm
from ..models import MudancaRegra, PoliticaReembolso, RegraUsuario
from ..permissao import tem_papel


def _so_com_personalizacao(view):
    @wraps(view)
    def protegida(request):
        if not settings.PERSONALIZACAO_ATIVA:
            raise Http404
        return view(request)

    return protegida


def _so_financeiro(user):
    if not tem_papel(user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
        raise PermissionDenied("Acesso restrito ao financeiro.")


@_so_com_personalizacao
@login_required
def configuracao(request):
    _so_financeiro(request.user)
    config = empresa.atual()
    versao = empresa.versao(config)
    form = ConfiguracaoForm(request.POST or None, request.FILES or None, instance=config)
    if request.method == "POST" and form.is_valid():
        erro = empresa.salvar(form, request.user, request.POST.get("versao", ""))
        if erro:
            messages.error(request, erro)
            return redirect("intra:configuracao")
        escurecida = " A cor foi escurecida para o texto branco ficar legível." if form.cor_mudou else ""
        messages.success(request, f"Configurações salvas.{escurecida}")
        return redirect("intra:configuracao")
    return render(request, "intra/configuracao.html", {
        # Depois de um erro, a tela continua com a versão que leu.
        "form": form, "versao": request.POST.get("versao", versao), "trocas": MudancaRegra.objects.all()[:10],
        "uso": uso.por_mes(), "sem_quem_decida": decisoes.sem_quem_decida(),
        "sem_quem_pague": decisoes.sem_quem_pague(),
        "politica": PoliticaReembolso.objects.defer("arquivo").first(), "politica_mb": empresa.POLITICA_MB,
    })


@_so_com_personalizacao
@login_required
def trocar_politica(request):
    _so_financeiro(request.user)
    if request.method == "POST":
        tirar, da_tela = "tirar" in request.POST, request.POST.get("versao", "")
        erro = empresa.tirar_politica(request.POST["tirar"], request.user) if tirar else (
            empresa.trocar_politica(request.FILES.get("politica"), da_tela, request.user)
        )
        if erro:
            messages.error(request, erro)
        elif tirar:
            messages.success(request, "Política tirada. O botão saiu da tela inicial de todos.")
        else:
            messages.success(request, f"Política {'trocada' if da_tela else 'enviada'}. Todos já veem a nova na tela inicial.")
    return redirect("intra:configuracao")


@_so_com_personalizacao
@login_required
def politica(request):
    resposta = HttpResponse(
        bytes(get_object_or_404(PoliticaReembolso).arquivo), content_type="application/pdf"
    )
    resposta["Content-Disposition"] = 'inline; filename="politica-de-reembolso.pdf"'
    resposta["Cache-Control"] = "private, no-store"  # a trocada não pode continuar aparecendo
    return resposta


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
