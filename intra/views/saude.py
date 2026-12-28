"""O endereço que um vigia abre de tempos em tempos. Não pede login e não diz o que está errado."""
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .. import saude


@never_cache
@require_safe
def ver(request):
    try:
        bem = not saude.problemas()
    except Exception:  # o banco não respondeu
        bem = False
    resposta = HttpResponse("ok" if bem else "com problema", status=200 if bem else 503, content_type="text/plain; charset=utf-8")
    resposta._has_been_logged = True  # senão o Django anotaria um erro a cada visita do vigia
    return resposta
