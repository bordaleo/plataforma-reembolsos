"""Comprovantes: só saem pelo sistema, para quem pode ver a solicitação."""
import logging
import mimetypes
import os

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse

from ..models import ItemReembolso
from ..permissao import pode_ler_documento

logger = logging.getLogger(__name__)

# Os demais tipos (HTML e SVG, por exemplo) podem conter código: só para baixar.
ABRE_NA_TELA = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/webp"}


def url_do_anexo(item):
    return reverse("intra:item_anexo", args=[item.pk]) if item.anexo else None


@login_required
def item_anexo(request, pk):
    item = get_object_or_404(ItemReembolso.objects.select_related("solicitacao"), pk=pk)
    if not pode_ler_documento(request.user, item.solicitacao):
        raise PermissionDenied("Você não tem acesso a este comprovante.")
    if not item.anexo:
        raise Http404
    try:
        arquivo = item.anexo.open("rb")
    except FileNotFoundError as erro:
        logger.exception("Comprovante do item #%s não existe mais", item.pk)
        raise Http404 from erro
    except Exception:
        logger.exception("Comprovante do item #%s indisponível", item.pk)
        return HttpResponse("O comprovante não pôde ser aberto agora. Tente de novo em alguns minutos.", status=503)
    nome = os.path.basename(item.anexo.name)
    tipo = mimetypes.guess_type(nome)[0]
    na_tela = tipo in ABRE_NA_TELA
    resposta = FileResponse(
        arquivo,
        as_attachment=not na_tela,
        filename=nome,
        content_type=tipo if na_tela else "application/octet-stream",
    )
    resposta["Cache-Control"] = "private, no-store"
    resposta["X-Content-Type-Options"] = "nosniff"
    return resposta
