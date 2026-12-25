"""Pagar, pedir assinatura e concluir."""
import logging
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect

from .. import assinaturas, consultas, decisoes
from ..comum import _is_gestor, _safe_next_url, _versoes_da_tela, _voltar_para_origem
from ..docusign_integration import criar_url_assinatura, reenviar_envelope_docusign
from ..enderecos import url_publica
from ..models import ConsultaDados, SolicitacaoReembolso
from ..pedido_assinatura import _avisar_pagamento, _pedir_assinaturas
from .assinatura import assinar_no_sistema

logger = logging.getLogger(__name__)


@login_required
def reembolso_marcar_pago(request, pk):
    """Marca uma solicitação como paga e pede as assinaturas."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    get_object_or_404(SolicitacaoReembolso, pk=pk)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    try:
        versao = _versoes_da_tela(request).get(pk, "")
        _avisar_pagamento(request, decisoes.marcar_paga(pk, request.user, request, versao))
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
    return _voltar_para_origem(request)


@login_required
def reembolso_enviar_docusign(request, pk):
    """Pede de novo as assinaturas que faltam. No DocuSign, cria o envelope que faltou."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago:
        messages.error(
            request,
            "Só é possível pedir assinatura depois que a solicitação estiver marcada como paga.",
        )
        return redirect("intra:ultimos_reembolsos")
    if (sol.status_docusign or "").lower() in ("declined", "voided"):
        # Recusado ou cancelado não anda mais: sai o envelope antigo e vai um novo.
        with transaction.atomic():
            sol = get_object_or_404(SolicitacaoReembolso.objects.select_for_update(), pk=pk)
            # Outra pessoa pode ter pedido antes, ou desfeito o pagamento.
            if sol.pago and (sol.status_docusign or "").lower() in ("declined", "voided"):
                assinaturas.descartar(sol, request.user, "O envelope foi recusado ou cancelado no DocuSign.")
    tag, extra = _pedir_assinaturas(sol, request)
    if tag == "ok":
        messages.success(
            request,
            f"Quem falta assinar a solicitação #{sol.pk} foi avisado por e-mail.",
        )
    elif tag == "sem_aviso":
        messages.warning(request, f"O documento está pronto, mas {extra}. Peça que entre na plataforma para assinar.")
    elif tag == "skipped":
        messages.info(
            request,
            "Esta solicitação já possui um envelope DocuSign registrado.",
        )
    else:
        messages.error(request, f"Não foi possível pedir as assinaturas: {extra}.")
    return redirect("intra:ultimos_reembolsos")


@login_required
def reembolso_assinar(request, pk):
    """Abre a assinatura no próprio sistema ou, se o pedido está no DocuSign, a tela dele."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    voltar = _safe_next_url(request.GET.get("next"), default_name="intra:meus_reembolsos")
    if assinaturas.interna(sol):
        return assinar_no_sistema(request, sol, voltar)
    if not sol.envelope_id_docusign:
        messages.error(request, "Esta solicitação ainda não foi enviada para assinatura.")
        return redirect(voltar)
    email = (request.user.email or "").strip()
    try:
        url = criar_url_assinatura(
            sol.envelope_id_docusign,
            email,
            url_publica(request, voltar),
        )
    except Exception as e:
        logger.warning("Falha ao abrir assinatura da solicitação #%s: %s", pk, e)
        messages.error(request, str(e) or "Não foi possível abrir a assinatura.")
        return redirect(voltar)
    # O documento no DocuSign traz CPF, PIX e conta.
    consultas.registrar(request.user, sol.user, ConsultaDados.PDF, sol.pk)
    return redirect(url)


@login_required
def reembolso_reenviar_docusign(request, pk):
    """Reenvia notificação DocuSign (envelope já existente, ainda em andamento). Gestor administrativo apenas."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago or not sol.envelope_id_docusign:
        messages.error(
            request,
            "Só é possível reenviar ao DocuSign quando a solicitação está paga e já possui envelope.",
        )
        return redirect("intra:ultimos_reembolsos")
    st = (sol.status_docusign or "").lower()
    if st in ("completed", "signed", "voided", "declined"):
        messages.warning(
            request,
            "Este envelope não permite reenvio (já concluído, cancelado ou recusado no DocuSign).",
        )
        return redirect("intra:ultimos_reembolsos")
    try:
        reenviar_envelope_docusign(sol.envelope_id_docusign)
        messages.success(
            request,
            f"Reenvio ao DocuSign acionado para a solicitação #{sol.pk}.",
        )
    except Exception as e:
        logger.error("reembolso_reenviar_docusign pk=%s: %s", pk, e)
        messages.error(request, f"Não foi possível reenviar ao DocuSign: {e}")
    return redirect("intra:ultimos_reembolsos")


def _voltar_para_a_lista(request):
    origem = request.GET.get("next") or request.META.get("HTTP_REFERER", "")
    if "/ultimos-reembolsos-gestor/" in origem:
        return redirect("intra:ultimos_reembolsos_gestor")
    if "/ultimos-reembolsos/" in origem:
        return redirect("intra:ultimos_reembolsos")
    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_programar_pagamento(request, pk):
    """Aprova, se faltar, e programa o pagamento ou marca como pago na hora."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        # Abrir o endereço não aprova nem avisa ninguém.
        return redirect("intra:aprovar_reembolsos")
    get_object_or_404(SolicitacaoReembolso, pk=pk)

    data = None
    if request.POST.get("marcar_como_pago") != "on":
        texto = request.POST.get("data_pagamento", "").strip()
        if not texto:
            messages.error(request, "Por favor, informe uma data de pagamento ou marque como pago.")
            return _voltar_para_a_lista(request)
        try:
            data = datetime.strptime(texto, "%Y-%m-%d").date()
        except ValueError:
            messages.error(request, "Data de pagamento inválida.")
            return _voltar_para_a_lista(request)

    try:
        agendou, assinatura = decisoes.pagar_ou_agendar(
            pk, request.user, request, data, versao=_versoes_da_tela(request).get(pk, "")
        )
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
        return redirect("intra:aprovar_reembolsos")
    if agendou:
        messages.success(request, f"Data de pagamento programada para {data:%d/%m/%Y}.")
    else:
        inicio = (
            "Como a data de pagamento é hoje, não foi preciso agendar. " if data else ""
        )
        _avisar_pagamento(request, assinatura, inicio)
    return _voltar_para_a_lista(request)


@login_required
def reembolso_concluir(request, pk):
    """Conclui uma solicitação aprovada, paga e assinada por todas as partes."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    get_object_or_404(SolicitacaoReembolso, pk=pk)
    try:
        decisoes.concluir(pk, request.user)
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
    else:
        messages.success(request, f"Solicitação #{pk} concluída com sucesso!")
    return _voltar_para_origem(request)
