"""Papéis, retorno de página e medição usados por várias telas."""
import time

from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from .models import RegraUsuario
from .textos import numero


def medir_tempo(view_func):
    """Decorator para medir o tempo de execução de uma view."""
    def wrapper(request, *args, **kwargs):
        inicio = time.time()
        nome_view = view_func.__name__
        path = request.path
        
        try:
            response = view_func(request, *args, **kwargs)
            tempo_total = time.time() - inicio
            print(f"[TEMPO] {nome_view} | Path: {path} | Tempo: {tempo_total:.4f}s")
            return response
        except Exception as e:
            tempo_total = time.time() - inicio
            print(f"[TEMPO] {nome_view} | Path: {path} | Tempo: {tempo_total:.4f}s | ERRO: {str(e)}")
            raise
    return wrapper


def _versoes_da_tela(request):
    """{pedido: versão} que a lista mostrava. O que falta ou veio errado fica de fora, e a decisão é recusada."""
    pares = (par.partition(":") for par in request.POST.get("versoes", "").split(","))
    return {numero(pk): versao for pk, _, versao in pares if numero(pk) is not None}


def _is_gestor(user):
    """Usuário com regra Gestor Administrativo (Regras de usuários no Admin)."""
    return (
        user.is_authenticated
        and user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO).exists()
    )


def _is_gestor_simples(user):
    """Usuário com regra Gestor (não administrativo)."""
    return (
        user.is_authenticated
        and user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR).exists()
    )


def _safe_next_url(next_url, default_name="intra:aprovar_reembolsos"):
    """Aceita apenas paths relativos internos (evita open redirect)."""
    if (
        next_url
        and next_url.startswith("/")
        and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None)
    ):
        return next_url
    return reverse(default_name)


def _voltar_para_origem(request, default_name="intra:ultimos_reembolsos"):
    """Volta para a página de onde a pessoa veio, se for deste sistema."""
    for destino in (request.GET.get("next"), request.META.get("HTTP_REFERER")):
        if (
            destino
            and destino.startswith(("/", "http://", "https://"))
            and url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()})
        ):
            if "ultimos-reembolsos" in destino:
                break
            return redirect(destino)
    return redirect(default_name)
