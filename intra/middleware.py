"""
Limpeza do que chega, volta ao login e cadastro completo.

ExigeCadastroCompletoMiddleware redireciona usuário logado que ainda não completou nome e dados de pagamento
para /completar-cadastro/. Usa request.path para evitar loop (resolver_match
pode não estar definido quando o middleware executa).
"""
import re

from django.conf import settings
from django.contrib import messages
from django.http import UnreadablePostError
from django.shortcuts import redirect, resolve_url
from django.urls import reverse
from .models import PerfilSolicitante, RegraUsuario

# URLs que não exigem cadastro completo (prefixos)
_PATH_PODE_NAO_TER_CADASTRO = (
    "/login",
    "/logout",
    "/esqueceu-acesso",
    "/completar-cadastro",
    "/redefinir-senha",
    "/manual",
    "/privacidade",
    "/admin",
    "/aprovar-reembolsos",
    "/ultimos-reembolsos-gestor",
    "/reembolso/decidir-lote",
    "/anexo/",
)
# Para aprovar não é preciso ter conta bancária. Para pedir e para assinar, sim: o nome vai no documento.
_DECIDIR = re.compile(r"/reembolso/\d+/(decidir|detalhe|detalhe-gestor|anexos|pdf)/")


def _is_gestor(user):
    """Apenas Gestor Administrativo não precisa completar cadastro."""
    return (
        user.is_authenticated
        and user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO).exists()
    )


_SENHA = re.compile("senha|password")


def _sem_nulo(dados):
    """O PostgreSQL recusa o caractere nulo. Vem colado de alguns PDFs, e ninguém o vê na tela.

    A senha fica como veio: mudada aqui, a pessoa criaria uma senha diferente da que digitou. O formulário a recusa.
    """
    if not any("\x00" in valor for _, valores in dados.lists() for valor in valores):
        return dados
    limpos = dados.copy()
    for chave, valores in dados.lists():
        if not _SENHA.search(chave):
            limpos.setlist(chave, [valor.replace("\x00", "") for valor in valores])
    limpos._mutable = False
    return limpos


class SemNuloMiddleware:
    """Num lugar só, para busca, motivo e cada campo das telas e do painel."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.GET = _sem_nulo(request.GET)
        if request.method == "POST":
            try:
                request.POST = _sem_nulo(request.POST)
            except UnreadablePostError:
                pass  # o envio foi interrompido: a conferência do formulário, logo depois, recusa
        return self.get_response(request)


class SessaoTerminadaMiddleware:
    """Quem envia um formulário depois de a sessão terminar fica sabendo que nada foi gravado.

    O login não volta para o endereço do envio, que muitas vezes não abre como página.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        anonimo = request.method == "POST" and not request.user.is_authenticated
        resposta = self.get_response(request)
        login = resolve_url(settings.LOGIN_URL)
        if anonimo and resposta.status_code == 302 and resposta["Location"].startswith(f"{login}?next="):
            messages.error(request, "Sua sessão terminou, e o que você enviou não foi gravado. Entre de novo.")
            return redirect(login)
        return resposta


class ExigeCadastroCompletoMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Proteção contra request sem user (caso raro, mas pode acontecer)
        if not hasattr(request, 'user') or not request.user.is_authenticated:
            return self.get_response(request)
        # Apenas Gestor Administrativo não precisa preencher dados no primeiro login
        if _is_gestor(request.user):
            return self.get_response(request)
        path = request.path
        if _DECIDIR.fullmatch(path) or any(path.startswith(p) for p in _PATH_PODE_NAO_TER_CADASTRO):
            return self.get_response(request)
        try:
            perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
            if not perfil.dados_completos:
                return redirect(reverse("intra:completar_cadastro") + "?next=" + path)
        except Exception:
            # Em caso de erro, permitir continuar para não bloquear o acesso
            pass
        return self.get_response(request)
