"""
Limpeza do que chega, volta ao login, código do celular e cadastro completo.

ExigeCadastroCompletoMiddleware redireciona usuário logado que ainda não completou nome e dados de pagamento
para /completar-cadastro/. Usa request.path para evitar loop (resolver_match
pode não estar definido quando o middleware executa).
"""
import errno
import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import IntegrityError
from django.http import HttpResponseBadRequest, UnreadablePostError
from django.shortcuts import redirect, resolve_url
from django.urls import reverse
from django.utils.http import urlencode
from . import segundo_fator
from .models import PerfilSolicitante, RegraUsuario

# URLs que não exigem cadastro completo (prefixos)
_PATH_PODE_NAO_TER_CADASTRO = (
    "/login",
    "/codigo-do-celular/",
    "/logout",
    "/esqueceu-acesso",
    "/completar-cadastro",
    "/redefinir-senha",
    "/convite/",
    "/manual",
    "/privacidade",
    "/planos/",
    "/quero-assinar/",
    "/demonstracao/",
    "/pedido-recebido/",
    "/admin",
    "/aprovar-reembolsos",
    "/ultimos-reembolsos-gestor",
    "/reembolso/decidir-lote",
    "/anexo/",
    "/sessao/",
    "/saude/",
    "/marca/",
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


class PedidoEstranhoMiddleware:
    """Recusa o que nenhum navegador manda por estas telas e que daria erro 500 lá dentro.

    Sem isto, qualquer pessoa de fora poderia provocar erros de propósito e gastar os avisos do dia (`intra/saude.py`).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Outra codificação deixa passar caracteres que não podem ser gravados nem mostrados.
        if request.content_params.get("charset", "utf-8").lower() not in ("utf-8", "utf8"):
            return HttpResponseBadRequest("Envie o texto em UTF-8.", content_type="text/plain; charset=utf-8")
        for nome in [nome for nome, valor in request.COOKIES.items() if "\x00" in valor]:
            del request.COOKIES[nome]
        return self.get_response(request)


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
            except (LookupError, OSError) as erro:
                # Nome de arquivo com codificação que não existe ou comprido demais. Disco cheio continua sendo erro.
                if isinstance(erro, OSError) and erro.errno != errno.ENAMETOOLONG:
                    raise
                return HttpResponseBadRequest("O envio veio malformado.", content_type="text/plain; charset=utf-8")
        return self.get_response(request)


class SessaoTerminadaMiddleware:
    """Quem envia um formulário depois de a sessão terminar fica sabendo que nada foi gravado.

    O login não volta para o endereço do envio, que muitas vezes não abre como página.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def process_exception(self, request, exception):
        """A conta foi excluída enquanto a pessoa salvava, e o que ela gravava apontava para a conta."""
        if not isinstance(exception, (IntegrityError, ObjectDoesNotExist, PermissionDenied)) or not request.user.is_authenticated:
            return None
        if get_user_model().objects.filter(pk=request.user.pk, is_active=True).exists():
            return None
        return self._sair(request)

    def _sair(self, request):
        ativa = get_user_model().objects.filter(pk=request.user.pk, is_active=True).exists()
        logout(request)
        messages.error(
            request,
            "Sua sessão terminou enquanto a tela salvava. Entre de novo e confira se a mudança foi gravada."
            if ativa else "Esta conta não está mais ativa.",
        )
        return redirect(resolve_url(settings.LOGIN_URL))

    def __call__(self, request):
        anonimo = request.method == "POST" and not request.user.is_authenticated
        resposta = self.get_response(request)
        login = resolve_url(settings.LOGIN_URL)
        if anonimo and resposta.status_code == 302 and resposta["Location"].startswith(f"{login}?next="):
            messages.error(request, "Sua sessão terminou, e o que você enviou não foi gravado. Entre de novo.")
            return redirect(login)
        sessao = request.session
        if sessao.session_key and sessao.modified and not sessao.exists(sessao.session_key):
            return self._sair(request)  # a sessão acabou no meio: gravá-la daria erro
        return resposta


class SegundoFatorMiddleware:
    """A sessão que entrou só com a senha abre a tela do passo que falta e as páginas públicas. Mais nada."""

    LIVRES = ("logout", "login", "privacidade", "manual", "marca_logo", "saude", "sessao")
    TELAS = {segundo_fator.CODIGO: "intra:login_codigo", segundo_fator.CADASTRAR: "intra:codigo_do_celular"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        falta = segundo_fator.falta(request)
        if not falta:
            return self.get_response(request)
        tela = reverse(self.TELAS[falta])
        if request.path in (tela, *(reverse(f"intra:{nome}") for nome in self.LIVRES)):
            return self.get_response(request)
        if request.method in ("GET", "HEAD"):
            return redirect(f"{tela}?{urlencode({'next': request.get_full_path()})}")
        messages.error(request, "Falta o código do celular para terminar de entrar. O que você enviou não foi gravado.")
        return redirect(tela)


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
