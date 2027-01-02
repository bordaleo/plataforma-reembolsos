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

RECEBIDO = "pedido_do_site"  # cookie assinado, sem nome nem e-mail: a confirmação só abre para quem enviou
UMA_HORA = 60 * 60


def _so_com_site(view):
    @wraps(view)
    def protegida(request, *args, **kwargs):
        if not settings.SITE_ATIVO:
            raise Http404
        return view(request, *args, **kwargs)

    return protegida


def _pagina(request, template, contexto=None, tipo=""):
    return render(request, template, {
        "whatsapp": site.whatsapp(tipo), "contato": settings.SITE_EMAIL, "formulario": site.ligado(), **(contexto or {})})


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
    return _pagina(request, "site/privacidade.html")


def _pedido(request, tipo, formulario, template, contexto=None, inicial=None):
    if not site.ligado():
        return _pagina(request, template, contexto, tipo)
    form = formulario(request.POST or None, initial=inicial)
    erro = ""
    if request.method == "POST" and form.is_valid():
        erro = site.enviar(tipo, form.cleaned_data["email"], form.para_o_email())
        if not erro:
            resposta = redirect("intra:site_recebido")
            resposta.set_signed_cookie(
                RECEBIDO, f"{tipo} {localdate():%d/%m/%Y}", max_age=UMA_HORA, path=resposta["Location"],
                secure=settings.SESSION_COOKIE_SECURE, httponly=True, samesite="Lax",
            )
            return resposta
    return _pagina(request, template, {"form": form, "erro": erro, **(contexto or {})}, tipo)


@never_cache
@_so_com_site
def assinar(request):
    codigo = request.GET.get("plano", "")
    escolhido = next((plano for plano in site.PLANOS if plano.codigo == codigo), None)
    return _pedido(request, site.ASSINAR, PedidoAssinaturaForm, "site/assinar.html", {
        "planos": site.PLANOS, "escolhido": escolhido,
        "conversa_do_plano": site.whatsapp(site.ASSINAR, escolhido) if escolhido else "",
        "conversas": [(plano, site.whatsapp(site.ASSINAR, plano)) for plano in site.PLANOS],
    }, {"plano": codigo})


@never_cache
@_so_com_site
def demonstracao(request):
    return _pedido(request, site.DEMONSTRACAO, PedidoDemonstracaoForm, "site/demonstracao.html")


@never_cache
@_so_com_site
def recebido(request):
    tipo, _, dia = request.get_signed_cookie(RECEBIDO, "", max_age=UMA_HORA).partition(" ")
    if not dia:
        return redirect("intra:home")
    return _pagina(request, "site/recebido.html", {"assinatura": tipo == site.ASSINAR, "dia": dia}, site.ENVIADO)
