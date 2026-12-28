"""O que a pessoa vê quando algo não abre, e a conferência da sessão."""
from django.http import JsonResponse
from django.middleware.csrf import get_token, REASON_NO_CSRF_COOKIE
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from .. import segundo_fator


def formulario_vencido(request, reason=""):
    """O Django não reconheceu o envio. Cada causa pede uma coisa diferente a quem está na tela."""
    if reason == REASON_NO_CSRF_COOKIE:
        texto = "O navegador não guardou os cookies da plataforma, e o envio não foi gravado. Libere os cookies e tente de novo."
    elif reason.startswith(("Origin checking failed", "Referer checking failed")):
        texto = (
            "O envio veio de um endereço que a plataforma não reconhece e não foi gravado. Entre pelo endereço de sempre. "
            "Se continuar, avise quem cuida da plataforma."
        )
    else:
        texto = (
            "Esta tela ficou aberta enquanto você saiu ou entrou de novo, e o envio não foi gravado. "
            "Volte, atualize a página e envie outra vez."
        )
    return render(request, "403.html", {"exception": texto}, status=403)


@never_cache
def sessao(request):
    """Quem está conectado agora. Um formulário longo confere isto antes de sair da tela."""
    return JsonResponse({"pessoa": None if segundo_fator.falta(request) else request.user.pk, "csrf": get_token(request)})
