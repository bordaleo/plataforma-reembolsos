"""Papéis, retorno de página e medição usados por várias telas."""
import time

from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from .models import RegraUsuario, SolicitacaoReembolso


def _q_excluir_solicitacao_ja_concluida():
    """Evita o mesmo pedido em 'Em processo' e 'Concluídos' quando status/concluido divergem no banco."""
    return ~(Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True))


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
