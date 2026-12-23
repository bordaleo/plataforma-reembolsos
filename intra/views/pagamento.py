"""Pagar, pedir assinatura e concluir."""
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from .. import assinaturas
from ..comum import _is_gestor, _safe_next_url, _voltar_para_origem
from ..docusign_integration import criar_url_assinatura, reenviar_envelope_docusign
from ..emails import _enviar_email_aprovacao_final
from ..enderecos import url_publica
from ..models import HistoricoReembolso, SolicitacaoReembolso
from ..pedido_assinatura import _avisar_pagamento, _pedir_assinaturas
from .assinatura import assinar_no_sistema

logger = logging.getLogger(__name__)


@login_required
def reembolso_marcar_pago(request, pk):
    """Marca uma solicitação como paga e envia para DocuSign."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se pode marcar como pago (deve estar aprovado pelo gestor admin e não estar pago)
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO or sol.pago:
        messages.error(request, "Esta solicitação não pode ser marcada como paga.")
        return _voltar_para_origem(request)
    
    if request.method == "POST":
        # Marcar como pago
        sol.pago = True
        sol.pago_em = timezone.now()
        sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.save()
        
        _avisar_pagamento(request, _pedir_assinaturas(sol, request))
        
        return _voltar_para_origem(request)
    
    # Se não for POST, redirecionar
    return redirect("intra:ultimos_reembolsos")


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
    tag, extra = _pedir_assinaturas(sol, request)
    if tag == "ok":
        messages.success(
            request,
            f"Quem falta assinar a solicitação #{sol.pk} foi avisado por e-mail.",
        )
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


@login_required
def reembolso_programar_pagamento(request, pk):
    """Programa uma data de pagamento ou marca como pago imediatamente."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    if request.method != "POST":
        # Abrir o endereço não aprova nem avisa ninguém.
        return redirect("intra:aprovar_reembolsos")

    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    aprovou_agora = False
    # Se ainda não foi aprovado pelo gestor admin, aprovar primeiro
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO:
        # Verificar se pode aprovar (deve estar aprovado pelo gestor)
        if sol.status_gestor != SolicitacaoReembolso.STATUS_APROVADO:
            messages.error(request, "Esta solicitação ainda não foi aprovada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.error(request, "Esta solicitação já foi processada pelo gestor administrativo.")
            return redirect("intra:aprovar_reembolsos")
        
        # Aprovar pelo gestor admin (só vale depois de validar o pedido e salvar)
        aprovou_agora = True
        sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
        sol.aprovado_por_gestor_admin = request.user
        sol.aprovado_em_gestor_admin = timezone.now()
        sol.motivo_rejeicao_gestor_admin = ""
    
    # Verificar se já está pago
    if sol.pago:
        messages.error(request, "Esta solicitação já foi paga.")
        return redirect("intra:aprovar_reembolsos")
    
    data_pagamento = request.POST.get("data_pagamento", "").strip()
    marcar_como_pago = request.POST.get("marcar_como_pago", "") == "on"
    
    if marcar_como_pago:
        # Marcar como pago imediatamente (mesma lógica de reembolso_marcar_pago)
        sol.pago = True
        sol.pago_em = timezone.now()
        sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.data_pagamento_programada = None
        sol.save()
        
        _avisar_pagamento(request, _pedir_assinaturas(sol, request))
    elif data_pagamento:
        # Programar data de pagamento
        try:
            from datetime import datetime, date
            data_obj = datetime.strptime(data_pagamento, '%Y-%m-%d').date()
            hoje = date.today()
            
            # Capturar data anterior ANTES de alterar
            data_anterior = sol.data_pagamento_programada
            
            sol.data_pagamento_programada = data_obj
            
            # Se a data programada for hoje ou já passou, processar imediatamente
            if data_obj <= hoje:
                # Processar como pago imediatamente
                sol.pago = True
                sol.pago_em = timezone.now()
                sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
                sol.data_pagamento_programada = None  # Limpar data programada após processar
                sol.save()
                
                _avisar_pagamento(
                    request,
                    _pedir_assinaturas(sol, request),
                    "Como a data de pagamento é hoje ou já passou, não foi preciso agendar. ",
                )
            else:
                # Data futura - programar e definir status como PAGAMENTO_AGENDADO
                sol.status = SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO
                sol.save()
                
                # Registrar no histórico se houve alteração de data
                if data_anterior and data_anterior != data_obj:
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        usuario=request.user,
                        acao="ALTERACAO_DATA_PAGAMENTO",
                        descricao=f"Data de pagamento alterada de {data_anterior.strftime('%d/%m/%Y')} para {data_obj.strftime('%d/%m/%Y')}"
                    )
                elif not data_anterior:
                    # Primeira vez programando
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        usuario=request.user,
                        acao="PROGRAMACAO_PAGAMENTO",
                        descricao=f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')}"
                    )
                
                messages.success(request, f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')}.")
        except ValueError:
            messages.error(request, "Data de pagamento inválida.")
    else:
        messages.error(request, "Por favor, informe uma data de pagamento ou marque como pago.")
    
    # Avisar da aprovação somente se ela foi mesmo gravada
    if aprovou_agora and SolicitacaoReembolso.objects.filter(
        pk=sol.pk, status_gestor_admin=SolicitacaoReembolso.STATUS_APROVADO
    ).exists():
        _enviar_email_aprovacao_final(sol, aprovado=True)

    # Verificar se veio da página de últimos reembolsos
    next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
    if next_url:
        if '/ultimos-reembolsos-gestor/' in next_url:
            return redirect("intra:ultimos_reembolsos_gestor")
        elif '/ultimos-reembolsos/' in next_url:
            return redirect("intra:ultimos_reembolsos")
    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_concluir(request, pk):
    """Conclui uma solicitação aprovada, paga e assinada por todas as partes."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")

    with transaction.atomic():
        # A trava impede que dois cliques concluam e registrem duas vezes.
        sol = get_object_or_404(SolicitacaoReembolso.objects.select_for_update(), pk=pk)
        if sol.concluido:
            messages.warning(request, "Esta solicitação já foi concluída.")
        elif sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO:
            messages.error(request, "Apenas solicitações aprovadas podem ser concluídas.")
        elif not sol.pago:
            messages.error(request, "Esta solicitação ainda não foi paga.")
        elif not assinaturas.completa(sol):
            messages.error(request, "A solicitação ainda não foi assinada por todas as partes.")
        else:
            sol.concluido = True
            sol.concluido_em = timezone.now()
            sol.status = SolicitacaoReembolso.STATUS_CONCLUIDO
            sol.save()
            HistoricoReembolso.objects.create(
                solicitacao=sol,
                usuario=request.user,
                acao="Concluída",
                descricao="Solicitação concluída pelo gestor administrativo.",
            )
            messages.success(request, f"Solicitação #{sol.pk} concluída com sucesso!")
    return _voltar_para_origem(request)
