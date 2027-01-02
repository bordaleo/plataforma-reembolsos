"""Comprovantes: só saem pelo sistema, para quem pode ver a solicitação."""
import logging
import os
import re

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .. import comprovantes, empresa, nota, repetidos
from ..comum import _is_gestor
from ..formulario import _cpfs_de
from ..models import ItemReembolso, SolicitacaoReembolso
from ..permissao import pode_ler_documento
from ..textos import moeda, numero

logger = logging.getLogger(__name__)

# Como cada um começa. Os demais tipos (HTML e SVG, por exemplo) podem conter código: só para baixar.
ABRE_NA_TELA = {
    rb"\x89PNG\r\n\x1a\n": "image/png", rb"\xff\xd8\xff": "image/jpeg", rb"GIF8[79]a": "image/gif",
    rb"RIFF.{4}WEBP": "image/webp",
}


def _tipo_na_tela(comeco):
    """Pelo conteúdo, como no documento: o nome pode dizer outra coisa. Vazio se é só para baixar."""
    if comprovantes.eh_pdf(comeco):
        return "application/pdf"
    return next((tipo for marca, tipo in ABRE_NA_TELA.items() if re.match(marca, comeco, re.DOTALL)), "")


def url_do_anexo(item):
    return reverse("intra:item_anexo", args=[item.pk]) if item.anexo else None


@login_required
@require_POST
@never_cache
def ler_nota(request):
    """O que a nota escolhida diz, para preencher a tela. Não guarda nada: o arquivo vem de novo no envio."""
    arquivo, digital = request.FILES.get("anexo"), request.POST.get("digital", "")
    if arquivo and arquivo.size <= nota.MAIOR_XML:
        conteudo = arquivo.read()
        digital, lida = repetidos.digital(conteudo), nota.ler(conteudo)
    elif repetidos.DIGITAL.fullmatch(digital):  # de foto e PDF a tela manda só a marca
        lida = nota.Nota()
    else:
        return JsonResponse({})
    pedido = SolicitacaoReembolso.objects.filter(pk=numero(request.POST.get("pedido"))).first()
    de_outro = pedido and pedido.user_id != request.user.pk
    if de_outro and not _is_gestor(request.user):
        pedido = de_outro = None  # responde igual ao número que não existe
    config = empresa.atual()
    if de_outro:
        # Não é o dono da nota: em nome de quem ela está, só se confere quando ele salvar.
        repetido, nota_de = repetidos.para_o_financeiro(digital, lida.chave, pedido), ""
    else:
        repetido = repetidos.para_quem_pede(request.user, digital, lida.chave, pedido)
        nota_de = empresa.em_nome_de(lida, _cpfs_de(request.user, request.POST.getlist("cpf")[:2]), config)
    return JsonResponse({
        "repetido": repetido,
        "nota_de": empresa.aviso_da_nota(nota_de, empresa.regra_da_nota(config), config),
        "valor": moeda(lida.valor).removeprefix("R$ ") if lida.valor else "",
        "data": lida.data.isoformat() if lida.data else "",
        "emitente": lida.emitente,
    })


@login_required
def item_anexo(request, pk):
    item = get_object_or_404(ItemReembolso.objects.select_related("solicitacao"), pk=pk)
    if not pode_ler_documento(request.user, item.solicitacao):
        raise PermissionDenied("Você não tem acesso a este comprovante.")
    if not item.anexo:
        raise Http404
    try:
        arquivo = item.anexo.open("rb")
        tipo = _tipo_na_tela(arquivo.read(1024))
        arquivo.seek(0)
    except FileNotFoundError as erro:
        logger.exception("Comprovante do item #%s não existe mais", item.pk)
        raise Http404 from erro
    except Exception:
        logger.exception("Comprovante do item #%s indisponível", item.pk)
        return HttpResponse("O comprovante não pôde ser aberto agora. Tente de novo em alguns minutos.", status=503)
    resposta = FileResponse(
        arquivo,
        as_attachment=not tipo,
        filename=os.path.basename(item.anexo.name),
        content_type=tipo or "application/octet-stream",
    )
    resposta["Cache-Control"] = "private, no-store"
    resposta["X-Content-Type-Options"] = "nosniff"
    return resposta
