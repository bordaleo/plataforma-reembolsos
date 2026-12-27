"""Páginas do site de apresentação. Veja `intra/site.py`."""
from functools import wraps

from django.conf import settings
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.timezone import localdate
from django.views.decorators.cache import never_cache

from .. import site
from ..forms import PedidoAssinaturaForm, PedidoDemonstracaoForm
from .acesso import home

RECEBIDO = "pedido_do_site"  # na sessão: a confirmação só abre para quem enviou


def _so_com_site(view):
    @wraps(view)
    def protegida(request, *args, **kwargs):
        if not settings.SITE_ATIVO:
            raise Http404
        return view(request, *args, **kwargs)

    return protegida


def _pagina(request, template, contexto=None, tipo=""):
    return render(request, template, {"whatsapp": site.whatsapp(tipo), **(contexto or {})})


def porta(request):
    """O endereço principal. Sem o site, é a tela inicial de sempre."""
    return _porta_do_site(request) if settings.SITE_ATIVO else home(request)


@never_cache
def _porta_do_site(request):
    """Site para quem chega, tela inicial para quem já entrou. O mesmo endereço muda ao entrar: o navegador não guarda."""
    if not request.user.is_authenticated and request.method in ("GET", "HEAD"):
        return _pagina(request, "site/inicio.html", {"planos": site.PLANOS})
    return home(request)


@_so_com_site
def planos(request):
    return _pagina(request, "site/planos.html", {"planos": site.PLANOS})


@_so_com_site
def privacidade(request):
    return _pagina(request, "site/privacidade.html", {"contato": settings.SITE_EMAIL})


def _pedido(request, tipo, formulario, template, inicial=None):
    form = formulario(request.POST or None, initial=inicial)
    erro = ""
    if request.method == "POST" and form.is_valid():
        erro = site.enviar(tipo, form.cleaned_data["email"], form.para_o_email())
        if not erro:
            request.session[RECEBIDO] = {"tipo": tipo, "dia": localdate().strftime("%d/%m/%Y")}
            return redirect("intra:site_recebido")
    return _pagina(request, template, {
        "form": form, "erro": erro, "contato": settings.SITE_EMAIL if site.ligado() else "", "planos": site.PLANOS,
    }, tipo)


@never_cache
@_so_com_site
def assinar(request):
    return _pedido(
        request, site.ASSINAR, PedidoAssinaturaForm, "site/assinar.html", {"plano": request.GET.get("plano", "")}
    )


@never_cache
@_so_com_site
def demonstracao(request):
    return _pedido(request, site.DEMONSTRACAO, PedidoDemonstracaoForm, "site/demonstracao.html")


@never_cache
@_so_com_site
def recebido(request):
    pedido = request.session.get(RECEBIDO)
    if not pedido:
        return redirect("intra:home")
    return _pagina(request, "site/recebido.html", {
        "assinatura": pedido["tipo"] == site.ASSINAR, "dia": pedido["dia"], "contato": settings.SITE_EMAIL,
    }, site.ENVIADO)
