"""O que acontece depois do pagamento: pedir assinaturas, aqui ou no DocuSign."""
import logging
from concurrent.futures import as_completed, ThreadPoolExecutor

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from . import assinaturas
from .docusign_integration import consultar_status_envelope, enviar_documento_para_assinatura
from .models import PerfilSolicitante, SolicitacaoReembolso
from .pdf_reembolso import gerar_pdf

logger = logging.getLogger(__name__)
User = get_user_model()


def _get_status_assinatura_docusign(solicitacao, use_cache=True):
    """
    Obtém o status da assinatura no DocuSign e informações sobre quem está aguardando.
    Retorna dict com informações do status ou None se não houver envelope.
    Usa cache para evitar consultas desnecessárias ao DocuSign.
    """
    if not solicitacao.envelope_id_docusign:
        return assinaturas.situacao(solicitacao)
    
    envelope_id = solicitacao.envelope_id_docusign
    
    # Verificar cache primeiro (TTL de 5 minutos)
    cache_key = f"docusign_status_{envelope_id}"
    if use_cache:
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            # Retornar do cache, mas ainda verificar se precisa atualizar status no banco
            status_envelope = cached_result.get('status')
            if status_envelope and status_envelope != solicitacao.status_docusign:
                solicitacao.status_docusign = status_envelope
                if status_envelope.lower() in ['completed', 'signed']:
                    # Quando todas as partes assinarem, concluir automaticamente
                    if solicitacao.status != SolicitacaoReembolso.STATUS_CONCLUIDO:
                        solicitacao.status = SolicitacaoReembolso.STATUS_CONCLUIDO
                        solicitacao.concluido = True
                        if not solicitacao.concluido_em:
                            solicitacao.concluido_em = timezone.now()
                solicitacao.save(update_fields=['status_docusign', 'status', 'concluido', 'concluido_em'])
            return cached_result
    
    try:
        # Tentar consultar status atualizado do DocuSign
        resposta = consultar_status_envelope(envelope_id)
        status_envelope = resposta.get('status', solicitacao.status_docusign or 'sent')
        
        # Atualizar status no banco se mudou
        status_mudou = False
        if status_envelope != solicitacao.status_docusign:
            solicitacao.status_docusign = status_envelope
            status_mudou = True
        
        # Se todas as partes assinaram, concluir automaticamente
        if status_envelope.lower() in ['completed', 'signed']:
            if solicitacao.status != SolicitacaoReembolso.STATUS_CONCLUIDO:
                solicitacao.status = SolicitacaoReembolso.STATUS_CONCLUIDO
                solicitacao.concluido = True
                if not solicitacao.concluido_em:
                    solicitacao.concluido_em = timezone.now()
                status_mudou = True
        
        # Salvar se houve mudança
        if status_mudou:
            solicitacao.save(update_fields=['status_docusign', 'status', 'concluido', 'concluido_em'])
        
        # Obter informações dos signatários
        signers_info = []
        recipients = resposta.get('recipients', {})
        signers = recipients.get('signers', [])
        
        aguardando_assinatura = []
        for signer in signers:
            signer_status = signer.get('status', '').lower()
            signer_info = {
                'nome': signer.get('name', ''),
                'email': signer.get('email', ''),
                'status': signer_status,
                'routing_order': signer.get('routingOrder', '')
            }
            signers_info.append(signer_info)
            
            # created = ainda não chegou a vez no e-mail. sent/delivered = documento já enviado.
            # Quem já assinou (completed/signed) fica de fora: o botão some para essa pessoa.
            if signer_status in ['created', 'sent', 'delivered']:
                aguardando_assinatura.append(signer_info)
        
        result = {
            'status': status_envelope,
            'status_legivel': _traduzir_status_docusign(status_envelope),
            'signers': signers_info,
            'aguardando_assinatura': aguardando_assinatura
        }
        
        # Salvar no cache por 5 minutos (300 segundos)
        cache.set(cache_key, result, 300)
        
        return result
    except Exception as e:
        logger.warning(f"Erro ao consultar status DocuSign: {e}")
        # Retornar status salvo no banco se houver
        if solicitacao.status_docusign:
            result = {
                'status': solicitacao.status_docusign,
                'status_legivel': _traduzir_status_docusign(solicitacao.status_docusign),
                'signers': [],
                'aguardando_assinatura': []
            }
            # Cachear mesmo em caso de erro (por menos tempo - 1 minuto)
            cache.set(cache_key, result, 60)
            return result
        return None


def _consulta_docusign_sem_cache(request):
    """Depois que a pessoa volta da assinatura, o status precisa ser lido de novo."""
    return (request.GET.get("event") or "").strip().lower() in {
        "signing_complete",
        "decline",
        "cancel",
        "viewing_complete",
    }


def _get_status_assinatura_docusign_parallel(solicitacoes, use_cache=True):
    """
    Consulta status do DocuSign para múltiplas solicitações em paralelo.
    Retorna um dict mapeando pk da solicitação para o resultado.
    Para solicitações sem envelope_id ou já completadas, retorna None.
    """
    if not solicitacoes:
        return {}
    
    # Filtrar apenas solicitações que precisam ser consultadas
    solicitacoes_para_consultar = []
    resultados = {}
    
    for sol in solicitacoes:
        # Sem envelope: a assinatura é no próprio sistema, sem consulta externa
        if not sol.envelope_id_docusign:
            resultados[sol.pk] = assinaturas.situacao(sol)
        # Se já está completed ou signed, não precisa consultar (mas retornar None para manter compatibilidade)
        elif sol.status_docusign and sol.status_docusign.lower() in ['completed', 'signed']:
            resultados[sol.pk] = None
        else:
            # Adicionar à lista para consultar
            solicitacoes_para_consultar.append(sol)
    
    if not solicitacoes_para_consultar:
        return resultados
    
    def consultar_uma(solicitacao):
        """Função auxiliar para consultar uma solicitação."""
        try:
            return solicitacao.pk, _get_status_assinatura_docusign(solicitacao, use_cache=use_cache)
        except Exception as e:
            logger.warning(f"Erro ao consultar DocuSign para solicitação {solicitacao.pk}: {e}")
            return solicitacao.pk, None
    
    # Executar consultas em paralelo (máximo 10 threads simultâneas)
    with ThreadPoolExecutor(max_workers=10) as executor:
        future_to_sol = {
            executor.submit(consultar_uma, sol): sol 
            for sol in solicitacoes_para_consultar
        }
        
        for future in as_completed(future_to_sol):
            try:
                pk, resultado = future.result()
                resultados[pk] = resultado
            except Exception as e:
                logger.error(f"Erro ao processar resultado DocuSign: {e}")
    
    return resultados


def _traduzir_status_docusign(status):
    """
    Traduz o status do DocuSign para português legível.
    """
    traducoes = {
        'sent': 'Enviado - Aguardando assinatura',
        'delivered': 'Entregue - Aguardando assinatura',
        'signed': 'Assinado',
        'completed': 'Completo - Todas as assinaturas concluídas',
        'declined': 'Recusado',
        'voided': 'Cancelado',
        'created': 'Criado',
    }
    return traducoes.get(status.lower(), status)


def _obter_dados_solicitante_para_assinatura(sol):
    """
    Retorna nome e e-mail do solicitante para envio ao DocuSign.
    Prioriza o e-mail salvo na solicitação e usa o usuário como fallback.
    """
    nome_solicitante = sol.user.get_full_name() or sol.user.email
    email_solicitante = (getattr(sol, "email_solicitante", None) or sol.user.email or "").strip()
    try:
        perfil_solicitante = PerfilSolicitante.objects.get(user=sol.user)
        nome_solicitante = perfil_solicitante.nome_solicitante or nome_solicitante
    except PerfilSolicitante.DoesNotExist:
        pass
    return nome_solicitante, email_solicitante


def _obter_dados_gestor_para_assinatura(sol):
    """
    Retorna e-mail e nome do gestor para assinatura (DocuSign),
    usando a MESMA lógica de resolução de nome que o PDF utiliza,
    garantindo que a âncora "Assinatura - {nome_gestor}" coincida.
    """
    from django.contrib.auth import get_user_model
    from intra.models import PerfilSolicitante

    aprovador_informado = (sol.nome_gestor or "").strip()
    if not aprovador_informado:
        return None, None

    User = get_user_model()

    # 1) Tentar localizar usuário interno pelo e-mail informado
    try:
        gestor_user = User.objects.get(email__iexact=aprovador_informado)
        # Nome com a mesma hierarquia do PDF: PerfilSolicitante.nome_solicitante -> full_name -> email
        try:
            perfil = PerfilSolicitante.objects.get(user=gestor_user)
            nome_resolvido = (perfil.nome_solicitante or "").strip()
            if not nome_resolvido:
                raise PerfilSolicitante.DoesNotExist
        except PerfilSolicitante.DoesNotExist:
            nome_resolvido = (gestor_user.get_full_name() or gestor_user.email).strip()
        return gestor_user.email, nome_resolvido
    except User.DoesNotExist:
        pass

    # 2) Aprovador externo: derivar nome amigável do e-mail igual ao PDF
    nome_resolvido = aprovador_informado
    if "@" in aprovador_informado:
        candidato = aprovador_informado.split("@")[0].replace(".", " ").replace("_", " ").strip()
        if candidato:
            nome_resolvido = candidato.title()
    return aprovador_informado, nome_resolvido


def _enviar_docusign_para_solicitacao(sol):
    """
    Gera o PDF e envia ao DocuSign se a solicitação estiver paga e ainda sem envelope.
    Evita criar um segundo envelope quando já existe ID salvo.
    Retorna ('ok', None), ('skipped', motivo) ou ('error', mensagem).
    """
    if sol.envelope_id_docusign:
        return "skipped", "já existe envelope DocuSign"
    nome_solicitante, email_solicitante = _obter_dados_solicitante_para_assinatura(sol)
    if not email_solicitante:
        logger.warning(
            "DocuSign não enviado: solicitação #%s sem e-mail do solicitante.",
            sol.pk,
        )
        return "error", "E-mail do solicitante não encontrado"
    try:
        pdf_bytes = gerar_pdf(sol)
        email_gestor, nome_gestor = _obter_dados_gestor_para_assinatura(sol)
        resposta = enviar_documento_para_assinatura(
            pdf_bytes=pdf_bytes,
            email_solicitante=email_solicitante,
            nome_solicitante=nome_solicitante,
            email_gestor=email_gestor,
            nome_gestor=nome_gestor,
        )
        envelope_id = resposta.get("envelopeId")
        status_envelope = resposta.get("status", "sent")
        sol.envelope_id_docusign = envelope_id
        sol.status_docusign = status_envelope
        sol.save(update_fields=["envelope_id_docusign", "status_docusign"])
        logger.info(
            "DocuSign: solicitação #%s envelope=%s status=%s",
            sol.pk,
            envelope_id,
            status_envelope,
        )
        return "ok", None
    except Exception as e:
        logger.error("Erro ao enviar solicitação #%s ao DocuSign: %s", sol.pk, e)
        return "error", str(e)


def _pedir_assinaturas(sol, request):
    """
    Depois de pagar: guarda o documento e avisa quem assina, ou envia ao DocuSign.
    Retorna o mesmo que _enviar_docusign_para_solicitacao.
    """
    if not assinaturas.interna(sol):
        return _enviar_docusign_para_solicitacao(sol)
    try:
        assinaturas.preparar(sol)
        assinaturas.avisar(sol, request)
        return "ok", None
    except Exception:
        logger.exception("Erro ao pedir assinaturas da solicitação #%s", sol.pk)
        return "error", "não foi possível gerar o documento"


def _avisar_pagamento(request, resultado, inicio=""):
    """Mensagem única para quem acabou de marcar como paga."""
    tag, erro = resultado
    if tag == "error":
        messages.warning(
            request,
            f"{inicio}Solicitação marcada como paga, mas o pedido de assinatura falhou: {erro}.",
        )
    else:
        messages.success(
            request,
            f"{inicio}Solicitação marcada como paga. Quem precisa assinar foi avisado por e-mail.",
        )


def _processar_pagamentos_programados(request):
    """
    Verifica solicitações com data de pagamento programada que já passou
    e as marca como pagas automaticamente, pedindo as assinaturas.
    Usa cache para evitar processamento repetido em requisições consecutivas.
    """
    from datetime import date
    hoje = date.today()
    
    # Verificar cache para evitar processamento repetido (executar no máximo 1x por minuto)
    cache_key = "processar_pagamentos_programados"
    ultima_execucao = cache.get(cache_key)
    if ultima_execucao:
        # Já foi executado recentemente, pular
        return
    
    # Marcar que está processando (TTL de 60 segundos)
    cache.set(cache_key, True, 60)
    
    # Buscar solicitações com data programada que já passou e ainda não foram pagas
    # Incluir tanto STATUS_AGUARDANDO_PAGAMENTO quanto STATUS_PAGAMENTO_AGENDADO
    # Limitar a 10 por vez para não bloquear muito
    solicitacoes_para_processar = SolicitacaoReembolso.objects.filter(
        data_pagamento_programada__lte=hoje,
        pago=False,
        status_gestor_admin=SolicitacaoReembolso.STATUS_APROVADO
    ).filter(
        Q(status=SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO) | 
        Q(status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO)
    )[:10]  # Processar no máximo 10 por vez
    
    for sol in solicitacoes_para_processar:
        try:
            # Marcar como pago e limpar data programada
            sol.pago = True
            sol.pago_em = timezone.now()
            sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
            sol.data_pagamento_programada = None  # Limpar data programada após processar
            sol.save()
            
            tag, extra = _pedir_assinaturas(sol, request)
            if tag == "ok":
                logger.info(
                    "Pagamento programado processado automaticamente. Assinaturas pedidas na solicitação #%s.",
                    sol.pk,
                )
            elif tag == "error":
                logger.error(
                    "Erro ao pedir assinaturas no pagamento programado (solicitação #%s): %s",
                    sol.pk,
                    extra,
                )
        except Exception as e:
            logger.error(f"Erro ao processar pagamento programado (Solicitação #{sol.pk}): {e}")
