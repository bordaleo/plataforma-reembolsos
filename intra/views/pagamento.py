"""Pagar, pedir assinatura e concluir."""
import logging
import time
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render

from .. import assinaturas, consultas, decisoes
from ..comum import _is_gestor, _safe_next_url, _versoes_da_tela, _voltar_para_origem
from ..docusign_integration import criar_url_assinatura, ErroDocusign, Prazo, reenviar_envelope_docusign
from ..enderecos import url_publica
from ..models import ConsultaDados, SolicitacaoReembolso
from ..pedido_assinatura import (
    _avisar_pagamento, _get_status_assinatura_docusign, _pedir_assinaturas, aviso_do_envelope, com_aviso,
    liberar_novo_envelope, numero_no_envelope, PrecisaConfirmar,
)
from .assinatura import assinar_no_sistema

logger = logging.getLogger(__name__)


@login_required
def reembolso_marcar_pago(request, pk):
    """Marca uma solicitação como paga e pede as assinaturas."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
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
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago:
        messages.error(
            request,
            "Só é possível pedir assinatura depois que a solicitação estiver marcada como paga.",
        )
        return _voltar_para_origem(request)
    ja_assinaram, confirmado, falha = [], request.POST.get("envelope", ""), None
    if (sol.envelope_id_docusign or confirmado) and not sol.concluido:
        request.comeco_dos_pagamentos = time.monotonic()  # o documento novo conta também o tempo gasto aqui
        try:
            ja_assinaram = liberar_novo_envelope(pk, request.user, confirmado)
        except ErroDocusign as erro:
            falha = erro
        envelope, sol = sol.envelope_id_docusign, get_object_or_404(SolicitacaoReembolso, pk=pk)
        if not sol.pago:
            messages.warning(request, f"O pagamento da solicitação #{pk} foi desfeito. Nenhum documento novo foi enviado.")
            return _voltar_para_origem(request)
        if isinstance(falha, PrecisaConfirmar):
            return render(request, "intra/confirmar_novo_documento.html", {
                "sol": sol, "envelope": envelope, "aviso": falha, "voltar": _voltar_para_origem(request).url,
            })
        if falha:
            messages.error(request, f"{falha}.")
            return _voltar_para_origem(request)
        if sol.concluido:
            messages.info(request, f"Todos já assinaram a solicitação #{pk}, e ela foi concluída.")
            return _voltar_para_origem(request)
    tag, extra = _pedir_assinaturas(sol, request)
    if ja_assinaram:
        messages.warning(request, f"Já tinha assinado o documento antigo e precisa assinar de novo: {', '.join(ja_assinaram)}.")
    if tag == "ok":
        messages.success(request, f"Quem falta assinar a solicitação #{sol.pk} foi avisado por e-mail.")
    elif tag == "sem_aviso":
        messages.warning(request, f"O documento está pronto, mas {extra}. Peça que entre na plataforma para assinar.")
    elif tag == "skipped":
        messages.info(
            request,
            "Esta solicitação já possui um envelope DocuSign registrado.",
        )
    else:
        messages.error(request, f"Não foi possível pedir as assinaturas: {extra}.")
    return _voltar_para_origem(request)


@login_required
def reembolso_assinar(request, pk):
    """Abre a assinatura no próprio sistema ou, se o pedido está no DocuSign, a tela dele."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    voltar = _safe_next_url(request.GET.get("next"), default_name="intra:meus_reembolsos")
    if assinaturas.interna(sol):
        return assinar_no_sistema(request, sol, voltar)
    numero = numero_no_envelope(request.user, sol)
    if not numero:
        raise PermissionDenied("Você não é parte deste documento.")
    if not sol.envelope_id_docusign:
        messages.error(request, "Esta solicitação ainda não foi enviada para assinatura.")
        return redirect(voltar)
    email = (request.user.email or "").strip()
    try:
        url = criar_url_assinatura(
            sol.envelope_id_docusign,
            email,
            url_publica(request, voltar),
            conferir=lambda signers: aviso_do_envelope(sol, signers),
            numero=numero,
        )
    except Exception as e:
        logger.warning("Falha ao abrir assinatura da solicitação #%s: %s", pk, e)
        nao_deu = "Não foi possível abrir a assinatura agora. Tente de novo em alguns minutos."
        messages.error(request, str(e) if isinstance(e, ErroDocusign) else nao_deu)
        return redirect(voltar)
    # O documento no DocuSign traz CPF, PIX e conta.
    consultas.registrar(request.user, sol.user, ConsultaDados.PDF, sol.pk)
    return redirect(url)


@login_required
def reembolso_reenviar_docusign(request, pk):
    """Reenvia notificação DocuSign (envelope já existente, ainda em andamento). Gestor administrativo apenas."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago or not sol.envelope_id_docusign:
        messages.error(
            request,
            "Só é possível reenviar ao DocuSign quando a solicitação está paga e já possui envelope.",
        )
        return _voltar_para_origem(request)
    st = (sol.status_docusign or "").lower()
    if st in ("completed", "signed", "voided", "declined"):
        messages.warning(
            request,
            "Este envelope não permite reenvio (já concluído, cancelado ou recusado no DocuSign).",
        )
        return _voltar_para_origem(request)
    prazo = Prazo()
    info = com_aviso(sol, _get_status_assinatura_docusign(sol, use_cache=False, prazo=prazo))
    envelope, sol = sol.envelope_id_docusign, get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago or sol.envelope_id_docusign != envelope:
        messages.warning(request, f"A solicitação #{pk} mudou enquanto o DocuSign respondia. Nada foi reenviado.")
        return _voltar_para_origem(request)
    if sol.concluido:
        messages.info(request, f"Todos já assinaram a solicitação #{pk}. Não há o que reenviar.")
        return _voltar_para_origem(request)
    if info and info["aviso"]:  # o lembrete iria para o e-mail antigo
        messages.warning(request, info["aviso"])
        return _voltar_para_origem(request)
    if not info or info.get("sem_resposta"):
        messages.error(request, "O DocuSign não respondeu agora. Nada foi reenviado. Tente de novo em alguns minutos.")
        return _voltar_para_origem(request)
    try:
        reenviar_envelope_docusign(sol.envelope_id_docusign, prazo)
        messages.success(
            request,
            f"Reenvio ao DocuSign acionado para a solicitação #{sol.pk}.",
        )
    except Exception as e:
        logger.error("reembolso_reenviar_docusign pk=%s: %s", pk, e)
        messages.error(request, "Não foi possível reenviar ao DocuSign agora. Tente de novo em alguns minutos.")
    return _voltar_para_origem(request)


@login_required
def reembolso_programar_pagamento(request, pk):
    """Aprova, se faltar, e programa o pagamento ou marca como pago na hora."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    if request.method != "POST":
        # Abrir o endereço não aprova nem avisa ninguém.
        return redirect("intra:aprovar_reembolsos")
    get_object_or_404(SolicitacaoReembolso, pk=pk)

    data = None
    if request.POST.get("marcar_como_pago") != "on":
        texto = request.POST.get("data_pagamento", "").strip()
        if not texto:
            messages.error(request, "Por favor, informe uma data de pagamento ou marque como pago.")
            return _voltar_para_origem(request, "intra:aprovar_reembolsos")
        try:
            data = datetime.strptime(texto, "%Y-%m-%d").date()
        except ValueError:
            messages.error(request, "Data de pagamento inválida.")
            return _voltar_para_origem(request, "intra:aprovar_reembolsos")

    try:
        agendou, assinatura = decisoes.pagar_ou_agendar(
            pk, request.user, request, data, versao=_versoes_da_tela(request).get(pk, "")
        )
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
        return _voltar_para_origem(request, "intra:aprovar_reembolsos")
    if agendou:
        messages.success(request, f"Pagamento agendado para {data:%d/%m/%Y}.")
    else:
        inicio = (
            "Como a data de pagamento é hoje, não foi preciso agendar. " if data else ""
        )
        _avisar_pagamento(request, assinatura, inicio)
    return _voltar_para_origem(request, "intra:aprovar_reembolsos")


@login_required
def reembolso_concluir(request, pk):
    """Conclui uma solicitação aprovada, paga e assinada por todas as partes."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    get_object_or_404(SolicitacaoReembolso, pk=pk)
    try:
        decisoes.concluir(pk, request.user)
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
    else:
        messages.success(request, f"Pedido #{pk} concluído.")
    return _voltar_para_origem(request)
