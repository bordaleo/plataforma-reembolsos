from django.shortcuts import render, redirect, get_object_or_404
from django.http import HttpResponse, JsonResponse
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth import get_user_model
from django.contrib.auth.views import PasswordResetConfirmView
from django.core.mail import send_mail, EmailMultiAlternatives
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.conf import settings
from django.urls import reverse
from django.contrib import messages
from django.utils import timezone
from django.utils.timezone import localtime
from django.utils.crypto import get_random_string
from django.db.models import Sum, Count, Q, Max
from django.db.models.functions import TruncMonth
from django.core.paginator import Paginator, EmptyPage, InvalidPage
from datetime import datetime, timedelta
import json
import html
import logging
import re
import time
import unicodedata
from urllib.parse import urlencode
from functools import wraps
from concurrent.futures import ThreadPoolExecutor, as_completed
from django.core.cache import cache
from django.views.decorators.csrf import ensure_csrf_cookie

# Configurar logger para debug
logger = logging.getLogger(__name__)

from .forms import (
    LoginForm,
    EsqueceuAcessoForm,
    CompletarCadastroForm,
    EditarPagamentoForm,
    EditarDadosAcessoForm,
    AdminEditarAcessoForm,
    AdminAlterarSenhaForm,
    TrocarSenhaForm,
)
from .models import PerfilSolicitante, RegraUsuario, SolicitacaoReembolso, ItemReembolso, CentroCusto, HistoricoReembolso, TipoDespesa, Programa
from .pdf_reembolso import gerar_pdf
from .docusign_integration import (
    enviar_documento_para_assinatura,
    baixar_pdf_assinado,
    consultar_status_envelope,
    criar_url_assinatura,
    reenviar_envelope_docusign,
)

User = get_user_model()


def _q_excluir_solicitacao_ja_concluida():
    """Evita o mesmo pedido em 'Em processo' e 'Concluídos' quando status/concluido divergem no banco."""
    return ~(Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True))


def medir_tempo(view_func):
    """Decorator para medir o tempo de execução de uma view."""
    def wrapper(request, *args, **kwargs):
        inicio = time.time()
        nome_view = view_func.__name__
        path = request.path
        
        try:
            response = view_func(request, *args, **kwargs)
            tempo_total = time.time() - inicio
            print(f"[TEMPO] {nome_view} | Path: {path} | Tempo: {tempo_total:.4f}s")
            return response
        except Exception as e:
            tempo_total = time.time() - inicio
            print(f"[TEMPO] {nome_view} | Path: {path} | Tempo: {tempo_total:.4f}s | ERRO: {str(e)}")
            raise
    return wrapper


def _is_gestor(user):
    """Usuário com regra Gestor Administrativo (Regras de usuários no Admin)."""
    return (
        user.is_authenticated
        and user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO).exists()
    )


def _is_gestor_simples(user):
    """Usuário com regra Gestor (não administrativo)."""
    return (
        user.is_authenticated
        and user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR).exists()
    )


def _is_gestor_ou_gestor_admin(user):
    """Usuário com regra Gestor ou Gestor Administrativo."""
    return _is_gestor_simples(user) or _is_gestor(user)


def _get_status_assinatura_docusign(solicitacao, use_cache=True):
    """
    Obtém o status da assinatura no DocuSign e informações sobre quem está aguardando.
    Retorna dict com informações do status ou None se não houver envelope.
    Usa cache para evitar consultas desnecessárias ao DocuSign.
    """
    if not solicitacao.envelope_id_docusign:
        return None
    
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
        # Se não tem envelope_id, retornar None
        if not sol.envelope_id_docusign:
            resultados[sol.pk] = None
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


def _processar_pagamentos_programados():
    """
    Verifica solicitações com data de pagamento programada que já passou
    e as marca como pagas automaticamente, enviando para DocuSign.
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
            
            tag, extra = _enviar_docusign_para_solicitacao(sol)
            if tag == "ok":
                logger.info(
                    "Pagamento programado processado automaticamente. Solicitação #%s enviada ao DocuSign.",
                    sol.pk,
                )
            elif tag == "error":
                logger.error(
                    "Erro DocuSign ao processar pagamento programado (solicitação #%s): %s",
                    sol.pk,
                    extra,
                )
        except Exception as e:
            logger.error(f"Erro ao processar pagamento programado (Solicitação #{sol.pk}): {e}")


def _formatar_acao_historico(acao):
    """Formata o nome da ação do histórico para exibição amigável."""
    acoes_formatadas = {
        "ALTERACAO_DATA_PAGAMENTO": "Alteração de Data de Pagamento",
        "PROGRAMACAO_PAGAMENTO": "Programação de Pagamento",
        "APROVACAO_GESTOR": "Aprovação pelo Gestor",
        "REJEICAO_GESTOR": "Rejeição pelo Gestor",
        "APROVACAO_GESTOR_ADMIN": "Aprovação pelo Gestor Administrativo",
        "REJEICAO_GESTOR_ADMIN": "Rejeição pelo Gestor Administrativo",
        "PAGAMENTO_REALIZADO": "Pagamento Realizado",
        "CONCLUSAO": "Conclusão",
    }
    return acoes_formatadas.get(acao, acao.replace("_", " ").title())


def _get_status_descritivo(solicitacao):
    """
    Retorna o status descritivo da solicitação baseado nos status_gestor e status_gestor_admin.
    Retorna: 'rascunho', 'aguardando_gestor', 'aguardando_gestor_admin', 'aguardando_pagamento', 'pagamento_agendado', 
             'pago_aguardando_assinaturas', 'rejeitado', 'concluido'
    """
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return 'rascunho'

    # Se foi concluído (verificar status ou campo concluido)
    if solicitacao.status == SolicitacaoReembolso.STATUS_CONCLUIDO or solicitacao.concluido:
        return 'concluido'
    
    # Se foi rejeitado pelo gestor, está rejeitado (mas pode ser editado)
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        return 'rejeitado_gestor'
    
    # Se foi rejeitado pelo gestor administrativo, está rejeitado (mas pode ser editado)
    if solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        return 'rejeitado_gestor_admin'
    
    # Se foi pago e está aguardando assinaturas
    if solicitacao.pago and solicitacao.envelope_id_docusign:
        # Verificar status do DocuSign
        status_docusign = solicitacao.status_docusign or ''
        if status_docusign.lower() in ['completed', 'signed']:
            # Quando todas as partes assinarem, está concluído automaticamente
            return 'concluido'
        else:
            return 'pago_aguardando_assinaturas'
    
    # Se tem pagamento agendado (status PAGAMENTO_AGENDADO)
    if solicitacao.status == SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO:
        return 'pagamento_agendado'
    
    # Se está aguardando pagamento (aprovado pelo gestor admin mas não pago e sem data programada)
    if solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO and not solicitacao.pago:
        return 'aguardando_pagamento'
    
    # Se foi aprovado pelo gestor, está aguardando gestor administrativo
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_APROVADO:
        return 'aguardando_gestor_admin'
    
    # Se ainda não foi processado pelo gestor, está aguardando gestor
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE:
        return 'aguardando_gestor'
    
    # Fallback
    return 'aguardando_gestor'


STATUS_ADMIN_CHOICES = [
    ("aguardando_gestor", "Aguardando aprovação de gestor"),
    ("aguardando_gestor_admin", "Aguardando aprovação de gestor administrativo"),
    ("aguardando_pagamento", "Aprovado - Aguardando pagamento"),
    ("pagamento_agendado", "Solicitação aprovada - Pagamento agendado"),
    ("pago_aguardando_assinaturas", "Pago - Aguardando assinaturas"),
    ("rejeitado_gestor", "Rejeitado pelo gestor"),
    ("rejeitado_gestor_admin", "Rejeitado pelo gestor administrativo"),
    ("concluido", "Concluído"),
]
STATUS_ADMIN_LABELS = dict(STATUS_ADMIN_CHOICES)


def _aplicar_status_admin(sol, status_alvo, usuario):
    """Ajusta os campos internos para o status descritivo escolhido pelo gestor administrativo."""
    if status_alvo not in STATUS_ADMIN_LABELS:
        return
    agora = timezone.now()
    S = SolicitacaoReembolso

    if status_alvo == "aguardando_gestor":
        sol.status = S.STATUS_PENDENTE
        sol.status_gestor = S.STATUS_PENDENTE
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
    elif status_alvo == "aguardando_gestor_admin":
        sol.status = S.STATUS_PENDENTE
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
    elif status_alvo == "aguardando_pagamento":
        sol.status = S.STATUS_AGUARDANDO_PAGAMENTO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = False
        sol.concluido = False
        sol.data_pagamento_programada = None
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "pagamento_agendado":
        sol.status = S.STATUS_PAGAMENTO_AGENDADO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "pago_aguardando_assinaturas":
        sol.status = S.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = True
        sol.concluido = False
        if not sol.pago_em:
            sol.pago_em = agora
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "rejeitado_gestor":
        sol.status = S.STATUS_REJEITADO
        sol.status_gestor = S.STATUS_REJEITADO
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
    elif status_alvo == "rejeitado_gestor_admin":
        sol.status = S.STATUS_REJEITADO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_REJEITADO
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "concluido":
        sol.status = S.STATUS_CONCLUIDO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.concluido = True
        if not sol.concluido_em:
            sol.concluido_em = agora
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario


def _enviar_email_aprovacao_gestor(solicitacao, aprovado=True):
    """Envia e-mail ao solicitante quando o gestor aprova ou rejeita."""
    try:
        solicitante_email = solicitacao.user.email
        if not solicitante_email:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Formatar data
        data_aprovacao = localtime(solicitacao.aprovado_em_gestor).strftime("%d/%m/%Y %H:%M") if solicitacao.aprovado_em_gestor else ""
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if aprovado:
            subject = "Solicitação de Reembolso Aprovada pelo Gestor - Plataforma de Reembolsos"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA PELO GESTOR\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da aprovação pelo gestor: {data_aprovacao}\n"
                f"{'-'*60}\n\n"
                f"A solicitação agora aguarda aprovação do gestor administrativo.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #27ae60; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #27ae60; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA PELO GESTOR
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px;"><strong>Data da aprovação pelo gestor:</strong></td><td style="padding: 8px;">{data_aprovacao}</td></tr>
                    </table>
                </div>
                <p>A solicitação agora aguarda aprovação do gestor administrativo.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        else:
            subject = "Solicitação de Reembolso Rejeitada pelo Gestor - Plataforma de Reembolsos"
            motivo = solicitacao.motivo_rejeicao_gestor or "Não informado"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da rejeição: {data_aprovacao}\n"
                f"Motivo da rejeição: {motivo}\n"
                f"{'-'*60}\n\n"
                f"Se tiver dúvidas sobre a rejeição, entre em contato com o gestor.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            motivo_escaped = html.escape(motivo)
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #e74c3c; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #e74c3c; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da rejeição:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{data_aprovacao}</td></tr>
                        <tr><td style="padding: 8px; vertical-align: top;"><strong>Motivo da rejeição:</strong></td><td style="padding: 8px; white-space: pre-wrap; word-wrap: break-word;">{motivo_escaped}</td></tr>
                    </table>
                </div>
                <p>Se tiver dúvidas sobre a rejeição, entre em contato com o gestor.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[solicitante_email],
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de aprovação/rejeição do gestor: {e}")


def _enviar_email_nova_solicitacao_gestor_admin(solicitacao, request=None):
    """Envia e-mail aos gestores administrativos quando uma solicitação é aprovada pelo gestor."""
    try:
        # Buscar todos os gestores administrativos
        gestores = User.objects.filter(
            regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        ).distinct()
        
        if not gestores.exists():
            return
        
        emails_gestores = []
        for gestor in gestores:
            if gestor.email:
                emails_gestores.append(gestor.email)
        
        if not emails_gestores:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        nome_solicitante_escaped = html.escape(nome_solicitante)
        email_solicitante_escaped = html.escape(solicitacao.user.email)
        centro_custo_escaped = html.escape(solicitacao.centro_custo)
        
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if request:
            aprovar_url = request.build_absolute_uri(reverse("intra:aprovar_reembolsos"))
        else:
            aprovar_url = "http://127.0.0.1:8000/aprovar-reembolsos/"
        
        subject = "Nova Solicitação de Reembolso Aprovada pelo Gestor - Aguardando Aprovação Administrativa"
        
        message = (
            f"Olá,\n\n"
            f"{'='*60}\n"
            f"SOLICITAÇÃO DE REEMBOLSO APROVADA PELO GESTOR - AGUARDANDO SUA APROVAÇÃO\n"
            f"{'='*60}\n\n"
            f"DETALHES DA SOLICITAÇÃO:\n"
            f"{'-'*60}\n"
            f"ID: {solicitacao.pk}\n"
            f"Solicitante: {nome_solicitante} ({solicitacao.user.email})\n"
            f"Valor total: {valor_formatado}\n"
            f"Centro de custo: {solicitacao.centro_custo}\n"
            f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
            f"Status: Aprovada pelo Gestor - Aguardando Aprovação Administrativa\n"
            f"{'-'*60}\n\n"
            f"Para visualizar e processar a solicitação, acesse:\n"
            f"{aprovar_url}\n\n"
            f"Atenciosamente,\n"
            f"Financeiro"
        )
        
        html_message = f"""
        <html>
        <head>
            <meta charset="UTF-8">
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50; margin: 0; padding: 0; background-color: #f5f7fa;">
            <div style="max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border: 1px solid #e1e8ed;">
                <div style="background-color: #1a252f; padding: 30px 20px; text-align: center;">
                    <h1 style="color: #ecf0f1; margin: 0; font-size: 24px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;">
                        Solicitação Aprovada pelo Gestor
                    </h1>
                    <p style="color: #bdc3c7; margin: 10px 0 0 0; font-size: 16px; font-weight: 500;">
                        Aguardando sua aprovação administrativa
                    </p>
                </div>
                
                <div style="background-color: #fff3cd; border-left: 5px solid #34495e; padding: 15px 20px; margin: 20px;">
                    <p style="margin: 0; color: #856404; font-weight: bold; font-size: 14px;">
                        Ação necessária: Esta solicitação foi aprovada pelo gestor e requer sua aprovação administrativa
                    </p>
                </div>
                
                <div style="padding: 0 20px 20px 20px;">
                    <h2 style="color: #34495e; border-bottom: 3px solid #34495e; padding-bottom: 10px; margin: 20px 0 15px 0; font-size: 18px; font-weight: 600;">
                        Detalhes da Solicitação
                    </h2>
                    <table style="width: 100%; border-collapse: collapse; background-color: #f5f7fa; border-radius: 4px; overflow: hidden; border: 1px solid #e1e8ed;">
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; width: 35%; border-bottom: 1px solid #e1e8ed;">ID da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 16px;">#{solicitacao.pk}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Solicitante:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{nome_solicitante_escaped}<br><span style="color: #7f8c8d; font-size: 13px;">{email_solicitante_escaped}</span></td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Valor Total:</td>
                            <td style="padding: 12px 15px; color: #27ae60; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 18px;">{valor_formatado}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Centro de Custo:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Data da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y às %H:%M')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e;">Status:</td>
                            <td style="padding: 12px 15px;">
                                <span style="background-color: #f39c12; color: #ffffff; padding: 5px 12px; border-radius: 4px; font-weight: 600; font-size: 13px; text-transform: uppercase;">
                                    Aprovada pelo Gestor
                                </span>
                            </td>
                        </tr>
                    </table>
                    
                    <div style="text-align: center; margin: 30px 0;">
                        <!--[if mso]>
                        <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{aprovar_url}" style="height:48px;v-text-anchor:middle;width:520px;" arcsize="8%" strokecolor="#1a252f" fillcolor="#1a252f">
                            <w:anchorlock/>
                            <center style="color:#ffffff; font-family:Segoe UI, Arial, sans-serif; font-size:16px; font-weight:600;">
                                Clique aqui para Visualizar e Processar Solicitação
                            </center>
                        </v:roundrect>
                        <![endif]-->
                        <!--[if !mso]><!-- -->
                        <a href="{aprovar_url}" style="display:inline-block; background-color:#1a252f; color:#ffffff; text-decoration:none; padding:15px 40px; border-radius:6px; font-weight:600; font-size:16px;">
                            Clique aqui para Visualizar e Processar Solicitação
                        </a>
                        <!--<![endif]-->
                    </div>
                </div>
                
                <div style="background-color: #f5f7fa; padding: 20px; text-align: center; border-top: 1px solid #e1e8ed;">
                    <p style="margin: 0; color: #7f8c8d; font-size: 13px;">
                        Este é um e-mail automático. Por favor, não responda.<br>
                        <strong style="color: #34495e;">Financeiro</strong>
                    </p>
                </div>
            </div>
        </body>
        </html>
        """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=emails_gestores,
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de nova solicitação aprovada pelo gestor: {e}")


def _enviar_email_aprovacao_final(solicitacao, aprovado=True):
    """Envia e-mail ao solicitante e ao gestor quando o gestor administrativo aprova ou rejeita."""
    try:
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Formatar data
        data_aprovacao = localtime(solicitacao.aprovado_em_gestor_admin).strftime("%d/%m/%Y %H:%M") if solicitacao.aprovado_em_gestor_admin else ""
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        # Lista de destinatários: solicitante e gestor (se houver)
        destinatarios = []
        if solicitacao.user.email:
            destinatarios.append(solicitacao.user.email)
        
        # Incluir aprovador informado na solicitação, quando houver.
        email_aprovador, _ = _obter_dados_gestor_para_assinatura(solicitacao)
        if email_aprovador and email_aprovador not in destinatarios:
            destinatarios.append(email_aprovador)
        
        if not destinatarios:
            return
        
        if aprovado:
            subject = "Solicitação de Reembolso Aprovada - Plataforma de Reembolsos"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da aprovação final: {data_aprovacao}\n"
                f"{'-'*60}\n\n"
                f"O reembolso será processado conforme os procedimentos internos.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #27ae60; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #27ae60; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px;"><strong>Data da aprovação final:</strong></td><td style="padding: 8px;">{data_aprovacao}</td></tr>
                    </table>
                </div>
                <p>O reembolso será processado conforme os procedimentos internos.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        else:
            subject = "Solicitação de Reembolso Rejeitada pelo Gestor Administrativo - Plataforma de Reembolsos"
            motivo = solicitacao.motivo_rejeicao_gestor_admin or "Não informado"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR ADMINISTRATIVO\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da rejeição: {data_aprovacao}\n"
                f"Motivo da rejeição: {motivo}\n"
                f"{'-'*60}\n\n"
                f"Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            motivo_escaped = html.escape(motivo)
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #e74c3c; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #e74c3c; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR ADMINISTRATIVO
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da rejeição:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{data_aprovacao}</td></tr>
                        <tr><td style="padding: 8px; vertical-align: top;"><strong>Motivo da rejeição:</strong></td><td style="padding: 8px; white-space: pre-wrap; word-wrap: break-word;">{motivo_escaped}</td></tr>
                    </table>
                </div>
                <p>Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=destinatarios,
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de aprovação/rejeição final: {e}")


def _enviar_email_aprovacao_rejeicao(solicitacao, aprovado=True):
    """Envia e-mail ao solicitante quando a solicitação é aprovada ou rejeitada."""
    try:
        solicitante_email = solicitacao.user.email
        if not solicitante_email:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Formatar data
        data_aprovacao = localtime(solicitacao.aprovado_em).strftime("%d/%m/%Y %H:%M") if solicitacao.aprovado_em else ""
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if aprovado:
            subject = "Solicitação de Reembolso Aprovada - Plataforma de Reembolsos"
            # Versão texto plano
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da aprovação: {data_aprovacao}\n"
                f"{'-'*60}\n\n"
                f"O reembolso será processado conforme os procedimentos internos.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            # Escapar caracteres especiais para HTML
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            # Versão HTML com cores do site e verde para aprovação
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #27ae60; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #27ae60; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px;"><strong>Data da aprovação:</strong></td><td style="padding: 8px;">{data_aprovacao}</td></tr>
                    </table>
                </div>
                <p>O reembolso será processado conforme os procedimentos internos.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        else:
            subject = "Solicitação de Reembolso Rejeitada - Plataforma de Reembolsos"
            motivo = solicitacao.motivo_rejeicao or "Não informado"
            # Versão texto plano
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da rejeição: {data_aprovacao}\n"
                f"Motivo da rejeição: {motivo}\n"
                f"{'-'*60}\n\n"
                f"Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            # Escapar caracteres especiais para HTML
            motivo_escaped = html.escape(motivo)
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            # Versão HTML com cores do site e vermelho para rejeição
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #e74c3c; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #e74c3c; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da rejeição:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{data_aprovacao}</td></tr>
                        <tr><td style="padding: 8px; vertical-align: top;"><strong>Motivo da rejeição:</strong></td><td style="padding: 8px; white-space: pre-wrap; word-wrap: break-word;">{motivo_escaped}</td></tr>
                    </table>
                </div>
                <p>Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        
        # Enviar e-mail com versão HTML e texto plano
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[solicitante_email],
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        # Log do erro sem interromper o fluxo
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Erro ao enviar e-mail de aprovação/rejeição: {e}")


def _enviar_email_nova_solicitacao_gestor(solicitacao, request=None, email_gestor=None):
    """Envia e-mail ao gestor quando uma nova solicitação é criada pelo seu solicitante."""
    try:
        if not email_gestor:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        nome_solicitante_escaped = html.escape(nome_solicitante)
        email_solicitante_escaped = html.escape(solicitacao.user.email)
        centro_custo_escaped = html.escape(solicitacao.centro_custo)
        
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if request:
            aprovar_url = request.build_absolute_uri(reverse("intra:aprovar_reembolsos"))
        else:
            aprovar_url = "http://127.0.0.1:8000/aprovar-reembolsos/"
        
        subject = "Nova Solicitação de Reembolso Aguardando sua Aprovação - Plataforma de Reembolsos"
        
        message = (
            f"Olá,\n\n"
            f"{'='*60}\n"
            f"NOVA SOLICITAÇÃO DE REEMBOLSO AGUARDANDO SUA APROVAÇÃO\n"
            f"{'='*60}\n\n"
            f"DETALHES DA SOLICITAÇÃO:\n"
            f"{'-'*60}\n"
            f"ID: {solicitacao.pk}\n"
            f"Solicitante: {nome_solicitante} ({solicitacao.user.email})\n"
            f"Valor total: {valor_formatado}\n"
            f"Centro de custo: {solicitacao.centro_custo}\n"
            f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
            f"Status: Pendente - Aguardando sua aprovação\n"
            f"{'-'*60}\n\n"
            f"Para visualizar e processar a solicitação, acesse:\n"
            f"{aprovar_url}\n\n"
            f"Atenciosamente,\n"
            f"Financeiro"
        )
        
        html_message = f"""
        <html>
        <head>
            <meta charset="UTF-8">
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50; margin: 0; padding: 0; background-color: #f5f7fa;">
            <div style="max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border: 1px solid #e1e8ed;">
                <div style="background-color: #1a252f; padding: 30px 20px; text-align: center;">
                    <h1 style="color: #ecf0f1; margin: 0; font-size: 24px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;">
                        Nova Solicitação de Reembolso
                    </h1>
                    <p style="color: #bdc3c7; margin: 10px 0 0 0; font-size: 16px; font-weight: 500;">
                        Aguardando sua aprovação
                    </p>
                </div>
                
                <div style="background-color: #fff3cd; border-left: 5px solid #34495e; padding: 15px 20px; margin: 20px;">
                    <p style="margin: 0; color: #856404; font-weight: bold; font-size: 14px;">
                        Ação necessária: Esta solicitação requer sua atenção
                    </p>
                </div>
                
                <div style="padding: 0 20px 20px 20px;">
                    <h2 style="color: #34495e; border-bottom: 3px solid #34495e; padding-bottom: 10px; margin: 20px 0 15px 0; font-size: 18px; font-weight: 600;">
                        Detalhes da Solicitação
                    </h2>
                    <table style="width: 100%; border-collapse: collapse; background-color: #f5f7fa; border-radius: 4px; overflow: hidden; border: 1px solid #e1e8ed;">
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; width: 35%; border-bottom: 1px solid #e1e8ed;">ID da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 16px;">#{solicitacao.pk}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Solicitante:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{nome_solicitante_escaped}<br><span style="color: #7f8c8d; font-size: 13px;">{email_solicitante_escaped}</span></td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Valor Total:</td>
                            <td style="padding: 12px 15px; color: #27ae60; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 18px;">{valor_formatado}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Centro de Custo:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Data da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y às %H:%M')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e;">Status:</td>
                            <td style="padding: 12px 15px;">
                                <span style="background-color: #f39c12; color: #ffffff; padding: 5px 12px; border-radius: 4px; font-weight: 600; font-size: 13px; text-transform: uppercase;">
                                    Pendente
                                </span>
                            </td>
                        </tr>
                    </table>
                    
                    <div style="text-align: center; margin: 30px 0;">
                        <!--[if mso]>
                        <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{aprovar_url}" style="height:48px;v-text-anchor:middle;width:520px;" arcsize="8%" strokecolor="#1a252f" fillcolor="#1a252f">
                            <w:anchorlock/>
                            <center style="color:#ffffff; font-family:Segoe UI, Arial, sans-serif; font-size:16px; font-weight:600;">
                                Clique aqui para Visualizar e Processar Solicitação
                            </center>
                        </v:roundrect>
                        <![endif]-->
                        <!--[if !mso]><!-- -->
                        <a href="{aprovar_url}" style="display:inline-block; background-color:#1a252f; color:#ffffff; text-decoration:none; padding:15px 40px; border-radius:6px; font-weight:600; font-size:16px;">
                            Clique aqui para Visualizar e Processar Solicitação
                        </a>
                        <!--<![endif]-->
                    </div>
                </div>
                
                <div style="background-color: #f5f7fa; padding: 20px; text-align: center; border-top: 1px solid #e1e8ed;">
                    <p style="margin: 0; color: #7f8c8d; font-size: 13px;">
                        Este é um e-mail automático. Por favor, não responda.<br>
                        <strong style="color: #34495e;">Financeiro</strong>
                    </p>
                </div>
            </div>
        </body>
        </html>
        """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email_gestor],
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de nova solicitação ao gestor: {e}")


def _enviar_email_nova_solicitacao(solicitacao, request=None):
    """Envia e-mail aos gestores administrativos quando uma nova solicitação é criada (legado - mantido para compatibilidade)."""
    try:
        # Buscar todos os gestores administrativos
        gestores = User.objects.filter(
            regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        ).distinct()
        
        if not gestores.exists():
            return
        
        # Coletar e-mails dos gestores
        emails_gestores = []
        for gestor in gestores:
            if gestor.email:
                emails_gestores.append(gestor.email)
        
        if not emails_gestores:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Escapar caracteres especiais para HTML
        nome_solicitante_escaped = html.escape(nome_solicitante)
        email_solicitante_escaped = html.escape(solicitacao.user.email)
        centro_custo_escaped = html.escape(solicitacao.centro_custo)
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        # URL para aprovação
        if request:
            aprovar_url = request.build_absolute_uri(reverse("intra:aprovar_reembolsos"))
        else:
            aprovar_url = "http://127.0.0.1:8000/aprovar-reembolsos/"
        
        subject = "Nova Solicitação de Reembolso Aguardando Aprovação - Plataforma de Reembolsos"
        
        # Versão texto plano
        message = (
            f"Olá,\n\n"
            f"{'='*60}\n"
            f"NOVA SOLICITAÇÃO DE REEMBOLSO AGUARDANDO APROVAÇÃO\n"
            f"{'='*60}\n\n"
            f"DETALHES DA SOLICITAÇÃO:\n"
            f"{'-'*60}\n"
            f"ID: {solicitacao.pk}\n"
            f"Solicitante: {nome_solicitante} ({solicitacao.user.email})\n"
            f"Valor total: {valor_formatado}\n"
            f"Centro de custo: {solicitacao.centro_custo}\n"
            f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
            f"Status: Pendente\n"
            f"{'-'*60}\n\n"
            f"Para visualizar e processar a solicitação, acesse:\n"
            f"{aprovar_url}\n\n"
            f"Atenciosamente,\n"
            f"Financeiro"
        )
        
        # Versão HTML com destaque profissional
        html_message = f"""
        <html>
        <head>
            <meta charset="UTF-8">
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50; margin: 0; padding: 0; background-color: #f5f7fa;">
            <div style="max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border: 1px solid #e1e8ed;">
                <!-- Header com destaque -->
                <div style="background-color: #1a252f; padding: 30px 20px; text-align: center;">
                    <h1 style="color: #ecf0f1; margin: 0; font-size: 24px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;">
                        Nova Solicitação de Reembolso
                    </h1>
                    <p style="color: #bdc3c7; margin: 10px 0 0 0; font-size: 16px; font-weight: 500;">
                        Aguardando sua aprovação
                    </p>
                </div>
                
                <!-- Badge de urgência -->
                <div style="background-color: #fff3cd; border-left: 5px solid #34495e; padding: 15px 20px; margin: 20px;">
                    <p style="margin: 0; color: #856404; font-weight: bold; font-size: 14px;">
                        Ação necessária: Esta solicitação requer sua atenção
                    </p>
                </div>
                
                <!-- Detalhes da solicitação -->
                <div style="padding: 0 20px 20px 20px;">
                    <h2 style="color: #34495e; border-bottom: 3px solid #34495e; padding-bottom: 10px; margin: 20px 0 15px 0; font-size: 18px; font-weight: 600;">
                        Detalhes da Solicitação
                    </h2>
                    <table style="width: 100%; border-collapse: collapse; background-color: #f5f7fa; border-radius: 4px; overflow: hidden; border: 1px solid #e1e8ed;">
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; width: 35%; border-bottom: 1px solid #e1e8ed;">ID da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 16px;">#{solicitacao.pk}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Solicitante:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{nome_solicitante_escaped}<br><span style="color: #7f8c8d; font-size: 13px;">{email_solicitante_escaped}</span></td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Valor Total:</td>
                            <td style="padding: 12px 15px; color: #27ae60; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 18px;">{valor_formatado}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Centro de Custo:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Data da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y às %H:%M')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e;">Status:</td>
                            <td style="padding: 12px 15px;">
                                <span style="background-color: #f39c12; color: #ffffff; padding: 5px 12px; border-radius: 4px; font-weight: 600; font-size: 13px; text-transform: uppercase;">
                                    Pendente
                                </span>
                            </td>
                        </tr>
                    </table>
                    
                    <!-- Botão de ação -->
                    <div style="text-align: center; margin: 30px 0;">
                        <!--[if mso]>
                        <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{aprovar_url}" style="height:48px;v-text-anchor:middle;width:520px;" arcsize="8%" strokecolor="#1a252f" fillcolor="#1a252f">
                            <w:anchorlock/>
                            <center style="color:#ffffff; font-family:Segoe UI, Arial, sans-serif; font-size:16px; font-weight:600;">
                                Clique aqui para Visualizar e Processar Solicitação
                            </center>
                        </v:roundrect>
                        <![endif]-->
                        <!--[if !mso]><!-- -->
                        <a href="{aprovar_url}" style="display:inline-block; background-color:#1a252f; color:#ffffff; text-decoration:none; padding:15px 40px; border-radius:6px; font-weight:600; font-size:16px;">
                            Clique aqui para Visualizar e Processar Solicitação
                        </a>
                        <!--<![endif]-->
                    </div>
                    
                    <p style="color: #7f8c8d; font-size: 13px; text-align: center; margin-top: 20px;">
                        Ou copie e cole este link no seu navegador:<br>
                        <a href="{aprovar_url}" style="color: #34495e; word-break: break-all; text-decoration: underline;">{aprovar_url}</a>
                    </p>
                </div>
                
                <!-- Footer -->
                <div style="background-color: #f5f7fa; padding: 20px; text-align: center; border-top: 1px solid #e1e8ed;">
                    <p style="margin: 0; color: #7f8c8d; font-size: 13px;">
                        Este é um e-mail automático. Por favor, não responda.<br>
                        <strong style="color: #34495e;">Financeiro</strong>
                    </p>
                </div>
            </div>
        </body>
        </html>
        """
        
        # Enviar e-mail com versão HTML e texto plano
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=emails_gestores,
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        # Log do erro sem interromper o fluxo
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Erro ao enviar e-mail de nova solicitação: {e}")

# Dados mockados para o formulário de reembolso
CENTROS_CUSTO = [
    ("CC001", "Administrativo"),
    ("CC002", "Comercial"),
    ("CC003", "Marketing"),
    ("CC004", "TI / Tecnologia"),
    ("CC005", "Operações"),
]

CODIGOS_DESPESA = [
    ("DESP001", "Despesas Gerais"),
    ("DESP002", "Viagens"),
    ("DESP003", "Alimentação"),
    ("DESP004", "Transporte"),
    ("DESP005", "Materiais de Escritório"),
]

TIPOS_DESPESA = [
    ("DESLOCAMENTO", "Deslocamento"),
    ("LOCOMACAO", "Locomoção"),
    ("PEDAGIO", "Pedágio"),
    ("ESTACIONAMENTO", "Estacionamento"),
    ("REFEICAO", "Refeição"),
    ("PASSAGENS", "Passagens de Ônibus"),
    ("OUTROS_MATERIAIS", "Outros"),
]


def _tipos_despesa_choices(ativos_apenas=True):
    try:
        qs = TipoDespesa.objects.all()
        if ativos_apenas:
            qs = qs.filter(ativo=True)
        choices = [(t.codigo, t.nome) for t in qs.order_by("ordem", "nome")]
        if choices:
            return choices
    except Exception:
        pass
    return list(TIPOS_DESPESA)


def _tipos_despesa_labels():
    return dict(_tipos_despesa_choices(ativos_apenas=False))


def _tipos_despesa_flags():
    flags = {
        "DESLOCAMENTO": {"exige_km": True, "anexo_opcional": False},
        "PASSAGENS": {"exige_km": False, "anexo_opcional": True},
    }
    try:
        for t in TipoDespesa.objects.all():
            flags[t.codigo] = {
                "exige_km": bool(t.exige_km),
                "anexo_opcional": bool(t.anexo_opcional),
            }
    except Exception:
        pass
    return flags


def _tipo_exige_km(codigo):
    codigo_norm = (codigo or "").strip().upper()
    flags = _tipos_despesa_flags().get(codigo_norm)
    if flags is not None:
        return bool(flags.get("exige_km"))
    return codigo_norm == "DESLOCAMENTO"


def _tipo_anexo_opcional(codigo):
    codigo_norm = (codigo or "").strip().upper()
    flags = _tipos_despesa_flags().get(codigo_norm)
    if flags is not None:
        return bool(flags.get("anexo_opcional"))
    return codigo_norm == "PASSAGENS"


def _contexto_tipos_despesa(incluir_codigos=None):
    choices = list(_tipos_despesa_choices(ativos_apenas=True))
    existentes = {c[0] for c in choices}
    labels = _tipos_despesa_labels()
    for codigo in incluir_codigos or []:
        codigo = (codigo or "").strip()
        if codigo and codigo not in existentes:
            choices.append((codigo, labels.get(codigo, codigo)))
            existentes.add(codigo)
    return {
        "tipos_despesa": choices,
        "tipos_despesa_json": json.dumps(choices),
        "tipos_despesa_flags_json": json.dumps(_tipos_despesa_flags()),
    }


def _slug_codigo_tipo_despesa(nome, pk=None):
    nfkd = unicodedata.normalize("NFKD", nome or "")
    ascii_txt = nfkd.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_txt).strip("_").upper()[:30]
    if not slug:
        slug = "TIPO"
    base = slug
    n = 2
    while True:
        qs = TipoDespesa.objects.filter(codigo=slug)
        if pk:
            qs = qs.exclude(pk=pk)
        if not qs.exists():
            return slug
        suffix = f"_{n}"
        slug = (base[: 30 - len(suffix)] + suffix)
        n += 1


FATOR_REEMBOLSO_KM = 1.10


def login_view(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = LoginForm(request.POST or None)
    if form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        password = form.cleaned_data["password"]
        user = authenticate(request, email=email, password=password)
        if user is not None:
            login(request, user)
            next_url = request.GET.get("next") or settings.LOGIN_REDIRECT_URL
            return redirect(next_url)
        messages.error(request, "E-mail ou senha incorretos.")
    return render(request, "intra/login.html", {"form": form})


def logout_view(request):
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


def _gerar_senha():
    """Senha aleatória legível (12 caracteres, sem ambíguos 0/O, 1/l)."""
    return get_random_string(12, "abcdefghjkmnpqrstuvwxyz23456789ABCDEFGHJKMNPQRSTUVWXYZ")


def esqueceu_acesso_view(request):
    form = EsqueceuAcessoForm(request.POST or None)
    enviado = False
    if form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        nova_senha = _gerar_senha()
        login_url = request.build_absolute_uri(reverse("intra:login"))

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            user = None

        if user and _is_gestor(user):
            messages.info(
                request,
                "Para usuários Gestor Administrativo, a senha é definida exclusivamente no painel administrativo. Entre em contato com o administrador.",
            )
        elif user is None:
            # Primeiro acesso: cria usuário e envia senha
            username = email[:150] if len(email) > 150 else email
            user = User.objects.create_user(
                username=username,
                email=email,
                password=nova_senha,
            )
            PerfilSolicitante.objects.get_or_create(user=user)
            send_mail(
                subject="Acesso à Plataforma de Reembolsos - Senha de acesso",
                message=(
                    f"Olá,\n\n"
                    f"Seu acesso à Plataforma de Reembolsos foi criado.\n\n"
                    f"E-mail: {email}\n"
                    f"Senha: {nova_senha}\n\n"
                    f"Faça login em: {login_url}\n\n"
                    f"Recomendamos alterar sua senha após o primeiro acesso."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
                fail_silently=False,
            )
            enviado = True
        else:
            # Usuário já existe: altera senha e envia a nova
            user.set_password(nova_senha)
            user.save(update_fields=["password"])
            send_mail(
                subject="Plataforma de Reembolsos - Nova senha de acesso",
                message=(
                    f"Olá,\n\n"
                    f"Você já estava cadastrado na Plataforma de Reembolsos. "
                    f"Sua senha foi alterada conforme solicitado.\n\n"
                    f"E-mail: {email}\n"
                    f"Nova senha: {nova_senha}\n\n"
                    f"Faça login em: {login_url}\n\n"
                    f"Se não foi você quem solicitou, entre em contato com o suporte."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
                fail_silently=False,
            )
            enviado = True

    return render(
        request,
        "intra/esqueceu_acesso.html",
        {"form": form, "enviado": enviado},
    )


class RedefinirSenhaConfirmView(PasswordResetConfirmView):
    template_name = "intra/redefinir_senha_confirm.html"
    success_url = "/login/"
    post_reset_login = False

    def form_valid(self, form):
        result = super().form_valid(form)
        messages.success(self.request, "Senha redefinida. Faça login com sua nova senha.")
        return result


@login_required
def buscar_gestores_json(request):
    """Retorna lista de gestores para autocomplete."""
    query = request.GET.get("q", "").strip()
    
    # Busca usuários com papel de Gestor (aprovador do primeiro nível).
    gestores_query = User.objects.filter(
        regras_usuario__role=RegraUsuario.ROLE_GESTOR
    )
    
    if len(query) >= 2:
        # Filtra por nome ou email se houver query
        gestores_query = gestores_query.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(email__icontains=query)
        )
    
    gestores = gestores_query.distinct()[:20]  # Aumentado para 20 quando vazio
    
    resultados = []
    for gestor in gestores:
        # Montar nome completo
        partes_nome = []
        if gestor.first_name:
            partes_nome.append(gestor.first_name.strip())
        if gestor.last_name:
            partes_nome.append(gestor.last_name.strip())
        nome_completo = " ".join(partes_nome).strip()
        
        # Se não tiver nome, usar email
        if not nome_completo:
            nome_completo = gestor.email
        
        resultados.append({
            "id": gestor.id,
            "nome": nome_completo,
            "email": gestor.email,
            "display": f"{nome_completo} ({gestor.email})"
        })
    
    return JsonResponse({"gestores": resultados})


@login_required
def completar_cadastro_view(request):
    """Primeiro acesso: obriga preenchimento de nome e dados de pagamento."""
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
    form = CompletarCadastroForm(request.POST or None, instance=perfil)
    if form.is_valid():
        form.save()

        # Normaliza roles legadas após o primeiro cadastro.
        # Mantém Gestor Administrativo quando existir; caso contrário, garante Gestor.
        allowed_roles = {
            RegraUsuario.ROLE_GESTOR,
            RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
        }
        request.user.regras_usuario.exclude(role__in=allowed_roles).delete()
        if not request.user.regras_usuario.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO).exists():
            RegraUsuario.objects.get_or_create(user=request.user, role=RegraUsuario.ROLE_GESTOR)

        messages.success(request, "Cadastro concluído. Você já pode usar a Plataforma de Reembolsos.")
        next_url = request.POST.get("next") or request.GET.get("next") or reverse("intra:home")
        return redirect(next_url)
    return render(request, "intra/completar_cadastro.html", {"form": form})


@login_required
def home(request):
    """Página inicial com sidebar."""
    return render(request, "intra/home.html")


@login_required
@medir_tempo
def meu_perfil(request):
    """Visualização e edição das informações do perfil do usuário."""
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
    
    # Processar formulário de trocar senha
    senha_form = TrocarSenhaForm(user=request.user, data=request.POST if 'trocar_senha' in request.POST else None)
    if 'trocar_senha' in request.POST:
        if senha_form.is_valid():
            request.user.set_password(senha_form.cleaned_data['nova_senha'])
            request.user.save()
            messages.success(request, "Senha alterada com sucesso!")
            return redirect("intra:meu_perfil")
        else:
            # Capturar erros específicos do formulário
            error_messages = []
            for field, errors in senha_form.errors.items():
                for error in errors:
                    error_messages.append(str(error))
            
            # Se houver erros de campo específicos, usar o primeiro
            if error_messages:
                messages.error(request, error_messages[0])
            else:
                messages.error(request, "Erro ao alterar senha. Verifique os campos e tente novamente.")
    

    # Processar formulário de editar dados de acesso (tipo PF/PJ)
    acesso_form = EditarDadosAcessoForm(
        request.POST if request.method == 'POST' and 'editar_acesso' in request.POST else None,
        instance=perfil,
    )
    if request.method == 'POST' and 'editar_acesso' in request.POST:
        if acesso_form.is_valid():
            acesso_form.save()
            messages.success(request, "Dados de acesso atualizados com sucesso!")
            return redirect("intra:meu_perfil")
    else:
        acesso_form = EditarDadosAcessoForm(instance=perfil)
    
    # Processar formulário de editar pagamento
    if request.method == 'POST' and 'editar_pagamento' in request.POST:
        form = EditarPagamentoForm(request.POST, instance=perfil)
        if form.is_valid():
            # Salvar uma cópia dos valores originais antes de salvar
            original_values = {}
            fields_to_check = [
                'forma_pagamento', 'chave_pix', 'banco_pix', 'cpf_pix',
                'banco', 'agencia', 'conta_tipo', 'conta_numero', 'cpf_transferencia'
            ]
            
            # Obter valores originais do perfil
            perfil.refresh_from_db()
            for field in fields_to_check:
                value = getattr(perfil, field, None)
                original_values[field] = str(value).strip() if value else ''
            
            # Obter valores do formulário após clean (que já processa os campos hidden)
            cleaned_data = form.cleaned_data
            new_values = {}
            for field in fields_to_check:
                value = cleaned_data.get(field)
                new_values[field] = str(value).strip() if value else ''
            
            # Comparar valores antes de salvar
            has_changes = False
            for field in fields_to_check:
                old_value = original_values.get(field, '')
                new_value = new_values.get(field, '')
                
                if old_value != new_value:
                    has_changes = True
                    break
            
            # Sempre salvar o formulário (o método save() já limpa os campos corretamente)
            form.save()
            
            if has_changes:
                messages.success(request, "Dados de pagamento atualizados com sucesso!")
            else:
                messages.info(request, "Nenhuma alteração foi detectada nos dados de pagamento.")
            return redirect("intra:meu_perfil")
        else:
            # Não redirecionar quando houver erros - manter em modo de edição
            # Os erros serão exibidos inline nos campos do formulário
            pass
    else:
        form = EditarPagamentoForm(instance=perfil)
    
    # Se não foi POST de trocar senha, criar formulário vazio
    if 'trocar_senha' not in request.POST:
        senha_form = TrocarSenhaForm(user=request.user)
    
    return render(request, "intra/meu_perfil.html", {
        "perfil": perfil,
        "form": form,
        "acesso_form": acesso_form,
        "senha_form": senha_form
    })



@login_required
def gestao_cadastros(request):
    """Lista todos os cadastros para o gestor administrativo gerenciar."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    q = (request.GET.get("q") or "").strip()
    tipo = (request.GET.get("tipo") or "").strip()

    usuarios = (
        User.objects.select_related("perfil_solicitante")
        .prefetch_related("regras_usuario")
        .order_by("email")
    )

    if q:
        usuarios = usuarios.filter(
            Q(email__icontains=q)
            | Q(perfil_solicitante__nome_solicitante__icontains=q)
            | Q(perfil_solicitante__cnpj__icontains=q)
        )

    if tipo == "PJ":
        usuarios = usuarios.filter(perfil_solicitante__tipo_pessoa="PJ")
    elif tipo == "PF":
        usuarios = usuarios.filter(
            Q(perfil_solicitante__tipo_pessoa="PF")
            | Q(perfil_solicitante__tipo_pessoa="")
            | Q(perfil_solicitante__isnull=True)
        )

    page_number = request.GET.get("page", 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1

    paginator = Paginator(usuarios, 20)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)

    return render(request, "intra/gestao_cadastros.html", {
        "page_obj": page_obj,
        "q": q,
        "tipo": tipo,
        "total": paginator.count,
    })


@login_required
def gestao_cadastro_editar(request, user_id):
    """Permite ao gestor administrativo editar o perfil completo de um usuário."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    usuario = get_object_or_404(User, pk=user_id)
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=usuario)

    # Cadastros antigos sem tipo são tratados como Pessoa Física
    if not (perfil.tipo_pessoa or "").strip():
        perfil.tipo_pessoa = "PF"
        perfil.save(update_fields=["tipo_pessoa"])

    # Alterar senha (admin)
    if request.method == "POST" and "alterar_senha" in request.POST:
        senha_form = AdminAlterarSenhaForm(user=usuario, data=request.POST)
        if senha_form.is_valid():
            usuario.set_password(senha_form.cleaned_data["nova_senha"])
            usuario.save()
            messages.success(request, "Senha alterada com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in senha_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        senha_form = AdminAlterarSenhaForm(user=usuario)

    # Editar dados de acesso (e-mail, tipo, nome/CNPJ)
    if request.method == "POST" and "editar_acesso" in request.POST:
        acesso_form = AdminEditarAcessoForm(request.POST, instance=perfil, usuario=usuario)
        if acesso_form.is_valid():
            acesso_form.save()
            messages.success(request, "Dados de acesso atualizados com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in acesso_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        acesso_form = AdminEditarAcessoForm(instance=perfil, usuario=usuario)

    # Editar pagamento
    if request.method == "POST" and "editar_pagamento" in request.POST:
        form = EditarPagamentoForm(request.POST, instance=perfil)
        if form.is_valid():
            form.save()
            messages.success(request, "Dados de pagamento atualizados com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        form = EditarPagamentoForm(instance=perfil)

    # Solicitações do usuário (em processo, rejeitadas, concluídas)
    solicitacoes = list(
        SolicitacaoReembolso.objects.filter(user=usuario)
        .prefetch_related("itens")
        .order_by("-criado_em")
    )
    solicitacoes_em_processo = []
    solicitacoes_rejeitadas = []
    solicitacoes_concluidas = []

    for sol in solicitacoes:
        sol.criado_em_brasilia = localtime(sol.criado_em)
        sol.status_descritivo = _get_status_descritivo(sol)
        status = sol.status_descritivo
        if status in ("rejeitado_gestor", "rejeitado_gestor_admin"):
            solicitacoes_rejeitadas.append(sol)
        elif status == "concluido":
            solicitacoes_concluidas.append(sol)
        elif status != "rascunho":
            solicitacoes_em_processo.append(sol)

    return render(request, "intra/gestao_cadastro_editar.html", {
        "usuario": usuario,
        "perfil": perfil,
        "acesso_form": acesso_form,
        "form": form,
        "senha_form": senha_form,
        "solicitacoes_em_processo": solicitacoes_em_processo,
        "solicitacoes_rejeitadas": solicitacoes_rejeitadas,
        "solicitacoes_concluidas": solicitacoes_concluidas,
    })



@login_required
def meus_reembolsos(request):
    """Lista de solicitações de reembolso do usuário."""
    # Otimizar query com prefetch_related para itens
    solicitacoes = SolicitacaoReembolso.objects.filter(user=request.user).prefetch_related('itens').order_by('-criado_em')
    
    # Paginação - 10 por página
    page_number = request.GET.get('page', 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    
    paginator = Paginator(solicitacoes, 10)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)
    
    # Converter para lista para processar em paralelo apenas os itens da página atual
    solicitacoes_list = list(page_obj)
    
    # Consultar status DocuSign em paralelo apenas para solicitações aprovadas pelo gestor admin
    solicitacoes_para_docusign = [
        sol for sol in solicitacoes_list 
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
    ]
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        solicitacoes_para_docusign,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Converter datas para timezone de Brasília e coletar códigos de despesa dos itens
    # Os objetos em solicitacoes_list são os mesmos do page_obj, então as modificações serão refletidas
    for sol in solicitacoes_list:
        sol.criado_em_brasilia = localtime(sol.criado_em)
        # Coletar códigos de despesa únicos dos itens (já está em cache do prefetch_related)
        codigos_despesa = []
        for item in sol.itens.all():
            if item.cod_despesa and item.cod_despesa not in codigos_despesa:
                codigos_despesa.append(item.cod_despesa)
        sol.codigos_despesa = ', '.join(codigos_despesa) if codigos_despesa else '—'
        # Usar resultado do cache/paralelo
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            # Atualizar status_docusign no objeto se foi atualizado
            if sol.status_docusign_info:
                sol.status_docusign = sol.status_docusign_info.get('status', sol.status_docusign)
        else:
            sol.status_docusign_info = None
        # Adicionar status descritivo (agora com status DocuSign atualizado)
        sol.status_descritivo = _get_status_descritivo(sol)
    
    return render(
        request,
        "intra/meus_reembolsos.html",
        {"page_obj": page_obj},
    )


@login_required
def reembolso_pdf(request, pk):
    """Gera PDF da solicitação de reembolso (solicitante, gestor ou gestor administrativo).
    Se houver envelope_id do DocuSign, retorna o PDF assinado."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if sol.user_id != request.user.id and not _is_gestor_ou_gestor_admin(request.user):
        return HttpResponse("Não autorizado.", status=403)
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return HttpResponse("Rascunhos não possuem PDF.", status=404)
    
    # Se houver envelope_id do DocuSign, tentar baixar o PDF assinado
    if sol.envelope_id_docusign:
        try:
            pdf_bytes = baixar_pdf_assinado(sol.envelope_id_docusign)
            nome_arquivo = f"reembolso_{sol.pk}_{sol.criado_em.strftime('%Y%m%d')}_assinado.pdf"
            response = HttpResponse(pdf_bytes, content_type="application/pdf")
            response["Content-Disposition"] = f'inline; filename="{nome_arquivo}"'
            return response
        except Exception as e:
            logger.warning(f"Erro ao baixar PDF assinado do DocuSign: {e}. Retornando PDF original.")
            # Se falhar, continua com o PDF original
    
    # PDF original (sem assinatura ou se falhou ao baixar do DocuSign)
    pdf_bytes = gerar_pdf(sol)
    nome_arquivo = f"reembolso_{sol.pk}_{sol.criado_em.strftime('%Y%m%d')}.pdf"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{nome_arquivo}"'
    return response


@login_required
def reembolso_detalhe_gestor_json(request, pk):
    """Retorna dados completos da solicitação de reembolso em JSON (para gestor visualizar)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    # Verificar se o usuário é o solicitante
    is_solicitante = sol.user_id == request.user.id
    
    # Permitir acesso se for gestor admin, gestor simples (com permissão) ou solicitante
    if not is_gestor_simples and not is_gestor_admin and not is_solicitante:
        return JsonResponse({"error": "Acesso restrito a Gestores, Gestores Administrativos ou ao Solicitante."}, status=403)
    
    # Verificar se o usuário tem permissão para ver esta solicitação
    if is_gestor_simples and not is_solicitante:
        # Gestor só pode ver solicitações onde ele é o gestor indicado (via nome_gestor da solicitação)
        nome_gestor_solicitacao = (sol.nome_gestor or "").strip()
        if not nome_gestor_solicitacao:
            return JsonResponse({"error": "Esta solicitação não possui gestor indicado."}, status=403)
        
        # Buscar nome completo do usuário logado
        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()
        
        # Verificar correspondência
        corresponde = False
        if nome_completo_usuario and nome_gestor_solicitacao.lower() == nome_completo_usuario.lower():
            corresponde = True
        elif request.user.email and nome_gestor_solicitacao.lower() == request.user.email.lower():
            corresponde = True
        
        if not corresponde:
            return JsonResponse({"error": "Você não é o gestor indicado nesta solicitação."}, status=403)
    tipos_labels = _tipos_despesa_labels()
    criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
    
    # Coletar códigos de despesa dos itens com descrições
    codigos_despesa = []
    codigos_despesa_com_descricao = []
    for item in sol.itens.all():
        if item.cod_despesa and item.cod_despesa not in codigos_despesa:
            codigos_despesa.append(item.cod_despesa)
            # Buscar descrição do código
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    codigos_despesa_com_descricao.append(f"{item.cod_despesa} - {centro_custo.DESCRICAO}")
                else:
                    codigos_despesa_com_descricao.append(item.cod_despesa)
            except:
                codigos_despesa_com_descricao.append(item.cod_despesa)
    
    itens = []
    for item in sol.itens.all():
        # Buscar descrição do código no orçamento
        cod_despesa_com_descricao = item.cod_despesa or ""
        if item.cod_despesa:
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    cod_despesa_com_descricao = f"{item.cod_despesa} - {centro_custo.DESCRICAO}"
            except:
                pass
        
        # Buscar anexo do item
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = item.anexo.url
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        itens.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "valor": float(item.valor),
            "cod_despesa": item.cod_despesa or "",
            "cod_despesa_com_descricao": cod_despesa_com_descricao,
            "data_despesa": item.data_despesa.strftime("%d/%m/%Y") if item.data_despesa else "",
            "anexo_url": anexo_url,
            "anexo_nome": anexo_nome,
        })
    
    # Manter anexos separados para compatibilidade (mas agora cada item já tem seu anexo)
    anexos = []
    for item in sol.itens.all():
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = item.anexo.url
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        anexos.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "url": anexo_url,
            "nome": anexo_nome,
        })
    
    # Buscar dados do perfil do solicitante
    perfil = None
    try:
        perfil = PerfilSolicitante.objects.get(user=sol.user)
    except PerfilSolicitante.DoesNotExist:
        pass
    
    dados_solicitante = {}
    if perfil:
        dados_solicitante = {
            "nome": perfil.nome_solicitante or "",
            "email": sol.user.email or "",
            "banco": perfil.banco or "",
            "agencia": perfil.agencia or "",
            "conta_tipo": perfil.get_conta_tipo_display() if perfil.conta_tipo else "",
            "conta_numero": perfil.conta_numero or "",
            "chave_pix": perfil.chave_pix or "",
        }
    else:
        dados_solicitante = {
            "nome": "",
            "email": sol.user.email or "",
            "banco": "",
            "agencia": "",
            "conta_tipo": "",
            "conta_numero": "",
            "chave_pix": "",
        }
    
    # Informações de aprovação/rejeição do gestor
    aprovacao_gestor_info = {}
    if sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
        aprovado_por_nome = ""
        aprovado_por_email = ""
        if sol.aprovado_por_gestor:
            aprovado_por_email = sol.aprovado_por_gestor.email or ""
            try:
                perfil_aprovador = PerfilSolicitante.objects.get(user=sol.aprovado_por_gestor)
                aprovado_por_nome = perfil_aprovador.nome_solicitante or ""
            except PerfilSolicitante.DoesNotExist:
                pass
        
        aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        
        aprovacao_gestor_info = {
            "aprovado_por_nome": aprovado_por_nome,
            "aprovado_por_email": aprovado_por_email,
            "aprovado_em": aprovado_em_brasilia.strftime("%d/%m/%Y %H:%M") if aprovado_em_brasilia else "",
            "motivo_rejeicao": sol.motivo_rejeicao_gestor if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO else "",
        }
    
    # Informações de aprovação/rejeição do gestor administrativo
    aprovacao_gestor_admin_info = {}
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
        aprovado_por_nome = ""
        aprovado_por_email = ""
        if sol.aprovado_por_gestor_admin:
            aprovado_por_email = sol.aprovado_por_gestor_admin.email or ""
            try:
                perfil_aprovador = PerfilSolicitante.objects.get(user=sol.aprovado_por_gestor_admin)
                aprovado_por_nome = perfil_aprovador.nome_solicitante or ""
            except PerfilSolicitante.DoesNotExist:
                pass
        
        aprovado_em_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        
        aprovacao_gestor_admin_info = {
            "aprovado_por_nome": aprovado_por_nome,
            "aprovado_por_email": aprovado_por_email,
            "aprovado_em": aprovado_em_brasilia.strftime("%d/%m/%Y %H:%M") if aprovado_em_brasilia else "",
            "motivo_rejeicao": sol.motivo_rejeicao_gestor_admin if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO else "",
        }
    
    # Para compatibilidade, manter aprovacao_info com base no status final
    aprovacao_info = {}
    if sol.status != SolicitacaoReembolso.STATUS_PENDENTE:
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            aprovacao_info = aprovacao_gestor_admin_info
        elif sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
            aprovacao_info = aprovacao_gestor_info
    
    # Consultar status DocuSign primeiro se aprovado pelo gestor administrativo (para atualizar status)
    status_docusign_info = None
    if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
        status_docusign_info = _get_status_assinatura_docusign(sol)
        # Atualizar status_docusign no objeto se foi atualizado
        if status_docusign_info:
            sol.status_docusign = status_docusign_info.get('status', sol.status_docusign)
    
    # Calcular status descritivo (agora com status DocuSign atualizado)
    status_descritivo = _get_status_descritivo(sol)
    
    # Determinar motivo de rejeição (se houver)
    motivo_rejeicao = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor or ""
    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor_admin or ""
    
    # Buscar histórico de alterações
    historico = []
    for hist in sol.historico.all():
        historico.append({
            "acao": _formatar_acao_historico(hist.acao),
            "descricao": hist.descricao,
            "usuario": hist.usuario.get_full_name() if hist.usuario and hist.usuario.get_full_name() else (hist.usuario.email if hist.usuario else "Sistema"),
            "data": localtime(hist.criado_em).strftime("%d/%m/%Y %H:%M") if hist.criado_em else ""
        })
    
    return JsonResponse({
        "pk": sol.pk,
        "centro_custo": sol.centro_custo or "",
        "cod_despesa": list(set(codigos_despesa)) if codigos_despesa else [],  # Lista única de códigos
        "cod_despesa_com_descricao": codigos_despesa_com_descricao,  # Códigos com descrição
        "valor_total": float(sol.valor_total),
        "criado_em": criado_em_brasilia.strftime("%d/%m/%Y %H:%M") if criado_em_brasilia else "",
        "status": sol.status,
        "status_gestor": sol.status_gestor,
        "status_gestor_admin": sol.status_gestor_admin,
        "status_descritivo": status_descritivo,
        "status_docusign": status_docusign_info,
        "motivo_rejeicao": motivo_rejeicao,
        "itens": itens,
        "anexos": anexos,
        "solicitante": dados_solicitante,
        "aprovacao": aprovacao_info,
        "aprovacao_gestor": aprovacao_gestor_info,
        "aprovacao_gestor_admin": aprovacao_gestor_admin_info,
        "forma_pagamento": sol.forma_pagamento or "",
        "pix_chave": sol.pix_chave or "",
        "pix_banco": sol.pix_banco or "",
        "pix_cpf": sol.pix_cpf or "",
        "transf_banco": sol.transf_banco or "",
        "transf_agencia": sol.transf_agencia or "",
        "transf_conta_tipo": sol.transf_conta_tipo or "",
        "transf_conta_numero": sol.transf_conta_numero or "",
        "transf_cpf": sol.transf_cpf or "",
        "nome_gestor": sol.nome_gestor or "",  # Nome do gestor indicado na solicitação
        "data_pagamento_programada": sol.data_pagamento_programada.strftime("%d/%m/%Y") if (sol.data_pagamento_programada and is_gestor_admin) else None,  # Data programada para pagamento (apenas para gestor admin)
        "historico": historico,
        "is_gestor_admin": is_gestor_admin,  # Flag para identificar se é gestor administrativo
    })


@login_required
def reembolso_anexos_json(request, pk):
    """Retorna anexos da solicitação de reembolso em JSON (para gestor visualizar)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    if not is_gestor_simples and not is_gestor_admin:
        return JsonResponse({"error": "Acesso restrito a Gestores ou Gestores Administrativos."}, status=403)
    tipos_labels = _tipos_despesa_labels()
    anexos = []
    for item in sol.itens.all():
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = item.anexo.url
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        anexos.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "url": anexo_url,
            "nome": anexo_nome,
        })
    return JsonResponse({"anexos": anexos})


@login_required
def reembolso_detalhe_json(request, pk):
    """Retorna dados da solicitação de reembolso em JSON (para popup de visualização)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if sol.user_id != request.user.id:
        return JsonResponse({"error": "Não autorizado."}, status=403)
    tipos_labels = _tipos_despesa_labels()
    itens = []
    for item in sol.itens.all():
        # Buscar descrição do código no orçamento
        cod_despesa_com_descricao = item.cod_despesa or ""
        if item.cod_despesa:
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    cod_despesa_com_descricao = f"{item.cod_despesa} - {centro_custo.DESCRICAO}"
            except:
                pass
        
        # Buscar anexo do item
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = item.anexo.url
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        itens.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "valor": float(item.valor),
            "km": float(item.km) if item.km is not None else None,
            "cod_despesa": item.cod_despesa or "",
            "cod_despesa_com_descricao": cod_despesa_com_descricao,
            "data_despesa": item.data_despesa.strftime("%d/%m/%Y") if item.data_despesa else "",
            "anexo_url": anexo_url,
            "anexo_nome": anexo_nome,
        })
    # Coletar códigos de despesa únicos dos itens com descrições
    codigos_despesa = []
    codigos_despesa_com_descricao = []
    for item in sol.itens.all():
        if item.cod_despesa and item.cod_despesa not in codigos_despesa:
            codigos_despesa.append(item.cod_despesa)
            # Buscar descrição do código
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    codigos_despesa_com_descricao.append(f"{item.cod_despesa} - {centro_custo.DESCRICAO}")
                else:
                    codigos_despesa_com_descricao.append(item.cod_despesa)
            except:
                codigos_despesa_com_descricao.append(item.cod_despesa)
    criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
    
    # Consultar status DocuSign primeiro se aprovado pelo gestor administrativo (para atualizar status)
    status_docusign_info = None
    if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
        status_docusign_info = _get_status_assinatura_docusign(sol)
        # Atualizar status_docusign no objeto se foi atualizado
        if status_docusign_info:
            sol.status_docusign = status_docusign_info.get('status', sol.status_docusign)
    
    # Calcular status descritivo (agora com status DocuSign atualizado)
    status_descritivo = _get_status_descritivo(sol)
    
    # Determinar motivo de rejeição (se houver)
    motivo_rejeicao = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor or ""
    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor_admin or ""
    
    # Buscar histórico de alterações
    historico = []
    for hist in sol.historico.all():
        historico.append({
            "acao": _formatar_acao_historico(hist.acao),
            "descricao": hist.descricao,
            "usuario": hist.usuario.get_full_name() if hist.usuario and hist.usuario.get_full_name() else (hist.usuario.email if hist.usuario else "Sistema"),
            "data": localtime(hist.criado_em).strftime("%d/%m/%Y %H:%M") if hist.criado_em else ""
        })
    
    return JsonResponse({
        "pk": sol.pk,
        "centro_custo": sol.centro_custo,
        "cod_despesa": ', '.join(codigos_despesa_com_descricao) if codigos_despesa_com_descricao else '—',
        "valor_total": float(sol.valor_total),
        "criado_em": criado_em_brasilia.strftime("%d/%m/%Y %H:%M") if criado_em_brasilia else "",
        "status": sol.status,
        "status_descritivo": status_descritivo,
        "status_docusign": status_docusign_info,
        "motivo_rejeicao": motivo_rejeicao,
        "itens": itens,
        "forma_pagamento": sol.forma_pagamento or "",
        "pix_chave": sol.pix_chave or "",
        "pix_banco": sol.pix_banco or "",
        "pix_cpf": sol.pix_cpf or "",
        "transf_banco": sol.transf_banco or "",
        "transf_agencia": sol.transf_agencia or "",
        "transf_conta_tipo": sol.transf_conta_tipo or "",
        "transf_conta_numero": sol.transf_conta_numero or "",
        "transf_cpf": sol.transf_cpf or "",
        "nome_gestor": sol.nome_gestor or "",  # Nome do gestor indicado na solicitação
        "historico": historico,
    })


@login_required
def aprovar_reembolsos(request):
    """Lista solicitações de reembolso para o gestor ou gestor administrativo aprovar ou rejeitar."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    
    # Processar pagamentos programados que já passaram da data (apenas para gestor admin)
    if is_gestor_admin:
        _processar_pagamentos_programados()
    
    # Capturar parâmetro de busca
    busca = request.GET.get('busca', '').strip()
    
    # Query base - diferente para gestor e gestor administrativo
    if is_gestor_simples:
        # Gestor vê apenas solicitações onde o nome_gestor corresponde ao seu nome completo ou email
        # E que ainda não foram aprovadas/rejeitadas por ele
        solicitacoes = SolicitacaoReembolso.objects.select_related("user").filter(
            status_gestor=SolicitacaoReembolso.STATUS_PENDENTE
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)
        # Buscar nome completo do usuário logado
        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()
        
        # Filtrar solicitações onde o nome_gestor corresponde ao nome completo ou email do usuário logado
        filtros_gestor = Q()
        if nome_completo_usuario:
            filtros_gestor |= Q(nome_gestor__iexact=nome_completo_usuario)
        if request.user.email:
            filtros_gestor |= Q(nome_gestor__iexact=request.user.email)
        
        solicitacoes = solicitacoes.filter(filtros_gestor)
    else:
        # Gestor Administrativo vê solicitações aprovadas pelo gestor que ainda não foram aprovadas/rejeitadas por ele
        # E também solicitações aprovadas por ele que estão aguardando pagamento (sem data programada)
        # NÃO inclui solicitações com pagamento agendado (elas aparecem apenas em ultimos_reembolsos)
        solicitacoes = SolicitacaoReembolso.objects.select_related("user").filter(
            Q(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
                status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE
            ) | Q(
                status_gestor_admin=SolicitacaoReembolso.STATUS_APROVADO,
                pago=False,
                data_pagamento_programada__isnull=True  # Sem data programada (aguardando pagamento)
            )
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)
    
    # Aplicar filtro de busca se fornecido
    if busca:
        # Tentar buscar por ID se for um número
        try:
            id_busca = int(busca)
            solicitacoes = solicitacoes.filter(pk=id_busca)
        except ValueError:
            # Se não for número, buscar por outros campos
            solicitacoes = solicitacoes.filter(
                Q(user__email__icontains=busca) |
                Q(centro_custo__icontains=busca) |
                Q(cod_despesa__icontains=busca) |
                Q(user__first_name__icontains=busca) |
                Q(user__last_name__icontains=busca)
            )
    
    # Ordenar por data de criação (mais recentes primeiro)
    # Otimizar query com prefetch_related para evitar N+1
    solicitacoes = solicitacoes.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).order_by('-criado_em')

    # IDs que o usuário pode aprovar agora (para seleção em lote / aprovar todos)
    if is_gestor_simples:
        ids_aprovaveis = list(
            solicitacoes.filter(status_gestor=SolicitacaoReembolso.STATUS_PENDENTE).values_list("pk", flat=True)
        )
    else:
        ids_aprovaveis = list(
            solicitacoes.filter(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
                status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE,
            ).values_list("pk", flat=True)
        )
    
    # Paginação - 5 por página
    paginator = Paginator(solicitacoes, 5)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    # Converter page_obj para lista para processar em paralelo
    page_obj_list = list(page_obj)
    
    # Consultar status DocuSign em paralelo apenas para solicitações aprovadas pelo gestor admin
    solicitacoes_para_docusign = [
        sol for sol in page_obj_list 
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
    ]
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        solicitacoes_para_docusign,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Converter datas para timezone de Brasília e adicionar informações do solicitante
    solicitacoes_com_data = []
    for sol in page_obj_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        # Garantir que sempre tenha um email ou username como fallback
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            # Atualizar status_docusign no objeto se foi atualizado
            if sol.status_docusign_info:
                sol.status_docusign = sol.status_docusign_info.get('status', sol.status_docusign)
        else:
            sol.status_docusign_info = None
        # Determinar qual status mostrar e se pode aprovar/rejeitar (agora com status DocuSign atualizado)
        sol.status_descritivo = _get_status_descritivo(sol)
        if is_gestor_simples:
            sol.pode_decidir = (sol.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE)
            sol.pode_marcar_pago = False
            sol.pode_concluir = False
        else:
            sol.pode_decidir = (sol.status_gestor_admin == SolicitacaoReembolso.STATUS_PENDENTE and sol.status_gestor == SolicitacaoReembolso.STATUS_APROVADO)
            # Pode marcar como pago se está aprovado pelo gestor admin e não está pago
            sol.pode_marcar_pago = (sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO and not sol.pago)
            # Pode concluir se está pago, tem envelope_id e está assinado
            status_docusign = sol.status_docusign or ''
            sol.pode_concluir = (sol.pago and sol.envelope_id_docusign and status_docusign.lower() in ['completed', 'signed'] and not sol.concluido)
        solicitacoes_com_data.append(sol)
    
    return render(
        request,
        "intra/aprovar_reembolsos.html",
        {
            "solicitacoes": solicitacoes_com_data,
            "page_obj": page_obj,
            "busca": busca,
            "is_gestor_simples": is_gestor_simples,
            "is_gestor_admin": is_gestor_admin,
            "ids_aprovaveis": ids_aprovaveis,
            "total_aprovaveis": len(ids_aprovaveis),
        },
    )


@login_required
def reembolso_decidir_lote(request):
    """Aprova ou rejeita várias solicitações de uma vez (selecionadas ou todas pendentes)."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)

    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)

    if request.method != "POST":
        return redirect("intra:aprovar_reembolsos")

    acao = (request.POST.get("acao") or "aprovar").strip().lower()
    if acao not in ("aprovar", "rejeitar"):
        messages.error(request, "Ação inválida.")
        return redirect("intra:aprovar_reembolsos")

    aprovar_todos = request.POST.get("aprovar_todos") == "1"
    ids_raw = request.POST.getlist("ids")
    if not ids_raw and request.POST.get("ids_csv"):
        ids_raw = [x.strip() for x in request.POST.get("ids_csv", "").split(",") if x.strip()]

    # Query base das solicitações que este usuário pode decidir
    if is_gestor_simples:
        solicitacoes_qs = SolicitacaoReembolso.objects.filter(
            status_gestor=SolicitacaoReembolso.STATUS_PENDENTE
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)

        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()

        filtros_gestor = Q()
        if nome_completo_usuario:
            filtros_gestor |= Q(nome_gestor__iexact=nome_completo_usuario)
        if request.user.email:
            filtros_gestor |= Q(nome_gestor__iexact=request.user.email)
        solicitacoes_qs = solicitacoes_qs.filter(filtros_gestor)
    else:
        solicitacoes_qs = SolicitacaoReembolso.objects.filter(
            status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
            status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE,
        )

    if not aprovar_todos or acao == "rejeitar":
        # Rejeição em lote sempre exige IDs explícitos (motivo por solicitação)
        if acao == "rejeitar":
            aprovar_todos = False
        try:
            ids = [int(i) for i in ids_raw]
        except (TypeError, ValueError):
            messages.error(request, "Seleção inválida.")
            return redirect("intra:aprovar_reembolsos")
        if not ids:
            messages.warning(
                request,
                "Selecione ao menos uma solicitação para " + ("rejeitar." if acao == "rejeitar" else "aprovar."),
            )
            return redirect("intra:aprovar_reembolsos")
        solicitacoes_qs = solicitacoes_qs.filter(pk__in=ids)

    solicitacoes = list(solicitacoes_qs.select_related("user"))
    if not solicitacoes:
        messages.warning(request, "Nenhuma solicitação pendente encontrada.")
        return redirect("intra:aprovar_reembolsos")

    processadas = 0
    erros = 0

    if acao == "rejeitar":
        motivos_faltando = []
        for sol in solicitacoes:
            motivo = (request.POST.get(f"motivo_{sol.pk}") or request.POST.get(f"motivo[{sol.pk}]") or "").strip()
            if not motivo:
                motivos_faltando.append(sol.pk)
        if motivos_faltando:
            ids_txt = ", ".join(f"#{pk}" for pk in motivos_faltando)
            messages.error(
                request,
                f"Informe o motivo da rejeição para cada solicitação. Faltando: {ids_txt}.",
            )
            return redirect("intra:aprovar_reembolsos")

        for sol in solicitacoes:
            try:
                motivo = (request.POST.get(f"motivo_{sol.pk}") or request.POST.get(f"motivo[{sol.pk}]") or "").strip()[:500]
                if is_gestor_simples:
                    sol.status_gestor = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.aprovado_por_gestor = request.user
                    sol.aprovado_em_gestor = timezone.now()
                    sol.motivo_rejeicao_gestor = motivo
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Rejeitada pelo gestor",
                        descricao=f"Rejeitada pelo gestor (lote). Motivo: {motivo}",
                        usuario=request.user,
                    )
                    _enviar_email_aprovacao_gestor(sol, aprovado=False)
                else:
                    sol.status_gestor_admin = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.aprovado_por_gestor_admin = request.user
                    sol.aprovado_em_gestor_admin = timezone.now()
                    sol.motivo_rejeicao_gestor_admin = motivo
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Rejeitada pelo gestor administrativo",
                        descricao=f"Rejeitada pelo gestor administrativo (lote). Motivo: {motivo}",
                        usuario=request.user,
                    )
                    _enviar_email_aprovacao_final(sol, aprovado=False)
                processadas += 1
            except Exception:
                logger.exception("Erro ao rejeitar solicitação #%s em lote", sol.pk)
                erros += 1

        if processadas:
            label = "solicitação rejeitada" if processadas == 1 else "solicitações rejeitadas"
            messages.success(request, f"{processadas} {label}.")
        if erros:
            messages.warning(request, f"{erros} solicitação(ões) não puderam ser processadas.")
        return redirect("intra:aprovar_reembolsos")

    # --- Aprovar ---
    if is_gestor_simples:
        for sol in solicitacoes:
            try:
                sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = ""
                sol.save()
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor",
                    descricao=f"Solicitação aprovada pelo gestor (aprovação em lote). Valor total: R$ {sol.valor_total:.2f}",
                    usuario=request.user,
                )
                _enviar_email_aprovacao_gestor(sol, aprovado=True)
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
                processadas += 1
            except Exception:
                logger.exception("Erro ao aprovar solicitação #%s em lote", sol.pk)
                erros += 1
        if processadas:
            label = "solicitação aprovada" if processadas == 1 else "solicitações aprovadas"
            messages.success(
                request,
                f"{processadas} {label} pelo gestor. Aguardando aprovação do gestor administrativo.",
            )
    else:
        # Gestor admin: aprovar + opcionalmente programar pagamento / marcar pago
        data_pagamento = (request.POST.get("data_pagamento") or "").strip()
        marcar_como_pago = request.POST.get("marcar_como_pago", "") == "on"

        if not marcar_como_pago and not data_pagamento:
            messages.error(request, "Informe uma data de pagamento ou marque como pago imediatamente.")
            return redirect("intra:aprovar_reembolsos")

        from datetime import date as date_cls

        data_obj = None
        if data_pagamento and not marcar_como_pago:
            try:
                data_obj = datetime.strptime(data_pagamento, "%Y-%m-%d").date()
            except ValueError:
                messages.error(request, "Data de pagamento inválida.")
                return redirect("intra:aprovar_reembolsos")

        hoje = date_cls.today()

        for sol in solicitacoes:
            try:
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = ""
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor administrativo",
                    descricao=(
                        f"Solicitação aprovada pelo gestor administrativo (aprovação em lote). "
                        f"Valor total: R$ {sol.valor_total:.2f}."
                    ),
                    usuario=request.user,
                )
                _enviar_email_aprovacao_final(sol, aprovado=True)

                if marcar_como_pago or (data_obj and data_obj <= hoje):
                    sol.pago = True
                    sol.pago_em = timezone.now()
                    sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
                    sol.data_pagamento_programada = None
                    sol.save()
                    tag, extra = _enviar_docusign_para_solicitacao(sol)
                    if tag not in ("ok", "skipped"):
                        logger.error(
                            "DocuSign falhou (lote, solicitação #%s): %s",
                            sol.pk,
                            extra,
                        )
                else:
                    sol.data_pagamento_programada = data_obj
                    sol.status = SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO
                    sol.pago = False
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        usuario=request.user,
                        acao="PROGRAMACAO_PAGAMENTO",
                        descricao=f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')} (aprovação em lote)",
                    )
                processadas += 1
            except Exception:
                logger.exception("Erro ao aprovar solicitação #%s em lote (admin)", sol.pk)
                erros += 1

        if processadas:
            label = "solicitação aprovada" if processadas == 1 else "solicitações aprovadas"
            if marcar_como_pago or (data_obj and data_obj <= hoje):
                marcada = "marcada como paga" if processadas == 1 else "marcadas como pagas"
                messages.success(request, f"{processadas} {label} e {marcada}.")
            else:
                messages.success(
                    request,
                    f"{processadas} {label} com pagamento programado para {data_obj.strftime('%d/%m/%Y')}.",
                )

    if erros:
        messages.warning(request, f"{erros} solicitação(ões) não puderam ser processadas.")

    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_decidir(request, pk):
    """Aprova ou rejeita uma solicitação (gestor ou gestor administrativo)."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se a solicitação pode ser processada pelo usuário atual
    if is_gestor_simples:
        # Gestor só pode processar se ainda estiver pendente para ele
        if sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.warning(request, "Esta solicitação já foi processada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        # Verificar se o gestor é realmente o gestor indicado na solicitação
        # Buscar nome completo do usuário logado
        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()
        
        # Verificar se o nome_gestor da solicitação corresponde ao nome completo ou email do usuário logado
        nome_gestor_solicitacao = (sol.nome_gestor or "").strip()
        if not nome_gestor_solicitacao:
            messages.error(request, "Esta solicitação não possui gestor indicado.")
            return redirect("intra:aprovar_reembolsos")
        
        # Verificar correspondência
        corresponde = False
        if nome_completo_usuario and nome_gestor_solicitacao.lower() == nome_completo_usuario.lower():
            corresponde = True
        elif request.user.email and nome_gestor_solicitacao.lower() == request.user.email.lower():
            corresponde = True
        
        if not corresponde:
            messages.error(request, "Você não é o gestor indicado nesta solicitação.")
            return redirect("intra:aprovar_reembolsos")
    else:
        # Gestor Administrativo só pode processar se já foi aprovado pelo gestor
        if sol.status_gestor != SolicitacaoReembolso.STATUS_APROVADO:
            messages.warning(request, "Esta solicitação ainda não foi aprovada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.warning(request, "Esta solicitação já foi processada pelo gestor administrativo.")
            return redirect("intra:aprovar_reembolsos")
    
    if request.method == "POST":
        acao = request.POST.get("acao")
        
        if is_gestor_simples:
            # Aprovação/rejeição do Gestor (primeiro nível)
            if acao == "aprovar":
                sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = ""
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor",
                    descricao=f"Solicitação aprovada pelo gestor. Valor total: R$ {sol.valor_total:.2f}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante informando aprovação do gestor
                _enviar_email_aprovacao_gestor(sol, aprovado=True)
                # Enviar e-mail ao gestor administrativo informando nova solicitação aprovada
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
                messages.success(request, "Solicitação aprovada pelo gestor. Aguardando aprovação do gestor administrativo.")
            elif acao == "rejeitar":
                motivo = (request.POST.get("motivo_rejeicao") or "").strip()
                if not motivo:
                    messages.error(request, "É obrigatório informar o motivo da rejeição.")
                    return redirect("intra:aprovar_reembolsos")
                # Rejeitar mas voltar status_gestor para PENDENTE para permitir edição
                sol.status_gestor = SolicitacaoReembolso.STATUS_REJEITADO
                sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = motivo[:500]
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Rejeitada pelo gestor",
                    descricao=f"Rejeitada pelo gestor. Motivo: {motivo[:500]}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante informando rejeição do gestor
                _enviar_email_aprovacao_gestor(sol, aprovado=False)
                messages.success(request, "Solicitação rejeitada pelo gestor. O solicitante pode editar e reenviar.")
        else:
            # Aprovação/rejeição do Gestor Administrativo (segundo nível)
            if acao == "aprovar":
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
                sol.status = SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO  # Status: Aprovado - Aguardando pagamento
                sol.pago = False  # Ainda não foi pago
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = ""
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor administrativo",
                    descricao=f"Solicitação aprovada pelo gestor administrativo. Valor total: R$ {sol.valor_total:.2f}. Aguardando pagamento.",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante e ao gestor informando aprovação
                _enviar_email_aprovacao_final(sol, aprovado=True)
                messages.success(request, "Solicitação aprovada pelo gestor administrativo. Aguardando pagamento.")
            elif acao == "rejeitar":
                motivo = (request.POST.get("motivo_rejeicao") or "").strip()
                if not motivo:
                    messages.error(request, "É obrigatório informar o motivo da rejeição.")
                    return redirect("intra:aprovar_reembolsos")
                # Rejeitar mas voltar status_gestor_admin para PENDENTE para permitir edição
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_REJEITADO
                sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = motivo[:500]
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Rejeitada pelo gestor administrativo",
                    descricao=f"Rejeitada pelo gestor administrativo. Motivo: {motivo[:500]}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante e ao gestor informando rejeição
                _enviar_email_aprovacao_final(sol, aprovado=False)
                messages.success(request, "Solicitação rejeitada pelo gestor administrativo. O solicitante pode editar e reenviar.")
        
        return redirect("intra:aprovar_reembolsos")
    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_marcar_pago(request, pk):
    """Marca uma solicitação como paga e envia para DocuSign."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se pode marcar como pago (deve estar aprovado pelo gestor admin e não estar pago)
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO or sol.pago:
        messages.error(request, "Esta solicitação não pode ser marcada como paga.")
        # Redirecionar de volta para a página de origem ou ultimos_reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if 'ultimos-reembolsos' in next_url or not next_url:
            return redirect("intra:ultimos_reembolsos")
        return redirect(next_url)
    
    if request.method == "POST":
        # Marcar como pago
        sol.pago = True
        sol.pago_em = timezone.now()
        sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.save()
        
        tag, extra = _enviar_docusign_para_solicitacao(sol)
        if tag == "ok":
            messages.success(
                request,
                "Solicitação marcada como paga. Documento enviado para assinatura no DocuSign.",
            )
        elif tag == "skipped":
            messages.info(
                request,
                "Solicitação marcada como paga. Já havia registro de envio ao DocuSign.",
            )
        else:
            messages.warning(
                request,
                f"Solicitação marcada como paga, mas o envio ao DocuSign falhou: {extra}",
            )
        
        # Redirecionar de volta para a página de origem ou ultimos_reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if 'ultimos-reembolsos' in next_url or not next_url:
            return redirect("intra:ultimos_reembolsos")
        return redirect(next_url)
    
    # Se não for POST, redirecionar
    return redirect("intra:ultimos_reembolsos")


@login_required
def reembolso_enviar_docusign(request, pk):
    """Reenvia ou cria o envelope DocuSign para solicitação já paga e sem envelope (correção operacional)."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:ultimos_reembolsos")
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not sol.pago:
        messages.error(
            request,
            "Só é possível enviar ao DocuSign depois que a solicitação estiver marcada como paga.",
        )
        return redirect("intra:ultimos_reembolsos")
    tag, extra = _enviar_docusign_para_solicitacao(sol)
    if tag == "ok":
        messages.success(
            request,
            f"Documento da solicitação #{sol.pk} enviado para assinatura no DocuSign.",
        )
    elif tag == "skipped":
        messages.info(
            request,
            "Esta solicitação já possui um envelope DocuSign registrado.",
        )
    else:
        messages.error(request, f"Não foi possível enviar ao DocuSign: {extra}")
    return redirect("intra:ultimos_reembolsos")


def _docusign_return_url(request, path):
    """DocuSign exige HTTPS no returnUrl; em produção usa CSRF_TRUSTED_ORIGINS se a request for HTTP."""
    retorno = request.build_absolute_uri(path)
    if retorno.startswith("https://"):
        return retorno
    for origin in getattr(settings, "CSRF_TRUSTED_ORIGINS", []) or []:
        origin = (origin or "").rstrip("/")
        if origin.startswith("https://"):
            return origin + path
    return retorno


@login_required
def reembolso_assinar(request, pk):
    """Abre a tela de assinatura do DocuSign para o usuário que está na vez."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    voltar = _safe_next_url(request.GET.get("next"), default_name="intra:meus_reembolsos")
    if not sol.envelope_id_docusign:
        messages.error(request, "Esta solicitação ainda não foi enviada para assinatura.")
        return redirect(voltar)
    email = (request.user.email or "").strip()
    try:
        url = criar_url_assinatura(
            sol.envelope_id_docusign,
            email,
            _docusign_return_url(request, voltar),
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
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Se ainda não foi aprovado pelo gestor admin, aprovar primeiro
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO:
        # Verificar se pode aprovar (deve estar aprovado pelo gestor)
        if sol.status_gestor != SolicitacaoReembolso.STATUS_APROVADO:
            messages.error(request, "Esta solicitação ainda não foi aprovada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.error(request, "Esta solicitação já foi processada pelo gestor administrativo.")
            return redirect("intra:aprovar_reembolsos")
        
        # Aprovar pelo gestor admin
        sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
        sol.aprovado_por_gestor_admin = request.user
        sol.aprovado_em_gestor_admin = timezone.now()
        sol.motivo_rejeicao_gestor_admin = ""
        # Enviar e-mail ao solicitante e ao gestor informando aprovação
        _enviar_email_aprovacao_final(sol, aprovado=True)
    
    # Verificar se já está pago
    if sol.pago:
        messages.error(request, "Esta solicitação já foi paga.")
        return redirect("intra:aprovar_reembolsos")
    
    if request.method == "POST":
        data_pagamento = request.POST.get("data_pagamento", "").strip()
        marcar_como_pago = request.POST.get("marcar_como_pago", "") == "on"
        
        if marcar_como_pago:
            # Marcar como pago imediatamente (mesma lógica de reembolso_marcar_pago)
            sol.pago = True
            sol.pago_em = timezone.now()
            sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
            sol.data_pagamento_programada = None
            sol.save()
            
            tag, extra = _enviar_docusign_para_solicitacao(sol)
            if tag == "ok":
                messages.success(
                    request,
                    "Solicitação marcada como paga. Documento enviado para assinatura no DocuSign.",
                )
            elif tag == "skipped":
                messages.info(
                    request,
                    "Solicitação marcada como paga. Já havia registro de envio ao DocuSign.",
                )
            else:
                messages.warning(
                    request,
                    f"Solicitação marcada como paga, mas o envio ao DocuSign falhou: {extra}",
                )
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
                    
                    tag, extra = _enviar_docusign_para_solicitacao(sol)
                    if tag == "ok":
                        logger.info(
                            "Pagamento programado imediato: solicitação #%s enviada ao DocuSign.",
                            sol.pk,
                        )
                        messages.success(
                            request,
                            f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')}. "
                            "Como a data é hoje ou já passou, a solicitação foi marcada como paga e enviada para assinatura no DocuSign.",
                        )
                    elif tag == "skipped":
                        messages.info(
                            request,
                            f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')}. "
                            "Solicitação marcada como paga; já havia envio ao DocuSign registrado.",
                        )
                    else:
                        logger.error(
                            "DocuSign falhou (pagamento imediato, solicitação #%s): %s",
                            sol.pk,
                            extra,
                        )
                        messages.warning(
                            request,
                            f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')}. "
                            f"Solicitação marcada como paga, mas o envio ao DocuSign falhou: {extra}",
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
        
        # Verificar se veio da página de últimos reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if next_url:
            if '/ultimos-reembolsos-gestor/' in next_url:
                return redirect("intra:ultimos_reembolsos_gestor")
            elif '/ultimos-reembolsos/' in next_url:
                return redirect("intra:ultimos_reembolsos")
        return redirect("intra:aprovar_reembolsos")
    
    # Se não for POST, redirecionar
    next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
    if next_url:
        if '/ultimos-reembolsos-gestor/' in next_url:
            return redirect("intra:ultimos_reembolsos_gestor")
        elif '/ultimos-reembolsos/' in next_url:
            return redirect("intra:ultimos_reembolsos")
    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_concluir(request, pk):
    """Conclui uma solicitação após todas as assinaturas."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se pode concluir (deve estar assinado por todas as partes)
    if not sol.pago or not sol.envelope_id_docusign:
        messages.error(request, "Esta solicitação não pode ser concluída ainda.")
        # Redirecionar de volta para a página de origem ou ultimos_reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if 'ultimos-reembolsos' in next_url or not next_url:
            return redirect("intra:ultimos_reembolsos")
        return redirect(next_url)
    
    # Verificar status do DocuSign
    status_docusign = sol.status_docusign or ''
    if status_docusign.lower() not in ['completed', 'signed']:
        messages.error(request, "A solicitação ainda não foi assinada por todas as partes.")
        # Redirecionar de volta para a página de origem ou ultimos_reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if 'ultimos-reembolsos' in next_url or not next_url:
            return redirect("intra:ultimos_reembolsos")
        return redirect(next_url)
    
    if request.method == "POST":
        sol.concluido = True
        sol.concluido_em = timezone.now()
        sol.status = SolicitacaoReembolso.STATUS_CONCLUIDO
        sol.save()
        messages.success(request, "Solicitação concluída com sucesso.")
        # Redirecionar de volta para a página de origem ou ultimos_reembolsos
        next_url = request.GET.get('next') or request.META.get('HTTP_REFERER', '')
        if 'ultimos-reembolsos' in next_url or not next_url:
            return redirect("intra:ultimos_reembolsos")
        return redirect(next_url)
    
    # Se não for POST, redirecionar
    return redirect("intra:ultimos_reembolsos")


@login_required
def dashboard_gestor(request):
    """Dashboard com estatísticas de reembolsos para o gestor administrativo."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    
    # Construir filtros base
    filtros_solicitacao = Q()
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_solicitacao &= Q(pk=id_valor)
        except ValueError:
            pass
    
    # Filtro de data início
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_solicitacao &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    # Filtro de data fim
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_solicitacao &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de centro de custo
    if centro_custo_filtro:
        filtros_solicitacao &= Q(centro_custo=centro_custo_filtro)
    
    # Construir filtros base para as três categorias: Concluído, Em Processo, Rejeitado
    # Aplicar filtros comuns primeiro (data, centro_custo, tipo_despesa, id)
    filtros_comuns = Q()
    
    # Filtro de data início
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    # Filtro de data fim
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de centro de custo
    if centro_custo_filtro:
        filtros_comuns &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_comuns &= Q(pk=id_valor)
        except ValueError:
            pass
    
    # Filtros específicos para cada categoria
    # Concluído: status=CONCLUIDO ou concluido=True
    filtros_concluidos = filtros_comuns & (
        Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
    )
    
    # Em Processo: aprovadas pelo gestor que não são concluídas ou rejeitadas pelo gestor admin
    filtros_em_processo = filtros_comuns & (
        (
            Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
            ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
        ) | Q(
            status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            pago=False,
            concluido=False
        )
    ) & _q_excluir_solicitacao_ja_concluida()
    
    # Rejeitados: status_gestor_admin=REJEITADO
    filtros_rejeitados = filtros_comuns & Q(
        status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
    )
    
    # Aplicar filtro de status se especificado
    if status_filtro:
        if status_filtro == 'concluido' or status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
            # Mostrar apenas concluídos
            filtros_em_processo = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])
        elif status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
            # Mostrar apenas rejeitados
            filtros_concluidos = Q(pk__in=[])
            filtros_em_processo = Q(pk__in=[])
        elif status_filtro in [SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 
                               SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                               SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS]:
            # Mostrar apenas em processo com esse status específico
            filtros_em_processo = (
                filtros_comuns
                & Q(status=status_filtro, concluido=False)
                & _q_excluir_solicitacao_ja_concluida()
            )
            filtros_concluidos = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])
    
    # Querysets base para cada categoria
    queryset_concluidos = SolicitacaoReembolso.objects.filter(filtros_concluidos)
    queryset_em_processo = SolicitacaoReembolso.objects.filter(filtros_em_processo)
    queryset_rejeitados = SolicitacaoReembolso.objects.filter(filtros_rejeitados)
    
    # Para compatibilidade com código existente, manter queryset_base
    queryset_base = queryset_concluidos
    
    # Calcular totais e contagens para cada categoria
    # Se houver filtro de tipo de despesa, calcular baseado nos itens
    if tipo_despesa_filtro:
        # Construir filtros para itens considerando tipo de despesa
        filtros_itens_comuns = Q(tipo_despesa=tipo_despesa_filtro)
        
        # Aplicar filtros de data
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_comuns &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_comuns &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        # Aplicar filtro de centro de custo
        if centro_custo_filtro:
            filtros_itens_comuns &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        # Aplicar filtro de ID
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_comuns &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Filtros específicos para cada categoria
        filtros_itens_concluidos = filtros_itens_comuns & (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(solicitacao__concluido=True)
        )
        
        filtros_itens_em_processo = filtros_itens_comuns & (
            (
                Q(solicitacao__status_gestor=SolicitacaoReembolso.STATUS_APROVADO, solicitacao__concluido=False) &
                ~Q(solicitacao__status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
            ) | Q(
                solicitacao__status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                solicitacao__pago=False,
                solicitacao__concluido=False
            )
        )
        
        filtros_itens_rejeitados = filtros_itens_comuns & Q(
            solicitacao__status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
        )
        
        # Calcular totais baseados nos itens
        total_concluido = ItemReembolso.objects.filter(filtros_itens_concluidos).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        total_em_processo = ItemReembolso.objects.filter(filtros_itens_em_processo).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        total_rejeitado = ItemReembolso.objects.filter(filtros_itens_rejeitados).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        # Contagem de solicitações distintas por categoria (não itens)
        count_concluido = ItemReembolso.objects.filter(filtros_itens_concluidos).values('solicitacao').distinct().count()
        count_em_processo = ItemReembolso.objects.filter(filtros_itens_em_processo).values('solicitacao').distinct().count()
        count_rejeitado = ItemReembolso.objects.filter(filtros_itens_rejeitados).values('solicitacao').distinct().count()
    else:
        # Comportamento padrão: calcular baseado nas solicitações
        total_concluido = queryset_concluidos.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        total_em_processo = queryset_em_processo.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        total_rejeitado = queryset_rejeitados.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        # Contagem por categoria
        count_concluido = queryset_concluidos.count()
        count_em_processo = queryset_em_processo.count()
        count_rejeitado = queryset_rejeitados.count()
    
    # Calcular quantos foram pagos por área (centro de custo)
    # Considerar apenas reembolsos concluídos que foram pagos (pago=True)
    filtros_pagos_por_area = filtros_comuns & Q(
        pago=True,
        status=SolicitacaoReembolso.STATUS_CONCLUIDO
    ) | Q(
        pago=True,
        concluido=True
    )
    
    if tipo_despesa_filtro:
        # Se houver filtro de tipo de despesa, usar itens
        filtros_itens_pagos = Q(
            solicitacao__pago=True,
            tipo_despesa=tipo_despesa_filtro
        ) & (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
            Q(solicitacao__concluido=True)
        )
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_pagos &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_pagos &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens_pagos &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_pagos &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        pagos_por_area = ItemReembolso.objects.filter(
            filtros_itens_pagos
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
    else:
        pagos_por_area = SolicitacaoReembolso.objects.filter(
            filtros_pagos_por_area
        ).values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
    
    pagos_por_area_formatado = []
    for item in pagos_por_area:
        centro_label = dict(CENTROS_CUSTO).get(
            item.get('centro_custo') or item.get('solicitacao__centro_custo'), 
            item.get('centro_custo') or item.get('solicitacao__centro_custo')
        )
        pagos_por_area_formatado.append({
            'centro': centro_label,
            'valor': float(item['total']),
            'count': item['count']
        })
    
    # Gastos por tipo de despesa (usando itens)
    # Construir filtros para ItemReembolso usando relacionamento solicitacao__
    filtros_itens_tipo = Q()
    
    # Aplicar filtros de data via relacionamento
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_itens_tipo &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_itens_tipo &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de status - se não especificado, mostrar apenas concluídos (comportamento padrão)
    if status_filtro and status_filtro != 'TODOS':
        filtros_itens_tipo &= Q(solicitacao__status=status_filtro)
    else:
        # Comportamento padrão: mostrar apenas concluídos para gastos por tipo
        filtros_itens_tipo &= (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
            Q(solicitacao__concluido=True)
        )
    
    # Filtro de centro de custo via relacionamento
    if centro_custo_filtro:
        filtros_itens_tipo &= Q(solicitacao__centro_custo=centro_custo_filtro)
    
    # Filtro de tipo de despesa (campo direto de ItemReembolso)
    if tipo_despesa_filtro:
        filtros_itens_tipo &= Q(tipo_despesa=tipo_despesa_filtro)
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_itens_tipo &= Q(solicitacao__pk=id_valor)
        except ValueError:
            pass
    
    gastos_por_tipo = ItemReembolso.objects.filter(
        filtros_itens_tipo
    ).values('tipo_despesa').annotate(
        total=Sum('valor')
    ).order_by('-total')
    
    tipos_labels = _tipos_despesa_labels()
    gastos_por_tipo_formatado = []
    for item in gastos_por_tipo:
        gastos_por_tipo_formatado.append({
            'tipo': tipos_labels.get(item['tipo_despesa'], item['tipo_despesa']),
            'valor': float(item['total'])
        })
    
    # Gastos por centro de custo
    # Se houver filtro de tipo de despesa, calcular baseado nos itens
    if tipo_despesa_filtro:
        # Usar ItemReembolso para calcular gastos por centro de custo do tipo específico
        filtros_itens_centro = Q()
        
        # Aplicar filtros de data via relacionamento
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_centro &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_centro &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        # Filtro de status
        if status_filtro and status_filtro != 'TODOS':
            filtros_itens_centro &= Q(solicitacao__status=status_filtro)
        else:
            # Comportamento padrão: mostrar apenas concluídos para gastos por centro
            filtros_itens_centro &= (
                Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
                Q(solicitacao__concluido=True)
            )
        
        # Filtro de centro de custo via relacionamento
        if centro_custo_filtro:
            filtros_itens_centro &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        # Filtro de tipo de despesa (obrigatório neste caso)
        filtros_itens_centro &= Q(tipo_despesa=tipo_despesa_filtro)
        
        # Filtro de ID
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_centro &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Agrupar por centro de custo e somar valores dos itens
        gastos_por_centro = ItemReembolso.objects.filter(
            filtros_itens_centro
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor')
        ).order_by('-total')
        
        gastos_por_centro_formatado = []
        for item in gastos_por_centro:
            centro_label = dict(CENTROS_CUSTO).get(item['solicitacao__centro_custo'], item['solicitacao__centro_custo'])
            gastos_por_centro_formatado.append({
                'centro': centro_label,
                'valor': float(item['total'])
            })
    else:
        # Comportamento padrão: calcular baseado nas solicitações concluídas
        gastos_por_centro = queryset_concluidos.values('centro_custo').annotate(
            total=Sum('valor_total')
        ).order_by('-total')
        
        gastos_por_centro_formatado = []
        for item in gastos_por_centro:
            centro_label = dict(CENTROS_CUSTO).get(item['centro_custo'], item['centro_custo'])
            gastos_por_centro_formatado.append({
                'centro': centro_label,
                'valor': float(item['total'])
            })
    
    # Reembolsos por mês (últimos 12 meses ou conforme filtro de data)
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            doze_meses_atras = timezone.make_aware(datetime.combine(data_inicio_obj, datetime.min.time()))
        except ValueError:
            doze_meses_atras = timezone.now() - timedelta(days=365)
    else:
        doze_meses_atras = timezone.now() - timedelta(days=365)
    
    # Reembolsos por mês - combinar todas as categorias
    from django.db.models import F
    reembolsos_por_mes = SolicitacaoReembolso.objects.filter(
        Q(criado_em__gte=doze_meses_atras) & filtros_comuns
    ).annotate(
        mes=TruncMonth('criado_em')
    ).values('mes').annotate(
        total=Count('id'),
        valor_concluido=Sum('valor_total', filter=(
            Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
        )),
        valor_em_processo=Sum('valor_total', filter=(
            (
                (Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
                 ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)) |
                Q(status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, pago=False, concluido=False)
            )
            & _q_excluir_solicitacao_ja_concluida()
        )),
        valor_rejeitado=Sum('valor_total', filter=Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO))
    ).order_by('mes')
    
    reembolsos_por_mes_formatado = []
    for item in reembolsos_por_mes:
        mes_brasil = localtime(item['mes']).strftime('%m/%Y') if item['mes'] else ''
        reembolsos_por_mes_formatado.append({
            'mes': mes_brasil,
            'total': item['total'],
            'valor_concluido': float(item['valor_concluido'] or 0),
            'valor_em_processo': float(item['valor_em_processo'] or 0),
            'valor_rejeitado': float(item['valor_rejeitado'] or 0)
        })
    
    # Paginação para Reembolsos por Mês (5 por página)
    page_mes = request.GET.get('page_mes', 1)
    paginator_mes = Paginator(reembolsos_por_mes_formatado, 5)
    page_obj_mes = paginator_mes.get_page(page_mes)
    
    # Função helper para construir URL sem um filtro específico
    def get_url_without_filter(exclude_param):
        params = {}
        if data_inicio and exclude_param != 'data_inicio':
            params['data_inicio'] = data_inicio
        if data_fim and exclude_param != 'data_fim':
            params['data_fim'] = data_fim
        if status_filtro and exclude_param != 'status':
            params['status'] = status_filtro
        if centro_custo_filtro and exclude_param != 'centro_custo':
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro and exclude_param != 'tipo_despesa':
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro and exclude_param != 'id':
            params['id'] = id_filtro
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # Labels para os filtros - usar os nomes do STATUS_CHOICES
    status_labels = dict(SolicitacaoReembolso.STATUS_CHOICES)
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    
    # Construir URLs de paginação mantendo filtros
    def build_pagination_url(page_mes=None):
        params = {}
        if data_inicio:
            params['data_inicio'] = data_inicio
        if data_fim:
            params['data_fim'] = data_fim
        if status_filtro:
            params['status'] = status_filtro
        if centro_custo_filtro:
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro:
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro:
            params['id'] = id_filtro
        if page_mes:
            params['page_mes'] = page_mes
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # URLs de paginação
    pagination_urls = {
        'first': build_pagination_url(1) if page_obj_mes.has_other_pages() else '',
        'prev': build_pagination_url(page_obj_mes.previous_page_number) if page_obj_mes.has_previous() else '',
        'next': build_pagination_url(page_obj_mes.next_page_number) if page_obj_mes.has_next() else '',
        'last': build_pagination_url(page_obj_mes.paginator.num_pages) if page_obj_mes.has_other_pages() else '',
    }
    
    # Construir lista de badges de filtros ativos
    active_filter_badges = []
    if data_inicio:
        active_filter_badges.append({
            'label': f'Data Início: {data_inicio}',
            'remove_url': get_url_without_filter('data_inicio')
        })
    if data_fim:
        active_filter_badges.append({
            'label': f'Data Fim: {data_fim}',
            'remove_url': get_url_without_filter('data_fim')
        })
    if status_filtro:
        active_filter_badges.append({
            'label': f'Status: {status_labels.get(status_filtro, status_filtro)}',
            'remove_url': get_url_without_filter('status')
        })
    if centro_custo_filtro:
        active_filter_badges.append({
            'label': f'Centro de Custo: {centro_labels.get(centro_custo_filtro, centro_custo_filtro)}',
            'remove_url': get_url_without_filter('centro_custo')
        })
    if tipo_despesa_filtro:
        active_filter_badges.append({
            'label': f'Tipo de Despesa: {tipo_labels.get(tipo_despesa_filtro, tipo_despesa_filtro)}',
            'remove_url': get_url_without_filter('tipo_despesa')
        })
    if id_filtro:
        active_filter_badges.append({
            'label': f'ID: #{id_filtro}',
            'remove_url': get_url_without_filter('id')
        })
    
    # Últimos reembolsos aprovados (ordenados por data de aprovação do gestor admin)
    ultimos_aprovados = SolicitacaoReembolso.objects.filter(
        status=SolicitacaoReembolso.STATUS_APROVADO,
        aprovado_em_gestor_admin__isnull=False,
        concluido=True
    ).select_related('user', 'aprovado_por_gestor_admin').order_by('-aprovado_em_gestor_admin')[:10]
    
    # Últimos reembolsos rejeitados (ordenados por data de rejeição do gestor admin)
    ultimos_rejeitados = SolicitacaoReembolso.objects.filter(
        status=SolicitacaoReembolso.STATUS_REJEITADO,
        aprovado_em_gestor_admin__isnull=False,
        concluido=True
    ).select_related('user', 'aprovado_por_gestor_admin').order_by('-aprovado_em_gestor_admin')[:10]
    
    # Preparar dados dos últimos aprovados
    ultimos_aprovados_list = []
    for sol in ultimos_aprovados:
        try:
            perfil = PerfilSolicitante.objects.get(user=sol.user)
            nome_solicitante = perfil.nome_solicitante or sol.user.get_full_name() or sol.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = sol.user.get_full_name() or sol.user.email
        
        ultimos_aprovados_list.append({
            'id': sol.pk,
            'solicitante': nome_solicitante,
            'valor_total': float(sol.valor_total),
            'centro_custo': sol.centro_custo,
            'data_aprovacao': sol.aprovado_em_gestor_admin,
            'aprovado_por': sol.aprovado_por_gestor_admin.get_full_name() if sol.aprovado_por_gestor_admin else 'N/A',
        })
    
    # Preparar dados dos últimos rejeitados
    ultimos_rejeitados_list = []
    for sol in ultimos_rejeitados:
        try:
            perfil = PerfilSolicitante.objects.get(user=sol.user)
            nome_solicitante = perfil.nome_solicitante or sol.user.get_full_name() or sol.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = sol.user.get_full_name() or sol.user.email
        
        ultimos_rejeitados_list.append({
            'id': sol.pk,
            'solicitante': nome_solicitante,
            'valor_total': float(sol.valor_total),
            'centro_custo': sol.centro_custo,
            'data_rejeicao': sol.aprovado_em_gestor_admin,
            'rejeitado_por': sol.aprovado_por_gestor_admin.get_full_name() if sol.aprovado_por_gestor_admin else 'N/A',
            'motivo': sol.motivo_rejeicao_gestor_admin or 'Não informado',
        })
    
    # Estatísticas detalhadas por área (centro de custo)
    # Concluídos por área
    if tipo_despesa_filtro:
        concluidos_por_area = ItemReembolso.objects.filter(
            filtros_itens_concluidos
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
        
        rejeitados_por_area = ItemReembolso.objects.filter(
            filtros_itens_rejeitados
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
        
        em_processo_por_area = ItemReembolso.objects.filter(
            filtros_itens_em_processo
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
    else:
        concluidos_por_area = queryset_concluidos.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
        
        rejeitados_por_area = queryset_rejeitados.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
        
        em_processo_por_area = queryset_em_processo.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
    
    # Formatar dados por área
    estatisticas_por_area = []
    todas_areas = set()
    
    # Coletar todas as áreas
    for item in concluidos_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    for item in rejeitados_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    for item in em_processo_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    
    # Criar dicionários para busca rápida
    concluidos_dict = {}
    for item in concluidos_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        concluidos_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    rejeitados_dict = {}
    for item in rejeitados_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        rejeitados_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    em_processo_dict = {}
    for item in em_processo_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        em_processo_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    # Montar lista completa de estatísticas por área
    for centro in todas_areas:
        centro_label = centro_labels.get(centro, centro)
        concluido = concluidos_dict.get(centro, {'total': 0, 'count': 0})
        rejeitado = rejeitados_dict.get(centro, {'total': 0, 'count': 0})
        em_processo = em_processo_dict.get(centro, {'total': 0, 'count': 0})
        
        total_geral = concluido['total'] + rejeitado['total'] + em_processo['total']
        count_geral = concluido['count'] + rejeitado['count'] + em_processo['count']
        
        estatisticas_por_area.append({
            'centro': centro,
            'centro_label': centro_label,
            'concluido_total': concluido['total'],
            'concluido_count': concluido['count'],
            'rejeitado_total': rejeitado['total'],
            'rejeitado_count': rejeitado['count'],
            'em_processo_total': em_processo['total'],
            'em_processo_count': em_processo['count'],
            'total_geral': total_geral,
            'count_geral': count_geral,
        })
    
    # Ordenar por total geral (maior primeiro)
    estatisticas_por_area.sort(key=lambda x: x['total_geral'], reverse=True)
    
    # Dados para gráficos (JSON)
    areas_labels = [item['centro_label'] for item in estatisticas_por_area]
    areas_concluidos = [item['concluido_total'] for item in estatisticas_por_area]
    areas_rejeitados = [item['rejeitado_total'] for item in estatisticas_por_area]
    areas_em_processo = [item['em_processo_total'] for item in estatisticas_por_area]
    areas_concluidos_count = [item['concluido_count'] for item in estatisticas_por_area]
    areas_rejeitados_count = [item['rejeitado_count'] for item in estatisticas_por_area]
    
    # Dados para gráfico de linha (reembolsos por mês)
    meses_labels = [item['mes'] for item in reembolsos_por_mes_formatado]
    meses_concluidos = [item['valor_concluido'] for item in reembolsos_por_mes_formatado]
    meses_rejeitados = [item['valor_rejeitado'] for item in reembolsos_por_mes_formatado]
    meses_em_processo = [item['valor_em_processo'] for item in reembolsos_por_mes_formatado]
    
    # Dados para gráfico de pizza (gastos por tipo)
    tipos_labels_chart = [item['tipo'] for item in gastos_por_tipo_formatado]
    tipos_valores = [item['valor'] for item in gastos_por_tipo_formatado]
    
    # Dados para gráfico de Top Áreas por Tipo de Despesa
    # Agregar gastos por centro de custo e tipo de despesa
    gastos_por_area_tipo = ItemReembolso.objects.filter(
        filtros_itens_tipo
    ).values('solicitacao__centro_custo', 'tipo_despesa').annotate(
        total=Sum('valor')
    ).order_by('solicitacao__centro_custo', '-total')
    
    # Organizar dados por área
    areas_por_tipo = {}
    centros_custo_dict = dict(CENTROS_CUSTO)
    
    for item in gastos_por_area_tipo:
        centro_custo = item['solicitacao__centro_custo']
        tipo_despesa = item['tipo_despesa']
        total = float(item['total'])
        
        if centro_custo not in areas_por_tipo:
            areas_por_tipo[centro_custo] = {}
        
        tipo_label = tipos_labels.get(tipo_despesa, tipo_despesa)
        if tipo_label not in areas_por_tipo[centro_custo]:
            areas_por_tipo[centro_custo][tipo_label] = 0
        areas_por_tipo[centro_custo][tipo_label] += total
    
    # Preparar dados para o gráfico: top áreas e seus tipos de despesa
    areas_tipo_despesa_formatado = []
    for centro_custo, tipos in areas_por_tipo.items():
        centro_label = centros_custo_dict.get(centro_custo, centro_custo)
        total_area = sum(tipos.values())
        areas_tipo_despesa_formatado.append({
            'centro_custo': centro_custo,
            'centro_label': centro_label,
            'tipos': tipos,
            'total': total_area
        })
    
    # Ordenar por total e pegar top 10
    areas_tipo_despesa_formatado.sort(key=lambda x: x['total'], reverse=True)
    areas_tipo_despesa_formatado = areas_tipo_despesa_formatado[:10]
    
    # Calcular métricas de gestão (KPIs)
    total_geral_valor = total_concluido + total_em_processo + total_rejeitado
    total_geral_count = count_concluido + count_em_processo + count_rejeitado
    
    # Taxa de aprovação e rejeição
    taxa_aprovacao = (count_concluido / total_geral_count * 100) if total_geral_count > 0 else 0
    taxa_rejeicao = (count_rejeitado / total_geral_count * 100) if total_geral_count > 0 else 0
    taxa_em_processo = (count_em_processo / total_geral_count * 100) if total_geral_count > 0 else 0
    
    # Adicionar taxas e percentuais às estatísticas por área
    for area in estatisticas_por_area:
        total_area = area['count_geral']
        if total_area > 0:
            area['taxa_aprovacao'] = round((area['concluido_count'] / total_area * 100), 2)
            area['taxa_rejeicao'] = round((area['rejeitado_count'] / total_area * 100), 2)
            area['taxa_em_processo'] = round((area['em_processo_count'] / total_area * 100), 2)
        else:
            area['taxa_aprovacao'] = 0
            area['taxa_rejeicao'] = 0
            area['taxa_em_processo'] = 0
    
    # Rankings (apenas áreas com dados)
    area_mais_concluidos = None
    area_mais_rejeitados = None
    area_maior_taxa_rejeicao = None
    
    if estatisticas_por_area:
        areas_com_concluidos = [a for a in estatisticas_por_area if a['concluido_count'] > 0]
        areas_com_rejeitados = [a for a in estatisticas_por_area if a['rejeitado_count'] > 0]
        areas_com_taxa = [a for a in estatisticas_por_area if a['taxa_rejeicao'] > 0]
        
        if areas_com_concluidos:
            area_mais_concluidos = max(areas_com_concluidos, key=lambda x: x['concluido_count'])
        if areas_com_rejeitados:
            area_mais_rejeitados = max(areas_com_rejeitados, key=lambda x: x['rejeitado_count'])
        if areas_com_taxa:
            area_maior_taxa_rejeicao = max(areas_com_taxa, key=lambda x: x['taxa_rejeicao'])
    
    # Ordenar áreas por diferentes critérios para tabelas
    areas_ordenadas_concluidos = sorted(estatisticas_por_area, key=lambda x: x['concluido_count'], reverse=True)
    areas_ordenadas_rejeitados = sorted(estatisticas_por_area, key=lambda x: x['rejeitado_count'], reverse=True)
    areas_ordenadas_taxa_rejeicao = sorted(estatisticas_por_area, key=lambda x: x['taxa_rejeicao'], reverse=True)
    
    # Dados adicionais para gráficos avançados
    # Comparação de custos médios por centro
    custos_medios_por_centro = []
    for area in estatisticas_por_area:
        if area['count_geral'] > 0:
            custo_medio = area['total_geral'] / area['count_geral']
            custos_medios_por_centro.append({
                'centro': area['centro_label'],
                'custo_medio': float(custo_medio),
                'total': area['total_geral'],
                'count': area['count_geral']
            })
    
    # Ordenar por custo médio
    custos_medios_por_centro.sort(key=lambda x: x['custo_medio'], reverse=True)
    
    # Dados para gráfico de radar (performance por área)
    radar_labels = [item['centro_label'] for item in estatisticas_por_area[:10]]  # Top 10 áreas
    radar_data_concluidos = [item['taxa_aprovacao'] for item in estatisticas_por_area[:10]]
    radar_data_rejeitados = [item['taxa_rejeicao'] for item in estatisticas_por_area[:10]]
    
    # Dados para gráfico de barras empilhadas (status por centro)
    stacked_centros = [item['centro_label'] for item in estatisticas_por_area[:15]]  # Top 15
    stacked_concluidos = [item['concluido_total'] for item in estatisticas_por_area[:15]]
    stacked_em_processo = [item['em_processo_total'] for item in estatisticas_por_area[:15]]
    stacked_rejeitados = [item['rejeitado_total'] for item in estatisticas_por_area[:15]]
    
    # Dados para gráfico de diferença de custos entre centros
    diferenca_custos = []
    if len(custos_medios_por_centro) > 1:
        custo_max = max(custos_medios_por_centro, key=lambda x: x['custo_medio'])['custo_medio']
        for item in custos_medios_por_centro:
            diferenca = custo_max - item['custo_medio']
            diferenca_custos.append({
                'centro': item['centro'],
                'diferenca': float(diferenca),
                'custo_medio': item['custo_medio']
            })
    
    context = {
        'total_concluido': float(total_concluido),
        'total_em_processo': float(total_em_processo),
        'total_rejeitado': float(total_rejeitado),
        'count_concluido': count_concluido,
        'count_em_processo': count_em_processo,
        'count_rejeitado': count_rejeitado,
        'pagos_por_area': pagos_por_area_formatado,
        'gastos_por_tipo': gastos_por_tipo_formatado,
        'gastos_por_centro': gastos_por_centro_formatado,
        'reembolsos_por_mes': page_obj_mes,
        'page_obj_mes': page_obj_mes,
        'ultimos_aprovados': ultimos_aprovados_list,
        'ultimos_rejeitados': ultimos_rejeitados_list,
        # Filtros atuais
        'filtros': {
            'data_inicio': data_inicio,
            'data_fim': data_fim,
            'status': status_filtro,
            'centro_custo': centro_custo_filtro,
            'tipo_despesa': tipo_despesa_filtro,
            'id': id_filtro,
        },
        # Labels para exibição
        'status_label': status_labels.get(status_filtro, ''),
        'centro_label': centro_labels.get(centro_custo_filtro, ''),
        'tipo_label': tipo_labels.get(tipo_despesa_filtro, ''),
        # Badges de filtros ativos
        'active_filter_badges': active_filter_badges,
        # URLs de paginação
        'pagination_urls': pagination_urls,
        # Opções para os selects
        'centros_custo': CENTROS_CUSTO,
        'tipos_despesa': _tipos_despesa_choices(ativos_apenas=False),
        'status_choices': [
            ('', 'Todos'),
            ('concluido', 'Concluído'),
            ('em_processo', 'Em Processo'),
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aguardando Pagamento'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando Assinaturas'),
        ],
        # Estatísticas por área
        'estatisticas_por_area': estatisticas_por_area,
        # Dados para gráficos (JSON)
        'areas_labels_json': json.dumps(areas_labels),
        'areas_concluidos_json': json.dumps(areas_concluidos),
        'areas_rejeitados_json': json.dumps(areas_rejeitados),
        'areas_em_processo_json': json.dumps(areas_em_processo),
        'areas_concluidos_count_json': json.dumps(areas_concluidos_count),
        'areas_rejeitados_count_json': json.dumps(areas_rejeitados_count),
        'meses_labels_json': json.dumps(meses_labels),
        'meses_concluidos_json': json.dumps(meses_concluidos),
        'meses_rejeitados_json': json.dumps(meses_rejeitados),
        'meses_em_processo_json': json.dumps(meses_em_processo),
        'tipos_labels_json': json.dumps(tipos_labels_chart),
        'tipos_valores_json': json.dumps(tipos_valores),
        # Dados para gráfico de Top Áreas por Tipo de Despesa
        'areas_tipo_despesa_json': json.dumps(areas_tipo_despesa_formatado),
        # Métricas de gestão (KPIs)
        'total_geral_valor': float(total_geral_valor),
        'total_geral_count': total_geral_count,
        'taxa_aprovacao': round(taxa_aprovacao, 2),
        'taxa_rejeicao': round(taxa_rejeicao, 2),
        'taxa_em_processo': round(taxa_em_processo, 2),
        # Rankings
        'area_mais_concluidos': area_mais_concluidos,
        'area_mais_rejeitados': area_mais_rejeitados,
        'area_maior_taxa_rejeicao': area_maior_taxa_rejeicao,
        # Áreas ordenadas para tabelas
        'areas_ordenadas_concluidos': areas_ordenadas_concluidos,
        'areas_ordenadas_rejeitados': areas_ordenadas_rejeitados,
        'areas_ordenadas_taxa_rejeicao': areas_ordenadas_taxa_rejeicao,
        # Áreas ordenadas em JSON para JavaScript
        'areas_ordenadas_concluidos_json': json.dumps(areas_ordenadas_concluidos),
        'areas_ordenadas_rejeitados_json': json.dumps(areas_ordenadas_rejeitados),
        'areas_ordenadas_taxa_rejeicao_json': json.dumps(areas_ordenadas_taxa_rejeicao),
        # Estatísticas por área para gráficos
        'estatisticas_por_area_json': json.dumps(estatisticas_por_area),
        # Dados para gráficos avançados
        'custos_medios_por_centro': custos_medios_por_centro,
        'diferenca_custos': diferenca_custos,
        'radar_labels_json': json.dumps(radar_labels),
        'radar_data_concluidos_json': json.dumps(radar_data_concluidos),
        'radar_data_rejeitados_json': json.dumps(radar_data_rejeitados),
        'stacked_centros_json': json.dumps(stacked_centros),
        'stacked_concluidos_json': json.dumps(stacked_concluidos),
        'stacked_em_processo_json': json.dumps(stacked_em_processo),
        'stacked_rejeitados_json': json.dumps(stacked_rejeitados),
        'custos_medios_labels_json': json.dumps([item['centro'] for item in custos_medios_por_centro]),
        'custos_medios_valores_json': json.dumps([item['custo_medio'] for item in custos_medios_por_centro]),
        'diferenca_custos_labels_json': json.dumps([item['centro'] for item in diferenca_custos]),
        'diferenca_custos_valores_json': json.dumps([item['diferenca'] for item in diferenca_custos]),
    }
    
    return render(request, "intra/dashboard_gestor.html", context)


@login_required
def dashboard_export_pptx(request):
    """
    Recebe via POST um JSON com:
      - titulo_capa (str)
      - subtitulo_capa (str)
      - charts: [{ "title": str, "image_data_url": "data:image/png;base64,..."}]
    Gera um PPTX com uma capa e um slide por gráfico (somente os selecionados).
    """
    import json
    from io import BytesIO
    from datetime import datetime
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except Exception:
        return HttpResponse("Biblioteca python-pptx não está instalada no servidor.", status=500)

    if request.method != "POST":
        return HttpResponse(status=405)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponse("Requisição inválida", status=400)

    charts = payload.get("charts", [])
    titulo_capa = payload.get("titulo_capa") or "Dashboard de Reembolsos"
    subtitulo_capa = payload.get("subtitulo_capa") or datetime.now().strftime("%d/%m/%Y %H:%M")

    prs = Presentation()
    # Capa
    try:
        title_slide_layout = prs.slide_layouts[0]  # Title
    except Exception:
        title_slide_layout = prs.slide_layouts[6]  # Blank
    slide = prs.slides.add_slide(title_slide_layout)
    if hasattr(slide.shapes, "title") and slide.shapes.title:
        slide.shapes.title.text = titulo_capa
        if slide.placeholders and len(slide.placeholders) > 1:
            try:
                slide.placeholders[1].text = subtitulo_capa
            except Exception:
                pass
    else:
        # Fallback em layout em branco
        tx_box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
        tx_box.text_frame.text = titulo_capa
        sub_box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1))
        sub_box.text_frame.text = subtitulo_capa

    # Um slide por gráfico
    for chart in charts:
        title = (chart.get("title") or "Gráfico").strip()
        data_url = chart.get("image_data_url") or ""
        if not data_url.startswith("data:image"):
            # Ignorar entradas inválidas
            continue
        try:
            header, b64data = data_url.split(",", 1)
        except ValueError:
            continue
        import base64
        try:
            image_bytes = base64.b64decode(b64data)
        except Exception:
            continue

        slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank
        # Título
        tx = slide.shapes.add_textbox(Inches(0.8), Inches(0.5), Inches(8.4), Inches(0.6))
        tf = tx.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        run = p.add_run()
        run.text = title
        try:
            run.font.size = Pt(20)
            run.font.bold = True
        except Exception:
            pass
        # Imagem centralizada
        img_stream = BytesIO(image_bytes)
        left = Inches(0.75)
        top = Inches(1.2)
        width = Inches(8.0)
        slide.shapes.add_picture(img_stream, left, top, width=width)

    # Retornar PPTX
    out = BytesIO()
    prs.save(out)
    out.seek(0)
    filename = f"dashboard_reembolsos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pptx"
    response = HttpResponse(
        out.read(),
        content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response

def _querysets_dashboard_export(filtros):
    """Monta os querysets do dashboard a partir dos filtros enviados no export Excel."""
    data_inicio = (filtros.get("data_inicio") or "").strip()
    data_fim = (filtros.get("data_fim") or "").strip()
    status_filtro = (filtros.get("status") or "").strip()
    centro_custo_filtro = (filtros.get("centro_custo") or "").strip()
    tipo_despesa_filtro = (filtros.get("tipo_despesa") or "").strip()
    id_filtro = (filtros.get("id") or "").strip()

    filtros_comuns = Q()
    if id_filtro:
        try:
            filtros_comuns &= Q(pk=int(id_filtro))
        except (TypeError, ValueError):
            pass
    if data_inicio:
        try:
            filtros_comuns &= Q(criado_em__date__gte=datetime.strptime(data_inicio, "%Y-%m-%d").date())
        except ValueError:
            pass
    if data_fim:
        try:
            filtros_comuns &= Q(criado_em__date__lte=datetime.strptime(data_fim, "%Y-%m-%d").date())
        except ValueError:
            pass
    if centro_custo_filtro:
        filtros_comuns &= Q(centro_custo=centro_custo_filtro)
    if tipo_despesa_filtro:
        ids_tipo = ItemReembolso.objects.filter(tipo_despesa=tipo_despesa_filtro).values_list(
            "solicitacao_id", flat=True
        )
        filtros_comuns &= Q(pk__in=ids_tipo)

    filtros_concluidos = filtros_comuns & (
        Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
    )
    filtros_em_processo = filtros_comuns & (
        (
            Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False)
            & ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
        )
        | Q(
            status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            pago=False,
            concluido=False,
        )
    ) & _q_excluir_solicitacao_ja_concluida()
    filtros_rejeitados = filtros_comuns & Q(
        status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
    )

    if status_filtro:
        if status_filtro in ("concluido", SolicitacaoReembolso.STATUS_CONCLUIDO):
            filtros_em_processo = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])
        elif status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
            filtros_concluidos = Q(pk__in=[])
            filtros_em_processo = Q(pk__in=[])
        elif status_filtro in [
            SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO,
            SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS,
        ]:
            filtros_em_processo = (
                filtros_comuns
                & Q(status=status_filtro, concluido=False)
                & _q_excluir_solicitacao_ja_concluida()
            )
            filtros_concluidos = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])

    queryset = SolicitacaoReembolso.objects.filter(
        filtros_concluidos | filtros_em_processo | filtros_rejeitados
    ).select_related("user", "user__perfil_solicitante").prefetch_related("itens").order_by("-criado_em")
    return queryset, tipo_despesa_filtro


def _linhas_export_dashboard(queryset, tipo_despesa_filtro=""):
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    solicitacoes_rows = []
    itens_rows = []

    def _fmt_dt(valor):
        if not valor:
            return ""
        try:
            return localtime(valor).strftime("%d/%m/%Y %H:%M")
        except Exception:
            return valor.strftime("%d/%m/%Y %H:%M") if hasattr(valor, "strftime") else str(valor)

    def _fmt_date(valor):
        if not valor:
            return ""
        return valor.strftime("%d/%m/%Y")

    for sol in queryset:
        perfil = getattr(sol.user, "perfil_solicitante", None)
        nome = ""
        if perfil and getattr(perfil, "nome_solicitante", None):
            nome = perfil.nome_solicitante
        else:
            nome = sol.user.get_full_name() or sol.user.email or ""
        centro = centro_labels.get(sol.centro_custo, sol.centro_custo or "")
        status_desc = STATUS_ADMIN_LABELS.get(_get_status_descritivo(sol), sol.get_status_display())
        solicitacoes_rows.append([
            sol.pk,
            nome,
            centro,
            sol.get_status_display(),
            status_desc,
            float(sol.valor_total or 0),
            "Sim" if sol.pago else "Não",
            "Sim" if sol.concluido else "Não",
            _fmt_dt(sol.criado_em),
            _fmt_dt(sol.concluido_em),
            sol.get_forma_pagamento_display() if sol.forma_pagamento else "",
        ])
        for item in sol.itens.all():
            if tipo_despesa_filtro and item.tipo_despesa != tipo_despesa_filtro:
                continue
            itens_rows.append([
                sol.pk,
                nome,
                centro,
                sol.get_status_display(),
                tipo_labels.get(item.tipo_despesa, item.tipo_despesa or ""),
                item.cod_despesa or "",
                _fmt_date(item.data_despesa),
                (item.descricao or "").strip(),
                float(item.valor or 0),
                float(item.km) if item.km is not None else "",
            ])
    return solicitacoes_rows, itens_rows


@login_required
def dashboard_export_excel(request):
    """
    Gera um XLSX com dashboards (gráficos nativos) e abas de dados no formato planilha/CSV.
    Recebe via POST o recorte atual do dashboard (KPIs, áreas, tipos, meses e filtros).
    """
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return HttpResponse(status=405)

    try:
        from .excel_dashboard import gerar_excel_dashboard
    except Exception:
        return HttpResponse("Biblioteca openpyxl não está instalada no servidor.", status=500)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponse("Requisição inválida", status=400)

    filtros = payload.get("filtros") or {}
    kpis = payload.get("kpis") or {}
    insights = payload.get("insights") or {}
    areas = payload.get("areas") or []
    tipos = payload.get("tipos") or {"labels": [], "valores": []}
    meses = payload.get("meses") or {"labels": [], "concluidos": [], "em_processo": [], "rejeitados": []}

    queryset, tipo_despesa_filtro = _querysets_dashboard_export(filtros)
    solicitacoes_rows, itens_rows = _linhas_export_dashboard(queryset, tipo_despesa_filtro)

    agora = localtime(timezone.now())
    out = gerar_excel_dashboard(
        kpis=kpis,
        filtros=payload.get("filtros_label") or {},
        insights=insights,
        areas=areas,
        tipos=tipos,
        meses=meses,
        solicitacoes_rows=solicitacoes_rows,
        itens_rows=itens_rows,
        gerado_em=agora.strftime("%d/%m/%Y %H:%M"),
    )
    filename = f"dashboard_reembolsos_{agora.strftime('%Y%m%d_%H%M%S')}.xlsx"
    response = HttpResponse(
        out.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
def dashboard_solicitacoes_json(request):
    """Retorna solicitações filtradas por status em JSON para o modal do dashboard."""
    if not _is_gestor(request.user):
        return JsonResponse({"error": "Acesso restrito a Gestores Administrativos."}, status=403)
    
    status_type = request.GET.get('status_type', 'total')  # total, concluidos, em_processo, rejeitados
    
    # Capturar filtros do GET (mesmos filtros do dashboard)
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    
    # Construir filtros comuns
    filtros_comuns = Q()
    
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_comuns &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_comuns &= Q(centro_custo=centro_custo_filtro)
    
    # Aplicar filtro de tipo de despesa via itens
    if tipo_despesa_filtro:
        filtros_itens = Q(tipo_despesa=tipo_despesa_filtro)
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        if centro_custo_filtro:
            filtros_itens &= Q(solicitacao__centro_custo=centro_custo_filtro)
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        filtros_comuns &= Q(pk__in=solicitacoes_ids)
    
    # Construir filtros específicos por status
    if status_type == 'concluidos':
        filtros = filtros_comuns & (
            Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
        )
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-concluido_em', '-criado_em')
    elif status_type == 'em_processo':
        filtros = filtros_comuns & (
            (
                Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
                ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
            ) | Q(
                status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                pago=False,
                concluido=False
            )
        ) & _q_excluir_solicitacao_ja_concluida()
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-criado_em')
    elif status_type == 'rejeitados':
        filtros = filtros_comuns & Q(
            status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
        )
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-aprovado_em_gestor_admin', '-criado_em')
    else:  # total
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros_comuns).order_by('-criado_em')
    
    # Paginação - 10 por página
    page_number = request.GET.get('page', 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    
    paginator = Paginator(queryset, 10)
    try:
        page_obj = paginator.get_page(page_number)
    except:
        page_obj = paginator.get_page(1)
    
    # Serializar dados
    solicitacoes = []
    for sol in page_obj:
        perfil = sol.user.perfil_solicitante if hasattr(sol.user, 'perfil_solicitante') else None
        nome_solicitante = perfil.nome_solicitante if perfil else sol.user.get_full_name() or sol.user.email
        
        # Converter datas para timezone local (como feito em outras views)
        criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        aprovado_em_gestor_admin_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        
        # Determinar data apropriada
        if status_type == 'concluidos':
            if concluido_em_brasilia:
                data_exibicao = concluido_em_brasilia.strftime("%d/%m/%Y %H:%M")
            elif criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        elif status_type == 'rejeitados':
            if aprovado_em_gestor_admin_brasilia:
                data_exibicao = aprovado_em_gestor_admin_brasilia.strftime("%d/%m/%Y %H:%M")
            elif criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        else:
            if criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        
        # Determinar status descritivo
        status_descritivo = _get_status_descritivo(sol)
        
        solicitacoes.append({
            'pk': sol.pk,
            'nome_solicitante': nome_solicitante,
            'data_exibicao': data_exibicao,
            'centro_custo': sol.centro_custo or '-',
            'valor_total': float(sol.valor_total),
            'status_descritivo': status_descritivo,
        })
    
    return JsonResponse({
        'solicitacoes': solicitacoes,
        'total': paginator.count,
        'page': page_obj.number,
        'num_pages': paginator.num_pages,
        'has_previous': page_obj.has_previous(),
        'has_next': page_obj.has_next(),
        'previous_page_number': page_obj.previous_page_number() if page_obj.has_previous() else None,
        'next_page_number': page_obj.next_page_number() if page_obj.has_next() else None,
    })



def _coletar_indices_itens_post(request):
    indices = set()
    for key in list(request.POST.keys()) + list(request.FILES.keys()):
        for prefix in ("valor_", "tipo_despesa_", "descricao_", "data_despesa_", "cod_despesa_", "anexo_", "km_"):
            if key.startswith(prefix):
                suffix = key[len(prefix):]
                if suffix.isdigit():
                    indices.add(suffix)
    return sorted(indices, key=lambda x: int(x))


def _parse_valor_reembolso(valor_texto):
    valor_texto = str(valor_texto or "").strip()
    if not valor_texto:
        return 0
    if "," in valor_texto:
        valor_limpo = valor_texto.replace(".", "").replace(",", ".")
    else:
        valor_limpo = valor_texto
    return float(valor_limpo)


def _extrair_km_item(request, idx, tipo, valor):
    tipo_norm = (tipo or "").strip().upper()
    if not _tipo_exige_km(tipo_norm):
        return None
    km_texto = request.POST.get(f"km_{idx}", "").strip()
    if km_texto:
        try:
            return _parse_valor_reembolso(km_texto)
        except (ValueError, TypeError):
            pass
    if valor:
        return round(float(valor) / FATOR_REEMBOLSO_KM, 2)
    return None


def _parse_item_reembolso_post(request, idx, rascunho=False):
    tipo = request.POST.get(f"tipo_despesa_{idx}", "").strip()
    cod_despesa = request.POST.get(f"cod_despesa_{idx}", "").strip()
    if cod_despesa == "Outro":
        cod_despesa_outro = request.POST.get(f"cod_despesa_outro_{idx}", "").strip()
        if cod_despesa_outro:
            cod_despesa = cod_despesa_outro[:50]
    desc = request.POST.get(f"descricao_{idx}", "").strip()
    data_despesa_str = request.POST.get(f"data_despesa_{idx}", "").strip()
    valor_texto = request.POST.get(f"valor_{idx}", "").strip()
    data_despesa = None
    if data_despesa_str:
        from datetime import datetime
        try:
            data_despesa = datetime.strptime(data_despesa_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            pass

    if rascunho:
        tem_dados = any([tipo, cod_despesa, desc, data_despesa_str, valor_texto]) or f"anexo_{idx}" in request.FILES
        if not tem_dados:
            return None
        try:
            valor = _parse_valor_reembolso(valor_texto)
        except (ValueError, TypeError):
            valor = 0
        return {
            "idx": idx,
            "tipo_despesa": tipo,
            "cod_despesa": cod_despesa,
            "data_despesa": data_despesa,
            "descricao": desc,
            "valor": valor,
            "km": _extrair_km_item(request, idx, tipo, valor),
        }

    if not valor_texto:
        return None
    try:
        valor = _parse_valor_reembolso(valor_texto)
    except (ValueError, TypeError):
        return None
    if not tipo:
        return None
    return {
        "idx": idx,
        "tipo_despesa": tipo,
        "cod_despesa": cod_despesa,
        "data_despesa": data_despesa,
        "descricao": desc,
        "valor": valor,
        "km": _extrair_km_item(request, idx, tipo, valor),
    }


def _parse_itens_reembolso_post(request, rascunho=False):
    itens_dados = []
    valor_total = 0
    for idx in _coletar_indices_itens_post(request):
        item = _parse_item_reembolso_post(request, idx, rascunho=rascunho)
        if item:
            valor_total += item["valor"]
            itens_dados.append(item)
    return itens_dados, valor_total


def _capturar_dados_pagamento_post(request):
    forma_pagamento = request.POST.get("forma_pagamento", "").strip()
    pix_chave = request.POST.get("pix_chave", "").strip()
    pix_banco = request.POST.get("pix_banco", "").strip()
    if pix_banco == "Outro":
        pix_banco_outro = request.POST.get("pix_banco_outro", "").strip()
        if pix_banco_outro:
            pix_banco = pix_banco_outro
    pix_cpf = request.POST.get("pix_cpf", "").strip()
    transf_banco = request.POST.get("transf_banco", "").strip()
    if transf_banco == "Outro":
        transf_banco_outro = request.POST.get("transf_banco_outro", "").strip()
        if transf_banco_outro:
            transf_banco = transf_banco_outro
    transf_agencia = request.POST.get("transf_agencia", "").strip()
    transf_conta_tipo = request.POST.get("transf_conta_tipo", "").strip()
    transf_conta_numero = request.POST.get("transf_conta_numero", "").strip()
    transf_cpf = request.POST.get("transf_cpf", "").strip()
    nome_gestor = request.POST.get("nome_gestor", "").strip()
    return {
        "forma_pagamento": forma_pagamento,
        "pix_chave": pix_chave,
        "pix_banco": pix_banco,
        "pix_cpf": pix_cpf,
        "transf_banco": transf_banco,
        "transf_agencia": transf_agencia,
        "transf_conta_tipo": transf_conta_tipo,
        "transf_conta_numero": transf_conta_numero,
        "transf_cpf": transf_cpf,
        "nome_gestor": nome_gestor,
    }


def _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento):
    sol.forma_pagamento = dados_pagamento["forma_pagamento"] or None
    sol.pix_chave = dados_pagamento["pix_chave"] or None
    sol.pix_banco = dados_pagamento["pix_banco"] or None
    sol.pix_cpf = dados_pagamento["pix_cpf"] or None
    sol.transf_banco = dados_pagamento["transf_banco"] or None
    sol.transf_agencia = dados_pagamento["transf_agencia"] or None
    sol.transf_conta_tipo = dados_pagamento["transf_conta_tipo"] or None
    sol.transf_conta_numero = dados_pagamento["transf_conta_numero"] or None
    sol.transf_cpf = dados_pagamento["transf_cpf"] or None
    sol.nome_gestor = dados_pagamento["nome_gestor"] or None


def _item_tem_anexo_obrigatorio(item, request, anexos_existentes=None):
    """True se o item não exige anexo ou já tem arquivo novo/existente."""
    if _tipo_anexo_opcional(item.get("tipo_despesa") or ""):
        return True
    if f"anexo_{item['idx']}" in request.FILES:
        return True
    if anexos_existentes:
        try:
            return int(item["idx"]) in anexos_existentes
        except (TypeError, ValueError, KeyError):
            return False
    return False


def _salvar_itens_reembolso(sol, itens_dados, request, anexos_existentes=None, exigir_descricao=False, exigir_anexo=False):
    sol.itens.all().delete()
    for item in itens_dados:
        if exigir_descricao and not (item.get("descricao") or "").strip():
            return "O campo 'Descrição' é obrigatório para todos os itens de despesa."
        if exigir_anexo and not _item_tem_anexo_obrigatorio(item, request, anexos_existentes):
            return "Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional)."
        anexo = None
        anexo_key = f"anexo_{item['idx']}"
        if anexo_key in request.FILES:
            anexo = request.FILES[anexo_key]
        elif anexos_existentes:
            try:
                item_idx = int(item["idx"])
                if item_idx in anexos_existentes:
                    anexo = anexos_existentes[item_idx]
            except (ValueError, KeyError):
                anexo = None
        ItemReembolso.objects.create(
            solicitacao=sol,
            tipo_despesa=item.get("tipo_despesa") or "",
            cod_despesa=item.get("cod_despesa") or "",
            data_despesa=item.get("data_despesa"),
            descricao=item.get("descricao") or "",
            valor=item.get("valor") or 0,
            km=item.get("km"),
            anexo=anexo,
        )
    return None


def _pode_editar_solicitacao_reembolso(solicitacao):
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return True
    return (
        solicitacao.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO
        or solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO
    )



BANCOS_CHOICES_REEMBOLSO = [
    ("", "Selecione..."),
    ("Banco do Brasil", "Banco do Brasil"),
    ("Bradesco", "Bradesco"),
    ("Itaú", "Itaú"),
    ("Santander", "Santander"),
    ("Caixa Econômica Federal", "Caixa Econômica Federal"),
    ("Banco Inter", "Banco Inter"),
    ("Nubank", "Nubank"),
    ("Banco Original", "Banco Original"),
    ("Banrisul", "Banrisul"),
    ("Banco Safra", "Banco Safra"),
    ("BTG Pactual", "BTG Pactual"),
    ("Banco Pan", "Banco Pan"),
    ("Banco Votorantim", "Banco Votorantim"),
    ("Banco C6", "Banco C6"),
    ("Banco Next", "Banco Next"),
    ("Banco Neon", "Banco Neon"),
    ("Banco Digio", "Banco Digio"),
    ("Banco Will", "Banco Will"),
    ("Banco Sofisa", "Banco Sofisa"),
    ("Banco Rendimento", "Banco Rendimento"),
    ("Carteira Digital", "Carteira Digital"),
    ("Outro", "Outro"),
]


def _safe_next_url(next_url, default_name="intra:aprovar_reembolsos"):
    """Aceita apenas paths relativos internos (evita open redirect)."""
    if next_url and next_url.startswith("/") and not next_url.startswith("//"):
        return next_url
    return reverse(default_name)


def _programas_centro_custo(ativos_apenas=False):
    try:
        qs = Programa.objects.all()
        if ativos_apenas:
            qs = qs.filter(ativo=True)
        nomes = list(qs.order_by("ordem", "nome").values_list("nome", flat=True))
        if nomes:
            return nomes
    except Exception:
        pass
    return list(
        CentroCusto.objects.exclude(PROGRAMA__isnull=True)
        .exclude(PROGRAMA__exact="")
        .values_list("PROGRAMA", flat=True)
        .distinct()
        .order_by("PROGRAMA")
    )


def _programas_formulario(incluir=None):
    nomes = list(_programas_centro_custo(ativos_apenas=True))
    extra = (incluir or "").strip()
    if extra and extra not in nomes:
        nomes.append(extra)
    return nomes


def _renomear_programa(nome_antigo, nome_novo):
    CentroCusto.objects.filter(PROGRAMA=nome_antigo).update(PROGRAMA=nome_novo)
    SolicitacaoReembolso.objects.filter(centro_custo=nome_antigo).update(centro_custo=nome_novo)
    prefixo = f"{nome_antigo} - "
    prefixo_novo = f"{nome_novo} - "
    for sol in SolicitacaoReembolso.objects.filter(centro_custo__startswith=prefixo):
        sol.centro_custo = prefixo_novo + sol.centro_custo[len(prefixo):]
        sol.save(update_fields=["centro_custo"])


def _build_contexto_formulario_reembolso(
    request,
    solicitacao_editar=None,
    eh_rascunho=False,
    eh_edicao_admin=False,
    next_url=None,
    dados_post=None,
    abrir_modal_sem_alteracoes=False,
):
    programas = _programas_formulario(
        incluir=solicitacao_editar.centro_custo if solicitacao_editar else None
    )
    incluir_codigos = []
    if solicitacao_editar is not None:
        incluir_codigos = [
            (item.cod_despesa or "").strip()
            for item in solicitacao_editar.itens.all()
            if (item.cod_despesa or "").strip()
        ]
    codigos = (
        CentroCusto.objects.exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .exclude(DESCRICAO__isnull=True)
        .exclude(DESCRICAO__exact="")
        .order_by("CODIGO")
    )
    incluir_set = {c for c in incluir_codigos}
    codigos_visiveis = [
        c for c in codigos
        if (c.CODIGO or "").strip() != "2.5"
        and (c.ativo or (c.CODIGO or "").strip() in incluir_set)
    ]
    codigos_por_programa = {}
    for c in codigos_visiveis:
        programa = c.PROGRAMA or ""
        if programa not in codigos_por_programa:
            codigos_por_programa[programa] = []
        codigos_por_programa[programa].append({
            "codigo": c.CODIGO,
            "descricao": c.DESCRICAO,
        })
    codigos_json = [
        {"codigo": c.CODIGO, "descricao": c.DESCRICAO, "programa": c.PROGRAMA or ""}
        for c in codigos_visiveis
    ]

    perfil = None
    perfil_user = solicitacao_editar.user if (eh_edicao_admin and solicitacao_editar) else request.user
    try:
        perfil = PerfilSolicitante.objects.get(user=perfil_user)
    except PerfilSolicitante.DoesNotExist:
        pass

    incluir_tipos = []
    if solicitacao_editar is not None:
        incluir_tipos = [
            (item.tipo_despesa or "").strip()
            for item in solicitacao_editar.itens.all()
            if (item.tipo_despesa or "").strip()
        ]

    context = {
        "programas": programas,
        "codigos": codigos_visiveis,
        **_contexto_tipos_despesa(incluir_codigos=incluir_tipos),
        "codigos_despesa_json": json.dumps(codigos_json),
        "codigos_por_programa_json": json.dumps(codigos_por_programa),
        "perfil": perfil,
        "solicitacao_editar": solicitacao_editar,
        "eh_rascunho": eh_rascunho,
        "eh_edicao_admin": eh_edicao_admin,
        "next_url": next_url or "",
        "abrir_modal_sem_alteracoes": abrir_modal_sem_alteracoes,
        "bancos_choices": BANCOS_CHOICES_REEMBOLSO,
        "status_admin_choices": STATUS_ADMIN_CHOICES,
        "status_admin_atual": "",
    }
    if eh_edicao_admin and solicitacao_editar:
        if dados_post and dados_post.get("status_descritivo"):
            context["status_admin_atual"] = dados_post.get("status_descritivo")
        else:
            context["status_admin_atual"] = _get_status_descritivo(solicitacao_editar)
    if dados_post is not None:
        context["dados_post"] = dados_post
    return context


def _redirect_gestao_despesas(request, **extra):
    params = {}
    q_tipo = (request.POST.get("q_tipo") or request.GET.get("q_tipo") or extra.get("q_tipo") or "").strip()
    q_codigo = (
        request.POST.get("q_codigo")
        or request.GET.get("q_codigo")
        or request.GET.get("q")
        or extra.get("q_codigo")
        or extra.get("q")
        or ""
    ).strip()
    q_programa = (request.POST.get("q_programa") or request.GET.get("q_programa") or extra.get("q_programa") or "").strip()
    programa = (request.POST.get("programa_filtro") or request.GET.get("programa") or extra.get("programa") or "").strip()
    if q_tipo:
        params["q_tipo"] = q_tipo
    if q_codigo:
        params["q_codigo"] = q_codigo
    if q_programa:
        params["q_programa"] = q_programa
    if programa:
        params["programa"] = programa
    url = reverse("intra:gestao_despesas")
    if params:
        url = f"{url}?{urlencode(params)}"
    return redirect(url)


def _dados_tipo_despesa_post(request):
    nome = (request.POST.get("nome") or "").strip()
    rotulo_pdf = (request.POST.get("rotulo_pdf") or "").strip()
    try:
        ordem = int((request.POST.get("ordem") or "0").strip() or 0)
    except (TypeError, ValueError):
        ordem = 0
    return {
        "nome": nome[:80] if nome else "",
        "rotulo_pdf": (rotulo_pdf or nome)[:80],
        "ordem": max(0, ordem),
        "ativo": request.POST.get("ativo") == "on",
        "exige_km": request.POST.get("exige_km") == "on",
        "anexo_opcional": request.POST.get("anexo_opcional") == "on",
    }


def _dados_codigo_orcamento_post(request):
    programa = (request.POST.get("programa") or "").strip()
    codigo = (request.POST.get("codigo") or "").strip()
    descricao = (request.POST.get("descricao") or "").strip()
    return programa, codigo, descricao


def _proxima_ordem_tipo():
    atual = TipoDespesa.objects.aggregate(maior=Max("ordem")).get("maior") or 0
    return atual + 1


def _proxima_ordem_programa():
    atual = Programa.objects.aggregate(maior=Max("ordem")).get("maior") or 0
    return atual + 1


@login_required
def gestao_despesas(request):
    """Lista tipos de despesa e códigos no orçamento para o gestor administrativo."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    if request.method == "POST":
        acao = (request.POST.get("acao") or "").strip()

        if acao == "toggle_tipo":
            tipo = get_object_or_404(TipoDespesa, pk=request.POST.get("tipo_id"))
            tipo.ativo = not tipo.ativo
            tipo.save(update_fields=["ativo"])
            estado = "ativado" if tipo.ativo else "inativado"
            messages.success(request, f'Tipo de despesa "{tipo.nome}" {estado}.')
            return _redirect_gestao_despesas(request)

        if acao == "excluir_tipo":
            tipo = get_object_or_404(TipoDespesa, pk=request.POST.get("tipo_id"))
            usado = ItemReembolso.objects.filter(tipo_despesa=tipo.codigo).exists()
            if usado:
                messages.error(
                    request,
                    f'O tipo "{tipo.nome}" já foi usado em solicitações e não pode ser excluído. Inative-o se quiser tirá-lo do formulário.',
                )
                return _redirect_gestao_despesas(request)
            nome = tipo.nome
            tipo.delete()
            messages.success(request, f'Tipo de despesa "{nome}" excluído.')
            return _redirect_gestao_despesas(request)

        if acao == "toggle_codigo":
            registro = get_object_or_404(CentroCusto, pk=request.POST.get("codigo_id"))
            registro.ativo = not registro.ativo
            registro.save(update_fields=["ativo"])
            estado = "ativado" if registro.ativo else "inativado"
            messages.success(request, f"Código {registro.CODIGO} {estado}.")
            return _redirect_gestao_despesas(request)

        if acao == "excluir_codigo":
            registro = get_object_or_404(CentroCusto, pk=request.POST.get("codigo_id"))
            codigo = registro.CODIGO or ""
            usado = ItemReembolso.objects.filter(cod_despesa=codigo).exists() if codigo else False
            if usado:
                messages.error(
                    request,
                    f"O código {codigo} já foi usado em solicitações e não pode ser excluído. Inative-o se quiser tirá-lo do formulário.",
                )
                return _redirect_gestao_despesas(request)
            programa = registro.PROGRAMA or ""
            registro.delete()
            messages.success(request, f"Código {codigo} excluído.")
            return _redirect_gestao_despesas(request, programa=programa)

        if acao == "toggle_programa":
            programa = get_object_or_404(Programa, pk=request.POST.get("programa_id"))
            programa.ativo = not programa.ativo
            programa.save(update_fields=["ativo"])
            estado = "ativado" if programa.ativo else "inativado"
            messages.success(request, f'Programa "{programa.nome}" {estado}.')
            return _redirect_gestao_despesas(request)

        if acao == "excluir_programa":
            programa = get_object_or_404(Programa, pk=request.POST.get("programa_id"))
            nome = programa.nome
            tem_codigos = (
                CentroCusto.objects.filter(PROGRAMA=nome)
                .exclude(CODIGO__isnull=True)
                .exclude(CODIGO__exact="")
                .exists()
            )
            usado = SolicitacaoReembolso.objects.filter(
                Q(centro_custo=nome) | Q(centro_custo__startswith=f"{nome} - ")
            ).exists()
            if tem_codigos or usado:
                messages.error(
                    request,
                    f'O programa "{nome}" já possui códigos ou solicitações e não pode ser excluído. Inative-o se quiser tirá-lo do formulário.',
                )
                return _redirect_gestao_despesas(request)
            CentroCusto.objects.filter(PROGRAMA=nome).delete()
            programa.delete()
            messages.success(request, f'Programa "{nome}" excluído.')
            return _redirect_gestao_despesas(request)

        messages.error(request, "Ação inválida.")
        return _redirect_gestao_despesas(request)

    q_tipo = (request.GET.get("q_tipo") or "").strip()
    q_codigo = (request.GET.get("q_codigo") or request.GET.get("q") or "").strip()
    q_programa = (request.GET.get("q_programa") or "").strip()
    programa_filtro = (request.GET.get("programa") or "").strip()

    tipos_qs = TipoDespesa.objects.all().order_by("ordem", "nome")
    if q_tipo:
        tipos_qs = tipos_qs.filter(
            Q(nome__icontains=q_tipo) | Q(codigo__icontains=q_tipo) | Q(rotulo_pdf__icontains=q_tipo)
        )
    tipos = list(tipos_qs)
    programas = _programas_centro_custo(ativos_apenas=False)

    programas_qs = Programa.objects.all().order_by("ordem", "nome")
    if q_programa:
        programas_qs = programas_qs.filter(nome__icontains=q_programa)
    programas_cadastro = list(programas_qs)
    contagem_codigos = {
        row["PROGRAMA"]: row["n"]
        for row in CentroCusto.objects.exclude(PROGRAMA__isnull=True)
        .exclude(PROGRAMA__exact="")
        .exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .values("PROGRAMA")
        .annotate(n=Count("id"))
    }
    for item in programas_cadastro:
        item.qtd_codigos = contagem_codigos.get(item.nome, 0)

    codigos_qs = CentroCusto.objects.exclude(CODIGO__isnull=True).exclude(CODIGO__exact="").order_by("PROGRAMA", "CODIGO")
    if programa_filtro:
        codigos_qs = codigos_qs.filter(PROGRAMA=programa_filtro)
    if q_codigo:
        codigos_qs = codigos_qs.filter(
            Q(CODIGO__icontains=q_codigo) | Q(DESCRICAO__icontains=q_codigo) | Q(PROGRAMA__icontains=q_codigo)
        )

    page_number = request.GET.get("page", 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    paginator = Paginator(codigos_qs, 25)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)

    return render(request, "intra/gestao_despesas.html", {
        "tipos": tipos,
        "total_tipos": len(tipos),
        "q_tipo": q_tipo,
        "programas": programas,
        "programas_cadastro": programas_cadastro,
        "total_programas": len(programas_cadastro),
        "q_programa": q_programa,
        "programa_filtro": programa_filtro,
        "q_codigo": q_codigo,
        "page_obj": page_obj,
        "total_codigos": paginator.count,
    })


@login_required
def gestao_tipo_despesa_form(request, tipo_id=None):
    """Adiciona ou edita um tipo de despesa em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    tipo = get_object_or_404(TipoDespesa, pk=tipo_id) if tipo_id else None
    eh_novo = tipo is None

    if request.method == "POST":
        dados = _dados_tipo_despesa_post(request)
        if not dados["nome"]:
            messages.error(request, "Informe o nome do tipo de despesa.")
            if tipo is None:
                tipo = TipoDespesa(ordem=_proxima_ordem_tipo(), ativo=True)
            for campo, valor in dados.items():
                setattr(tipo, campo, valor)
        elif eh_novo:
            TipoDespesa.objects.create(
                codigo=_slug_codigo_tipo_despesa(dados["nome"]),
                **dados,
            )
            messages.success(request, f'Tipo de despesa "{dados["nome"]}" adicionado.')
            return redirect("intra:gestao_despesas")
        else:
            for campo, valor in dados.items():
                setattr(tipo, campo, valor)
            tipo.save()
            messages.success(request, f'Tipo de despesa "{tipo.nome}" atualizado.')
            return redirect("intra:gestao_despesas")
    elif tipo is None:
        tipo = TipoDespesa(ordem=_proxima_ordem_tipo(), ativo=True)

    return render(request, "intra/gestao_tipo_despesa_form.html", {
        "tipo": tipo,
        "eh_novo": eh_novo,
    })


@login_required
def gestao_codigo_orcamento_form(request, codigo_id=None):
    """Adiciona ou edita um código no orçamento em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    registro = get_object_or_404(CentroCusto, pk=codigo_id) if codigo_id else None
    eh_novo = registro is None
    programas = _programas_centro_custo(ativos_apenas=False)

    if request.method == "POST":
        programa, codigo, descricao = _dados_codigo_orcamento_post(request)
        if registro is None:
            registro = CentroCusto()
        registro.PROGRAMA = programa
        registro.CODIGO = codigo
        registro.DESCRICAO = descricao
        registro.ativo = request.POST.get("ativo") == "on"
        if not programa or not codigo or not descricao:
            messages.error(request, "Informe programa, código e descrição.")
        else:
            duplicado = CentroCusto.objects.filter(PROGRAMA=programa, CODIGO=codigo)
            if not eh_novo:
                duplicado = duplicado.exclude(pk=codigo_id)
            if duplicado.exists():
                messages.error(request, f"Já existe o código {codigo} no programa {programa}.")
            else:
                registro.save()
                if eh_novo:
                    messages.success(request, f"Código {codigo} adicionado ao programa {programa}.")
                else:
                    messages.success(request, f"Código {codigo} atualizado.")
                return _redirect_gestao_despesas(request, programa=programa)
    elif registro is None:
        registro = CentroCusto(ativo=True)

    return render(request, "intra/gestao_codigo_orcamento_form.html", {
        "registro": registro,
        "programas": programas,
        "eh_novo": eh_novo,
    })


@login_required
def gestao_programa_form(request, programa_id=None):
    """Adiciona ou edita um programa / centro de custo em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    programa = get_object_or_404(Programa, pk=programa_id) if programa_id else None
    eh_novo = programa is None

    if request.method == "POST":
        nome = (request.POST.get("nome") or "").strip()
        try:
            ordem = int((request.POST.get("ordem") or "0").strip() or 0)
        except (TypeError, ValueError):
            ordem = 0
        ativo = request.POST.get("ativo") == "on"
        if not nome:
            messages.error(request, "Informe o nome do programa.")
            if programa is None:
                programa = Programa(ordem=_proxima_ordem_programa(), ativo=True)
            programa.nome = nome
            programa.ordem = max(0, ordem)
            programa.ativo = ativo
        else:
            duplicado = Programa.objects.filter(nome__iexact=nome)
            if programa:
                duplicado = duplicado.exclude(pk=programa.pk)
            if duplicado.exists():
                messages.error(request, f'Já existe o programa "{nome}".')
                if programa is None:
                    programa = Programa(ordem=max(0, ordem), ativo=ativo, nome=nome)
                else:
                    programa.nome = nome
                    programa.ordem = max(0, ordem)
                    programa.ativo = ativo
            elif eh_novo:
                Programa.objects.create(nome=nome[:200], ordem=max(0, ordem), ativo=ativo)
                messages.success(request, f'Programa "{nome}" adicionado.')
                return redirect("intra:gestao_despesas")
            else:
                nome_antigo = programa.nome
                programa.nome = nome[:200]
                programa.ordem = max(0, ordem)
                programa.ativo = ativo
                programa.save()
                if nome_antigo != programa.nome:
                    _renomear_programa(nome_antigo, programa.nome)
                messages.success(request, f'Programa "{programa.nome}" atualizado.')
                return redirect("intra:gestao_despesas")
    elif programa is None:
        programa = Programa(ordem=_proxima_ordem_programa(), ativo=True)

    return render(request, "intra/gestao_programa_form.html", {
        "programa": programa,
        "eh_novo": eh_novo,
    })


@login_required
@ensure_csrf_cookie
def reembolso_admin_editar(request, pk):
    """Permite ao gestor administrativo modificar qualquer campo da solicitação."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)

    sol = get_object_or_404(
        SolicitacaoReembolso.objects.prefetch_related("itens"),
        pk=pk,
    )
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        messages.error(request, "Não é possível modificar um rascunho pelo painel administrativo.")
        return redirect("intra:aprovar_reembolsos")

    next_url = _safe_next_url(
        request.POST.get("next") or request.GET.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )

    if request.method == "POST":
        centro_custo = request.POST.get("centro_custo", "").strip()
        itens_dados, valor_total = _parse_itens_reembolso_post(request, rascunho=False)
        dados_pagamento = _capturar_dados_pagamento_post(request)
        nome_gestor = dados_pagamento.get("nome_gestor") or ""

        erro_validacao = False
        if not centro_custo:
            messages.error(request, "Informe o centro de custo.")
            erro_validacao = True
        if not itens_dados:
            messages.error(request, "Informe ao menos um item de despesa.")
            erro_validacao = True
        if nome_gestor:
            try:
                validate_email(nome_gestor)
            except ValidationError:
                messages.error(request, "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a).")
                erro_validacao = True

        import re

        def validar_cpf_cnpj(valor):
            if not valor:
                return True
            numeros = re.sub(r"\D", "", valor)
            return len(numeros) == 11 or len(numeros) == 14

        forma_pagamento = dados_pagamento.get("forma_pagamento") or ""
        if forma_pagamento == "PIX" and dados_pagamento.get("pix_cpf"):
            if not validar_cpf_cnpj(dados_pagamento["pix_cpf"]):
                messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                erro_validacao = True
        if forma_pagamento == "TRANSFERENCIA" and dados_pagamento.get("transf_cpf"):
            if not validar_cpf_cnpj(dados_pagamento["transf_cpf"]):
                messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                erro_validacao = True

        for item in itens_dados:
            if not (item.get("descricao") or "").strip():
                messages.error(request, "O campo 'Descrição' é obrigatório para todos os itens de despesa.")
                erro_validacao = True
                break

        if erro_validacao:
            itens_post = []
            for item in itens_dados:
                itens_post.append({
                    "idx": item["idx"],
                    "tipo_despesa": item.get("tipo_despesa") or "",
                    "cod_despesa": item.get("cod_despesa") or "",
                    "data_despesa": (
                        item["data_despesa"].isoformat() if item.get("data_despesa") else ""
                    ),
                    "descricao": item.get("descricao") or "",
                    "valor": item.get("valor") or "",
                    "km": item.get("km") if item.get("km") is not None else "",
                })
            context = _build_contexto_formulario_reembolso(
                request,
                solicitacao_editar=sol,
                eh_edicao_admin=True,
                next_url=next_url,
                dados_post={
                    "centro_custo": request.POST.get("centro_custo", ""),
                    "nome_gestor": nome_gestor,
                    "forma_pagamento": forma_pagamento,
                    "pix_chave": dados_pagamento.get("pix_chave") or "",
                    "pix_banco": dados_pagamento.get("pix_banco") or "",
                    "pix_cpf": dados_pagamento.get("pix_cpf") or "",
                    "transf_banco": dados_pagamento.get("transf_banco") or "",
                    "transf_agencia": dados_pagamento.get("transf_agencia") or "",
                    "transf_conta_tipo": dados_pagamento.get("transf_conta_tipo") or "",
                    "transf_conta_numero": dados_pagamento.get("transf_conta_numero") or "",
                    "transf_cpf": dados_pagamento.get("transf_cpf") or "",
                    "itens": itens_post,
                    "status_descritivo": request.POST.get("status_descritivo") or request.POST.get("status_admin", ""),
                },
            )
            return render(request, "intra/reembolso.html", context)

        anexos_existentes = {}
        for idx, item_antigo in enumerate(sol.itens.all()):
            if item_antigo.anexo:
                anexos_existentes[idx] = item_antigo.anexo

        alteracoes = []
        if sol.centro_custo != centro_custo:
            alteracoes.append(f"Centro de custo: '{sol.centro_custo}' → '{centro_custo}'")
        if float(sol.valor_total) != float(valor_total):
            alteracoes.append(f"Valor total: R$ {sol.valor_total:.2f} → R$ {valor_total:.2f}")
        if (sol.nome_gestor or "") != nome_gestor:
            alteracoes.append(f"Gestor: '{sol.nome_gestor or '—'}' → '{nome_gestor or '—'}'")
        if (sol.forma_pagamento or "") != forma_pagamento:
            alteracoes.append(
                f"Forma de pagamento: '{sol.forma_pagamento or '—'}' → '{forma_pagamento or '—'}'"
            )
        if sol.itens.count() != len(itens_dados):
            alteracoes.append(f"Quantidade de itens: {sol.itens.count()} → {len(itens_dados)}")
        if any(k.startswith("anexo_") for k in request.FILES.keys()):
            alteracoes.append("Anexo(s) atualizado(s)")

        status_atual = _get_status_descritivo(sol)
        status_alvo = (
            request.POST.get("status_admin")
            or request.POST.get("status_descritivo")
            or ""
        ).strip()
        if status_alvo in STATUS_ADMIN_LABELS and status_alvo != status_atual:
            _aplicar_status_admin(sol, status_alvo, request.user)
            alteracoes.append(
                f"Status: '{STATUS_ADMIN_LABELS.get(status_atual, status_atual)}' → '{STATUS_ADMIN_LABELS.get(status_alvo, status_alvo)}'"
            )

        sol.centro_custo = centro_custo
        sol.cod_despesa = ""
        sol.valor_total = valor_total
        _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
        sol.save()
        if status_alvo in STATUS_ADMIN_LABELS:
            sol.refresh_from_db()
            if _get_status_descritivo(sol) != status_alvo:
                _aplicar_status_admin(sol, status_alvo, request.user)
                sol.save()

        erro_itens = _salvar_itens_reembolso(
            sol,
            itens_dados,
            request,
            anexos_existentes=anexos_existentes,
            exigir_descricao=True,
            exigir_anexo=True,
        )
        if erro_itens:
            messages.error(request, erro_itens)
            return redirect(reverse("intra:reembolso_admin_editar", args=[sol.pk]) + f"?next={next_url}")

        descricao_historico = "Solicitação modificada pelo gestor administrativo."
        if alteracoes:
            descricao_historico += " Alterações: " + "; ".join(alteracoes)
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao="Modificada pelo gestor administrativo",
            descricao=descricao_historico,
            usuario=request.user,
        )
        messages.success(request, f"Solicitação #{sol.pk} modificada com sucesso.")
        return redirect(next_url)

    context = _build_contexto_formulario_reembolso(
        request,
        solicitacao_editar=sol,
        eh_edicao_admin=True,
        next_url=next_url,
    )
    return render(request, "intra/reembolso.html", context)


@login_required
def reembolso_admin_excluir(request, pk):
    """Exclui permanentemente uma solicitação (apenas gestor administrativo)."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return HttpResponse("Método não permitido.", status=405)

    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    next_url = _safe_next_url(
        request.POST.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )
    sol_pk = sol.pk
    solicitante = sol.user.email if sol.user_id else "—"
    sol.delete()
    messages.success(
        request,
        f"Solicitação #{sol_pk} ({solicitante}) excluída com sucesso.",
    )
    return redirect(next_url)


@login_required
def reembolso(request):
    """Página de solicitação de reembolso com formulário."""
    if request.method == 'POST':
        print(f"[DEBUG STORAGE] DEFAULT_FILE_STORAGE: {getattr(settings, 'DEFAULT_FILE_STORAGE', None)}")
        print(f"[DEBUG STORAGE] MEDIA_URL: {getattr(settings, 'MEDIA_URL', None)}")
        print(f"[DEBUG STORAGE] AWS_STORAGE_BUCKET_NAME: {getattr(settings, 'AWS_STORAGE_BUCKET_NAME', '') or '(local)'}")
    # Buscar perfil do solicitante para pré-preencher dados de pagamento
    perfil = None
    try:
        perfil = PerfilSolicitante.objects.get(user=request.user)
    except PerfilSolicitante.DoesNotExist:
        pass
    
    # Verificar se é edição de uma solicitação rejeitada ou rascunho
    solicitacao_editar = None
    eh_rascunho = False
    editar_id = request.GET.get("editar", "").strip() or request.POST.get("editar_id", "").strip()
    abrir_modal_sem_alteracoes = request.GET.get("sem_alteracoes", "").strip() == "1"
    if editar_id:
        try:
            solicitacao_editar = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
            if not _pode_editar_solicitacao_reembolso(solicitacao_editar):
                messages.error(request, "Esta solicitação não pode ser editada.")
                return redirect("intra:meus_reembolsos")
            eh_rascunho = solicitacao_editar.status == SolicitacaoReembolso.STATUS_RASCUNHO
        except (SolicitacaoReembolso.DoesNotExist, ValueError):
            messages.error(request, "Solicitação não encontrada.")
            return redirect("intra:meus_reembolsos")

    programas = _programas_formulario(
        incluir=solicitacao_editar.centro_custo if solicitacao_editar else None
    )
    incluir_codigos = []
    if solicitacao_editar is not None:
        incluir_codigos = [
            (item.cod_despesa or "").strip()
            for item in solicitacao_editar.itens.all()
            if (item.cod_despesa or "").strip()
        ]
    incluir_set = {c for c in incluir_codigos}
    codigos = (
        CentroCusto.objects.exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .exclude(DESCRICAO__isnull=True)
        .exclude(DESCRICAO__exact="")
        .order_by("CODIGO")
    )
    codigos_visiveis = [
        c for c in codigos
        if (c.CODIGO or "").strip() != "2.5"
        and (c.ativo or (c.CODIGO or "").strip() in incluir_set)
    ]
    codigos_por_programa = {}
    for c in codigos_visiveis:
        programa = c.PROGRAMA or ""
        if programa not in codigos_por_programa:
            codigos_por_programa[programa] = []
        codigos_por_programa[programa].append({
            "codigo": c.CODIGO,
            "descricao": c.DESCRICAO,
        })
    codigos_json = [
        {"codigo": c.CODIGO, "descricao": c.DESCRICAO, "programa": c.PROGRAMA or ""}
        for c in codigos_visiveis
    ]
    codigos_context = codigos_visiveis
    
    # Lista de bancos para o select
    BANCOS_CHOICES = [
        ('', 'Selecione...'),
        ('Banco do Brasil', 'Banco do Brasil'),
        ('Bradesco', 'Bradesco'),
        ('Itaú', 'Itaú'),
        ('Santander', 'Santander'),
        ('Caixa Econômica Federal', 'Caixa Econômica Federal'),
        ('Banco Inter', 'Banco Inter'),
        ('Nubank', 'Nubank'),
        ('Banco Original', 'Banco Original'),
        ('Banrisul', 'Banrisul'),
        ('Banco Safra', 'Banco Safra'),
        ('BTG Pactual', 'BTG Pactual'),
        ('Banco Pan', 'Banco Pan'),
        ('Banco Votorantim', 'Banco Votorantim'),
        ('Banco C6', 'Banco C6'),
        ('Banco Next', 'Banco Next'),
        ('Banco Neon', 'Banco Neon'),
        ('Banco Digio', 'Banco Digio'),
        ('Banco Will', 'Banco Will'),
        ('Banco Sofisa', 'Banco Sofisa'),
        ('Banco Rendimento', 'Banco Rendimento'),
        ('Carteira Digital', 'Carteira Digital'),
        ('Outro', 'Outro'),
    ]
    
    context = {
        "programas": programas,
        "codigos": codigos_context,
        "tipos_despesa": _tipos_despesa_choices(),
        "tipos_despesa_json": json.dumps(_tipos_despesa_choices()),
        "tipos_despesa_flags_json": json.dumps(_tipos_despesa_flags()),
        "codigos_despesa_json": json.dumps(codigos_json),
        "codigos_por_programa_json": json.dumps(codigos_por_programa),
        "perfil": perfil,
        "solicitacao_editar": solicitacao_editar,
        "eh_rascunho": eh_rascunho,
        "eh_edicao_admin": False,
        "abrir_modal_sem_alteracoes": abrir_modal_sem_alteracoes,
        "bancos_choices": BANCOS_CHOICES,
    }
    if request.method == "POST":
        acao = request.POST.get("acao", "enviar")
        salvar_rascunho = acao == "rascunho"

        if salvar_rascunho:
            centro_custo = request.POST.get("centro_custo", "").strip()
            itens_dados, valor_total = _parse_itens_reembolso_post(request, rascunho=True)
            dados_pagamento = _capturar_dados_pagamento_post(request)
            editar_id = request.POST.get("editar_id", "").strip()
            sol = None
            anexos_existentes = {}
            if editar_id:
                try:
                    sol = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
                    if not _pode_editar_solicitacao_reembolso(sol):
                        messages.error(request, "Esta solicitação não pode ser editada.")
                        return redirect("intra:meus_reembolsos")
                    for idx, item_antigo in enumerate(sol.itens.all()):
                        if item_antigo.anexo:
                            anexos_existentes[idx] = item_antigo.anexo
                except (SolicitacaoReembolso.DoesNotExist, ValueError):
                    messages.error(request, "Solicitação não encontrada.")
                    return redirect("intra:reembolso")

            if sol:
                sol.centro_custo = centro_custo
                sol.cod_despesa = ""
                sol.valor_total = valor_total
                _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
                sol.status = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.status_gestor = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.save()
            else:
                sol = SolicitacaoReembolso.objects.create(
                    user=request.user,
                    centro_custo=centro_custo,
                    cod_despesa="",
                    valor_total=valor_total,
                    status=SolicitacaoReembolso.STATUS_RASCUNHO,
                    status_gestor=SolicitacaoReembolso.STATUS_RASCUNHO,
                    status_gestor_admin=SolicitacaoReembolso.STATUS_RASCUNHO,
                )
                _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
                sol.save()

            _salvar_itens_reembolso(sol, itens_dados, request, anexos_existentes=anexos_existentes)
            messages.success(
                request,
                f"Rascunho #{sol.pk} salvo! Você pode continuar depois em Meus Reembolsos, clicando em Continuar.",
            )
            return redirect("intra:meus_reembolsos")

        centro_custo = request.POST.get("centro_custo", "").strip()
        valor_total = 0
        itens_dados = []
        for key, value in request.POST.items():
            if key.startswith("valor_") and value:
                try:
                    idx = key.replace("valor_", "")
                    valor_texto = str(value).strip()
                    if "," in valor_texto:
                        # Formato pt-BR: 1.234,56
                        valor_limpo = valor_texto.replace(".", "").replace(",", ".")
                    else:
                        # Formato com ponto decimal: 1234.56
                        valor_limpo = valor_texto
                    v = float(valor_limpo)
                    valor_total += v
                    tipo = request.POST.get(f"tipo_despesa_{idx}", "").strip()
                    cod_despesa = request.POST.get(f"cod_despesa_{idx}", "").strip()
                    if cod_despesa == "Outro":
                        cod_despesa_outro = request.POST.get(f"cod_despesa_outro_{idx}", "").strip()
                        if cod_despesa_outro:
                            cod_despesa = cod_despesa_outro[:50]
                    data_despesa_str = request.POST.get(f"data_despesa_{idx}", "").strip()
                    desc = request.POST.get(f"descricao_{idx}", "").strip()
                    data_despesa = None
                    if data_despesa_str:
                        from datetime import datetime
                        try:
                            data_despesa = datetime.strptime(data_despesa_str, "%Y-%m-%d").date()
                        except (ValueError, TypeError):
                            pass
                    itens_dados.append({
                        "idx": idx,  # Guardar o índice original do formulário
                        "tipo_despesa": tipo,
                        "cod_despesa": cod_despesa,
                        "data_despesa": data_despesa,
                        "descricao": desc,
                        "valor": v
                    })
                except (ValueError, TypeError):
                    pass
        eh_rascunho_envio = False
        if centro_custo:
            # Verificar se é edição de uma solicitação rejeitada ou rascunho
            editar_id = request.POST.get("editar_id", "").strip()
            sol = None
            reenvio_direto_gestor_admin = False
            eh_rascunho_envio = False
            if editar_id:
                try:
                    sol = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
                    if not _pode_editar_solicitacao_reembolso(sol):
                        messages.error(request, "Esta solicitação não pode ser editada.")
                        return redirect("intra:reembolso")
                    eh_rascunho_envio = sol.status == SolicitacaoReembolso.STATUS_RASCUNHO
                    # Guardar valores antigos para histórico
                    valores_antigos = {
                        'centro_custo': sol.centro_custo,
                        'valor_total': sol.valor_total,
                        'nome_gestor': sol.nome_gestor,
                        'forma_pagamento': sol.forma_pagamento,
                    }
                    # Guardar itens antigos com seus anexos antes de deletar
                    itens_antigos = list(sol.itens.all())
                    anexos_existentes = {}
                    for idx, item_antigo in enumerate(itens_antigos):
                        if item_antigo.anexo:
                            anexos_existentes[idx] = item_antigo.anexo
                    if eh_rascunho_envio:
                        sol.status = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
                    # Se a rejeição foi do gestor administrativo, mantém a aprovação do gestor
                    # e reenviará direto para o segundo nível.
                    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
                        reenvio_direto_gestor_admin = True
                        sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                    else:
                        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.aprovado_por_gestor = None
                        sol.aprovado_em_gestor = None

                    sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
                    sol.status = SolicitacaoReembolso.STATUS_PENDENTE
                    sol.motivo_rejeicao_gestor = ""
                    sol.motivo_rejeicao_gestor_admin = ""
                    sol.aprovado_por_gestor_admin = None
                    sol.aprovado_em_gestor_admin = None
                    sol.pago = False
                    sol.pago_em = None
                    sol.concluido = False
                    sol.concluido_em = None
                    sol.envelope_id_docusign = ""
                    sol.status_docusign = ""
                    # Atualizar data de envio para a data atual
                    sol.criado_em = timezone.now()
                except (SolicitacaoReembolso.DoesNotExist, ValueError):
                    messages.error(request, "Solicitação não encontrada.")
                    return redirect("intra:reembolso")
            
            # Capturar dados de pagamento
            forma_pagamento = request.POST.get("forma_pagamento", "").strip()
            pix_chave = request.POST.get("pix_chave", "").strip()
            pix_banco = request.POST.get("pix_banco", "").strip()
            # Se for "Outro", pegar o valor do campo outro
            if pix_banco == "Outro":
                pix_banco_outro = request.POST.get("pix_banco_outro", "").strip()
                if pix_banco_outro:
                    pix_banco = pix_banco_outro
            pix_cpf = request.POST.get("pix_cpf", "").strip()
            transf_banco = request.POST.get("transf_banco", "").strip()
            # Se for "Outro", pegar o valor do campo outro
            if transf_banco == "Outro":
                transf_banco_outro = request.POST.get("transf_banco_outro", "").strip()
                if transf_banco_outro:
                    transf_banco = transf_banco_outro
            transf_agencia = request.POST.get("transf_agencia", "").strip()
            transf_conta_tipo = request.POST.get("transf_conta_tipo", "").strip()
            transf_conta_numero = request.POST.get("transf_conta_numero", "").strip()
            transf_cpf = request.POST.get("transf_cpf", "").strip()
            
            # Validar CPF/CNPJ
            import re
            def validar_cpf_cnpj(valor):
                if not valor:
                    return False
                numeros = re.sub(r'\D', '', valor)
                return len(numeros) == 11 or len(numeros) == 14

            # Flag para indicar se há erro de validação
            erro_validacao = False
            
            # Capturar nome do gestor
            nome_gestor = request.POST.get("nome_gestor", "").strip()
            if nome_gestor:
                try:
                    validate_email(nome_gestor)
                except ValidationError:
                    messages.error(request, "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a).")
                    erro_validacao = True
            
            # Validar CPF/CNPJ
            import re
            def validar_cpf_cnpj(valor):
                if not valor:
                    return False
                numeros = re.sub(r'\D', '', valor)
                return len(numeros) == 11 or len(numeros) == 14
            
            if forma_pagamento == "PIX" and pix_cpf:
                if not validar_cpf_cnpj(pix_cpf):
                    messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                    erro_validacao = True
            
            if forma_pagamento == "TRANSFERENCIA" and transf_cpf:
                if not validar_cpf_cnpj(transf_cpf):
                    messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                    erro_validacao = True

            anexos_ref = anexos_existentes if "anexos_existentes" in locals() else {}
            for item in itens_dados:
                if not _item_tem_anexo_obrigatorio(item, request, anexos_ref):
                    messages.error(
                        request,
                        "Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional).",
                    )
                    erro_validacao = True
                    break
            
            # Se houver erro de validação, renderizar o template com os dados do POST
            if erro_validacao:
                # Preparar contexto com os dados do POST para manter os campos preenchidos
                # Preparar itens do POST para manter os dados
                itens_post = []
                for key, value in request.POST.items():
                    if key.startswith("tipo_despesa_") and value:
                        idx = key.replace("tipo_despesa_", "")
                        item_post = {
                            "idx": idx,
                            "tipo_despesa": value,
                            "cod_despesa": request.POST.get(f"cod_despesa_{idx}", ""),
                            "data_despesa": request.POST.get(f"data_despesa_{idx}", ""),
                            "descricao": request.POST.get(f"descricao_{idx}", ""),
                            "valor": request.POST.get(f"valor_{idx}", ""),
                            "km": request.POST.get(f"km_{idx}", ""),
                        }
                        itens_post.append(item_post)
                
                context = {
                    "programas": programas,
                    "codigos": codigos,
                    "tipos_despesa": _tipos_despesa_choices(),
                    "tipos_despesa_json": json.dumps(_tipos_despesa_choices()),
                    "tipos_despesa_flags_json": json.dumps(_tipos_despesa_flags()),
                    "codigos_despesa_json": json.dumps(codigos_json),
                    "codigos_por_programa_json": json.dumps(codigos_por_programa),
                    "perfil": perfil,
                    "solicitacao_editar": solicitacao_editar,
                    "eh_edicao_admin": False,
                    "bancos_choices": BANCOS_CHOICES,
                    "dados_post": {
                        "centro_custo": request.POST.get("centro_custo", ""),
                        "nome_gestor": nome_gestor,
                        "forma_pagamento": forma_pagamento,
                        "pix_chave": pix_chave,
                        "pix_banco": pix_banco,
                        "pix_cpf": pix_cpf,
                        "transf_banco": transf_banco,
                        "transf_agencia": transf_agencia,
                        "transf_conta_tipo": transf_conta_tipo,
                        "transf_conta_numero": transf_conta_numero,
                        "transf_cpf": transf_cpf,
                        "itens": itens_post,
                    }
                }
                return render(request, "intra/reembolso.html", context)
            
            if sol:
                # Atualizar solicitação existente
                alteracoes = []
                num_itens_antigos = len(itens_antigos)
                num_itens_novos = len([i for i in itens_dados if i.get("tipo_despesa")])
                houve_alteracao = False
                
                # Verificar motivo de rejeição anterior
                motivo_rejeicao_anterior = ""
                if sol.motivo_rejeicao_gestor:
                    motivo_rejeicao_anterior = f"Motivo da rejeição pelo gestor: {sol.motivo_rejeicao_gestor}"
                elif sol.motivo_rejeicao_gestor_admin:
                    motivo_rejeicao_anterior = f"Motivo da rejeição pelo gestor administrativo: {sol.motivo_rejeicao_gestor_admin}"
                
                if sol.centro_custo != centro_custo:
                    houve_alteracao = True
                    alteracoes.append(f"Centro de custo alterado de '{sol.centro_custo}' para '{centro_custo}'")
                if float(sol.valor_total) != valor_total:
                    houve_alteracao = True
                    alteracoes.append(f"Valor total alterado de R$ {sol.valor_total:.2f} para R$ {valor_total:.2f}")
                if sol.nome_gestor != nome_gestor:
                    houve_alteracao = True
                    alteracoes.append(f"Nome do gestor alterado de '{sol.nome_gestor or '—'}' para '{nome_gestor or '—'}'")
                if sol.forma_pagamento != forma_pagamento:
                    houve_alteracao = True
                    alteracoes.append(f"Forma de pagamento alterada de '{sol.forma_pagamento or '—'}' para '{forma_pagamento or '—'}'")
                
                # Verificar mudanças nos itens
                if num_itens_antigos != num_itens_novos:
                    houve_alteracao = True
                    alteracoes.append(f"Número de itens alterado de {num_itens_antigos} para {num_itens_novos}")
                    if num_itens_novos > num_itens_antigos:
                        alteracoes.append(f"Item(ns) adicionado(s): {num_itens_novos - num_itens_antigos}")
                    else:
                        alteracoes.append(f"Item(ns) removido(s): {num_itens_antigos - num_itens_novos}")
                else:
                    itens_novos_validos = [i for i in itens_dados if i.get("tipo_despesa")]
                    for idx, item_antigo in enumerate(itens_antigos):
                        item_novo = itens_novos_validos[idx]
                        data_antiga = item_antigo.data_despesa.isoformat() if item_antigo.data_despesa else ""
                        data_nova = item_novo.get("data_despesa").isoformat() if item_novo.get("data_despesa") else ""
                        if (
                            item_antigo.tipo_despesa != item_novo.get("tipo_despesa")
                            or item_antigo.cod_despesa != item_novo.get("cod_despesa")
                            or data_antiga != data_nova
                            or (item_antigo.descricao or "") != (item_novo.get("descricao") or "")
                            or float(item_antigo.valor) != float(item_novo.get("valor") or 0)
                        ):
                            houve_alteracao = True
                            break

                # Troca de anexo também conta como alteração
                if any(k.startswith("anexo_") for k in request.FILES.keys()):
                    houve_alteracao = True

                if not eh_rascunho_envio and not houve_alteracao:
                    messages.warning(request, "Nenhuma alteração detectada. Faça alguma mudança antes de reenviar a solicitação.")
                    return redirect(f"{reverse('intra:reembolso')}?editar={sol.pk}&sem_alteracoes=1")
                
                sol.centro_custo = centro_custo
                sol.cod_despesa = ""  # Não é mais obrigatório no nível da solicitação
                sol.valor_total = valor_total
                sol.forma_pagamento = forma_pagamento if forma_pagamento else None
                sol.pix_chave = pix_chave if pix_chave else None
                sol.pix_banco = pix_banco if pix_banco else None
                sol.pix_cpf = pix_cpf if pix_cpf else None
                sol.transf_banco = transf_banco if transf_banco else None
                sol.transf_agencia = transf_agencia if transf_agencia else None
                sol.transf_conta_tipo = transf_conta_tipo if transf_conta_tipo else None
                sol.transf_conta_numero = transf_conta_numero if transf_conta_numero else None
                sol.transf_cpf = transf_cpf if transf_cpf else None
                sol.nome_gestor = nome_gestor if nome_gestor else None
                # Deletar itens antigos somente após confirmar que houve alterações
                sol.itens.all().delete()
                sol.save()
                
                # Registrar no histórico (apenas reenvio após rejeição)
                if not eh_rascunho_envio:
                    descricao_historico = "Solicitação editada e reenviada após rejeição."
                    if motivo_rejeicao_anterior:
                        descricao_historico += " " + motivo_rejeicao_anterior
                    if alteracoes:
                        descricao_historico += " Alterações realizadas: " + "; ".join(alteracoes)
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Solicitação editada",
                        descricao=descricao_historico,
                        usuario=request.user
                    )
            else:
                # Criar nova solicitação
                sol = SolicitacaoReembolso.objects.create(
                user=request.user,
                centro_custo=centro_custo,
                cod_despesa="",  # Não é mais obrigatório no nível da solicitação
                valor_total=valor_total,
                forma_pagamento=forma_pagamento if forma_pagamento else None,
                pix_chave=pix_chave if pix_chave else None,
                pix_banco=pix_banco if pix_banco else None,
                pix_cpf=pix_cpf if pix_cpf else None,
                transf_banco=transf_banco if transf_banco else None,
                transf_agencia=transf_agencia if transf_agencia else None,
                transf_conta_tipo=transf_conta_tipo if transf_conta_tipo else None,
                transf_conta_numero=transf_conta_numero if transf_conta_numero else None,
                transf_cpf=transf_cpf if transf_cpf else None,
                nome_gestor=nome_gestor if nome_gestor else None,
            )
            for item in itens_dados:
                if item["tipo_despesa"]:
                    # Validar descrição obrigatória
                    if not item.get("descricao") or not item["descricao"].strip():
                        messages.error(request, "O campo 'Descrição' é obrigatório para todos os itens de despesa.")
                        return redirect("intra:reembolso")

                    anexo = None
                    anexo_key = f"anexo_{item['idx']}"
                    if anexo_key in request.FILES:
                        anexo = request.FILES[anexo_key]
                        print(f"[DEBUG STORAGE] Arquivo recebido: {anexo_key}, nome: {anexo.name}, tamanho: {anexo.size}")
                        logger.info(
                            "[DEBUG STORAGE] Arquivo recebido: %s, nome: %s, tamanho: %s",
                            anexo_key,
                            anexo.name,
                            anexo.size,
                        )
                    # Se não houver novo anexo e estiver editando, manter anexo existente
                    elif editar_id and 'anexos_existentes' in locals():
                        try:
                            item_idx = int(item['idx'])
                            if item_idx in anexos_existentes:
                                anexo_existente = anexos_existentes[item_idx]
                                anexo = anexo_existente
                        except (ValueError, KeyError):
                            anexo = None

                    if item["tipo_despesa"] != "PASSAGENS" and not anexo:
                        messages.error(
                            request,
                            "Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional).",
                        )
                        if editar_id:
                            return redirect(f"{reverse('intra:reembolso')}?editar={editar_id}")
                        return redirect("intra:reembolso")
                    
                    item_obj = ItemReembolso.objects.create(
                        solicitacao=sol,
                        tipo_despesa=item["tipo_despesa"],
                        cod_despesa=item["cod_despesa"],
                        data_despesa=item["data_despesa"],
                        descricao=item["descricao"],
                        valor=item["valor"],
                        anexo=anexo,
                    )
                    
                    # Debug após salvar
                    if item_obj.anexo:
                        print(f"[DEBUG S3] Item salvo - ID: {item_obj.pk}")
                        print(f"[DEBUG S3] Anexo name: {item_obj.anexo.name}")
                        print(f"[DEBUG S3] Storage class: {type(item_obj.anexo.storage)}")
                        print(f"[DEBUG S3] Storage object: {item_obj.anexo.storage}")
                        logger.info(f"[DEBUG S3] Item salvo - ID: {item_obj.pk}")
                        logger.info(f"[DEBUG S3] Anexo name: {item_obj.anexo.name}")
                        try:
                            # Verificar se o arquivo existe no S3
                            storage = item_obj.anexo.storage
                            file_exists = storage.exists(item_obj.anexo.name)
                            print(f"[DEBUG S3] Arquivo existe no S3? {file_exists}")
                            logger.info(f"[DEBUG S3] Arquivo existe no S3? {file_exists}")
                            
                            anexo_url = item_obj.anexo.url
                            print(f"[DEBUG S3] Anexo URL: {anexo_url}")
                            logger.info(f"[DEBUG S3] Anexo URL: {anexo_url}")
                            
                            # Tentar fazer upload manual se não existir
                            if not file_exists and anexo:
                                print(f"[DEBUG S3] Arquivo não existe no S3, tentando upload manual...")
                                try:
                                    # Ler o arquivo do request.FILES
                                    anexo.seek(0)  # Voltar ao início do arquivo
                                    storage.save(item_obj.anexo.name, anexo)
                                    print(f"[DEBUG S3] Upload manual realizado com sucesso!")
                                    logger.info(f"[DEBUG S3] Upload manual realizado com sucesso!")
                                except Exception as upload_error:
                                    print(f"[DEBUG S3] ERRO no upload manual: {str(upload_error)}")
                                    import traceback
                                    print(f"[DEBUG S3] Traceback: {traceback.format_exc()}")
                                    logger.error(f"[DEBUG S3] ERRO no upload manual: {str(upload_error)}")
                                    logger.error(f"[DEBUG S3] Traceback: {traceback.format_exc()}")
                        except Exception as e:
                            print(f"[DEBUG S3] ERRO ao verificar/obter URL do anexo: {str(e)}")
                            import traceback
                            print(f"[DEBUG S3] Traceback: {traceback.format_exc()}")
                            logger.error(f"[DEBUG S3] Erro ao obter URL do anexo: {str(e)}")
                            logger.error(f"[DEBUG S3] Traceback: {traceback.format_exc()}")
                    else:
                        print(f"[DEBUG S3] Item salvo sem anexo - ID: {item_obj.pk}")
                        logger.warning(f"[DEBUG S3] Item salvo sem anexo - ID: {item_obj.pk}")
            # Regra de encaminhamento:
            # - Reenvio após rejeição do gestor administrativo: volta direto para gestor administrativo.
            # - Nova solicitação: envia para o aprovador informado no campo de e-mail.
            if reenvio_direto_gestor_admin:
                sol.save()
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
            else:
                email_aprovador = nome_gestor if nome_gestor else None
                if email_aprovador:
                    _enviar_email_nova_solicitacao_gestor(sol, request, email_aprovador)
            # Verificar se foi edição
            editar_id_final = request.POST.get("editar_id", "").strip()
            if editar_id_final:
                if eh_rascunho_envio:
                    messages.success(request, f"Solicitação de reembolso enviada com sucesso! ID da solicitação: #{sol.pk}")
                else:
                    messages.success(request, f"Solicitação de reembolso editada e reenviada com sucesso! ID da solicitação: #{sol.pk}")
                return redirect("intra:meus_reembolsos")
            else:
                messages.success(request, f"Solicitação de reembolso enviada com sucesso! ID da solicitação: #{sol.pk}")
        return redirect("intra:reembolso")
    return render(request, "intra/reembolso.html", context)


@login_required
def ultimos_reembolsos(request):
    """Lista os últimos reembolsos aprovados e rejeitados para o gestor administrativo."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    # Processar pagamentos programados que já passaram da data
    _processar_pagamentos_programados()
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    tabela_atual = request.GET.get('tabela_atual', 'em-processo')  # Tabela atual sendo visualizada
    
    # Construir filtros base para 3 categorias: Em Processo, Concluído, Rejeitado
    # Em Processo: solicitações aprovadas pelo gestor que não são concluídas ou rejeitadas pelo gestor admin
    # Inclui também solicitações com pagamento agendado (STATUS_PAGAMENTO_AGENDADO)
    # NÃO inclui: aguardando_gestor (status_gestor = PENDENTE) e rejeitado_gestor (status_gestor = REJEITADO)
    filtros_em_processo = (
        (
            Q(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,  # Apenas aprovadas pelo gestor
                concluido=False,
            )
            & ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
        )
        | Q(
            status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            pago=False,
            concluido=False,
        )
    ) & _q_excluir_solicitacao_ja_concluida()
    
    filtros_rejeitados = Q(
        status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
    )
    
    filtros_concluidos = Q(
        status=SolicitacaoReembolso.STATUS_CONCLUIDO
    ) | Q(
        concluido=True  # Compatibilidade com dados antigos
    )
    
    # Aplicar filtros comuns
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_em_processo &= Q(pk=id_valor)
            filtros_rejeitados &= Q(pk=id_valor)
            filtros_concluidos &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor_admin__date__gte=data_inicio_obj)
            filtros_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__lte=data_fim_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor_admin__date__lte=data_fim_obj)
            filtros_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_em_processo &= Q(centro_custo=centro_custo_filtro)
        filtros_rejeitados &= Q(centro_custo=centro_custo_filtro)
        filtros_concluidos &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de status - aplicar apenas na tabela atual
    # IMPORTANTE: Este filtro deve ser aplicado DEPOIS dos outros filtros comuns
    # para garantir que apenas a tabela atual seja filtrada
    if status_filtro:
        if tabela_atual == 'concluidos':
            # Para concluídos, filtrar por status CONCLUIDO
            if status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
                # Aplicar filtro de status: mostrar APENAS os que têm status=CONCLUIDO
                # Substituir o filtro base para garantir que mostra apenas status=CONCLUIDO
                # Manter os outros filtros já aplicados (id, data, centro_custo, etc)
                filtros_base_concluidos = Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
                # Reaplicar filtros comuns que já foram aplicados
                if id_filtro:
                    try:
                        id_valor = int(id_filtro)
                        filtros_base_concluidos &= Q(pk=id_valor)
                    except ValueError:
                        pass
                if data_inicio:
                    try:
                        data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
                    except ValueError:
                        pass
                if data_fim:
                    try:
                        data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
                    except ValueError:
                        pass
                if centro_custo_filtro:
                    filtros_base_concluidos &= Q(centro_custo=centro_custo_filtro)
                filtros_concluidos = filtros_base_concluidos
            else:
                filtros_concluidos = Q(pk__in=[])  # Nenhum resultado se o status não for CONCLUIDO
        elif tabela_atual == 'rejeitados':
            # Para rejeitados, verificar status_gestor_admin
            if status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
                # O filtro base já inclui status_gestor_admin=REJEITADO, então apenas manter
                # Mas vamos garantir que também verifica o campo status
                filtros_rejeitados = filtros_rejeitados & (Q(status=SolicitacaoReembolso.STATUS_REJEITADO) | Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO))
            else:
                filtros_rejeitados = Q(pk__in=[])  # Nenhum resultado se o status não for REJEITADO
        else:  # em-processo
            # Para em-processo, aplicar filtro de status específico
            # Substituir o filtro base para garantir que mostra APENAS o status selecionado
            # O filtro base de em-processo inclui várias condições, mas quando há filtro de status,
            # devemos mostrar APENAS o status selecionado
            filtros_base_em_processo = (
                Q(status=status_filtro, concluido=False)
                & ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
                & _q_excluir_solicitacao_ja_concluida()
            )
            # Reaplicar filtros comuns que já foram aplicados
            if id_filtro:
                try:
                    id_valor = int(id_filtro)
                    filtros_base_em_processo &= Q(pk=id_valor)
                except ValueError:
                    pass
            if data_inicio:
                try:
                    data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
                except ValueError:
                    pass
            if data_fim:
                try:
                    data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__lte=data_fim_obj)
                except ValueError:
                    pass
            if centro_custo_filtro:
                filtros_base_em_processo &= Q(centro_custo=centro_custo_filtro)
            filtros_em_processo = filtros_base_em_processo
    
    # Filtro de tipo de despesa (via itens)
    if tipo_despesa_filtro:
        # Obter IDs das solicitações que têm itens com esse tipo de despesa
        filtros_itens = Q(tipo_despesa=tipo_despesa_filtro)
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Se houver filtro de status, aplicar também no filtro de itens
        if status_filtro:
            filtros_itens &= Q(solicitacao__status=status_filtro)
        
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        # Aplicar apenas na tabela atual se houver filtro de status
        if status_filtro:
            if tabela_atual == 'concluidos':
                filtros_concluidos &= Q(pk__in=solicitacoes_ids)
            elif tabela_atual == 'rejeitados':
                filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            else:  # em-processo
                # Garantir que o filtro de status não seja sobrescrito
                filtros_em_processo = filtros_em_processo & Q(pk__in=solicitacoes_ids)
        else:
            filtros_em_processo &= Q(pk__in=solicitacoes_ids)
            filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            filtros_concluidos &= Q(pk__in=solicitacoes_ids)
    
    # Buscar solicitações nas 3 categorias com prefetch_related para evitar N+1
    em_processo_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_em_processo
    ).order_by('-criado_em')
    
    rejeitados_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_rejeitados
    ).order_by('-aprovado_em_gestor_admin')
    
    concluidos_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_concluidos
    ).order_by('-concluido_em')
    
    # Paginação - 10 por página
    page_em_processo = request.GET.get('page_em_processo', 1)
    page_rejeitados = request.GET.get('page_rejeitados', 1)
    page_concluidos = request.GET.get('page_concluidos', 1)
    
    paginator_em_processo = Paginator(em_processo_queryset, 10)
    paginator_rejeitados = Paginator(rejeitados_queryset, 10)
    paginator_concluidos = Paginator(concluidos_queryset, 10)
    
    page_obj_em_processo = paginator_em_processo.get_page(page_em_processo)
    page_obj_rejeitados = paginator_rejeitados.get_page(page_rejeitados)
    page_obj_concluidos = paginator_concluidos.get_page(page_concluidos)
    
    # Consultar status DocuSign em paralelo para todas as solicitações em processo
    em_processo_list = list(page_obj_em_processo)
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        em_processo_list,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Preparar dados para exibição - Em Processo
    em_processo_com_data = []
    for sol in em_processo_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        sol.status_descritivo = _get_status_descritivo(sol)
        # Pode marcar como pago se tem pagamento agendado
        sol.pode_marcar_pago = (sol.status == SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO and not sol.pago)
        ds = (sol.status_docusign or "").lower()
        sol.pode_reenviar_docusign = bool(
            sol.pago
            and (sol.envelope_id_docusign or "").strip()
            and ds not in ("completed", "signed", "voided", "declined")
        )
        em_processo_com_data.append(sol)
    
    # Preparar dados para exibição - Rejeitados
    rejeitados_list = list(page_obj_rejeitados)
    rejeitados_com_data = []
    for sol in rejeitados_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        sol.status_descritivo = _get_status_descritivo(sol)
        rejeitados_com_data.append(sol)
    
    # Preparar dados para exibição - Concluídos
    concluidos_list = list(page_obj_concluidos)
    concluidos_com_data = []
    for sol in concluidos_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        sol.status_descritivo = _get_status_descritivo(sol)
        concluidos_com_data.append(sol)
    
    # Função helper para construir URL sem um filtro específico
    def get_url_without_filter(exclude_param):
        params = {}
        if data_inicio and exclude_param != 'data_inicio':
            params['data_inicio'] = data_inicio
        if data_fim and exclude_param != 'data_fim':
            params['data_fim'] = data_fim
        if status_filtro and exclude_param != 'status':
            params['status'] = status_filtro
        if centro_custo_filtro and exclude_param != 'centro_custo':
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro and exclude_param != 'tipo_despesa':
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro and exclude_param != 'id':
            params['id'] = id_filtro
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # Labels para os filtros - usar os nomes do STATUS_CHOICES
    status_labels = dict(SolicitacaoReembolso.STATUS_CHOICES)
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    
    # Construir lista de badges de filtros ativos
    active_filter_badges = []
    if data_inicio:
        active_filter_badges.append({
            'label': f'Data Início: {data_inicio}',
            'remove_url': get_url_without_filter('data_inicio')
        })
    if data_fim:
        active_filter_badges.append({
            'label': f'Data Fim: {data_fim}',
            'remove_url': get_url_without_filter('data_fim')
        })
    if status_filtro:
        active_filter_badges.append({
            'label': f'Status: {status_labels.get(status_filtro, status_filtro)}',
            'remove_url': get_url_without_filter('status')
        })
    if centro_custo_filtro:
        active_filter_badges.append({
            'label': f'Centro de Custo: {centro_labels.get(centro_custo_filtro, centro_custo_filtro)}',
            'remove_url': get_url_without_filter('centro_custo')
        })
    if tipo_despesa_filtro:
        active_filter_badges.append({
            'label': f'Tipo de Despesa: {tipo_labels.get(tipo_despesa_filtro, tipo_despesa_filtro)}',
            'remove_url': get_url_without_filter('tipo_despesa')
        })
    if id_filtro:
        active_filter_badges.append({
            'label': f'ID: #{id_filtro}',
            'remove_url': get_url_without_filter('id')
        })
    
    # Opções para status baseado na tabela atual
    # Em Processo: apenas status que aparecem nessa tabela
    # Concluídos: apenas CONCLUIDO
    # Rejeitados: apenas REJEITADO
    if tabela_atual == 'concluidos':
        status_choices = [
            (SolicitacaoReembolso.STATUS_CONCLUIDO, 'Concluído'),
        ]
    elif tabela_atual == 'rejeitados':
        status_choices = [
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
        ]
    else:  # em-processo
        status_choices = [
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aprovado - Aguardando pagamento'),
            (SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, 'Solicitação aprovada - Pagamento agendado'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando assinaturas'),
        ]
    
    return render(
        request,
        "intra/ultimos_reembolsos.html",
        {
            "em_processo": em_processo_com_data,
            "rejeitados": rejeitados_com_data,
            "concluidos": concluidos_com_data,
            "page_obj_em_processo": page_obj_em_processo,
            "page_obj_rejeitados": page_obj_rejeitados,
            "page_obj_concluidos": page_obj_concluidos,
            "tabela_atual": tabela_atual,
            "filtros": {
                "data_inicio": data_inicio,
                "data_fim": data_fim,
                "status": status_filtro,
                "centro_custo": centro_custo_filtro,
                "tipo_despesa": tipo_despesa_filtro,
                "id": id_filtro,
            },
            "status_choices": status_choices,
            "centros_custo": CENTROS_CUSTO,
            "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
            "active_filter_badges": active_filter_badges,
        },
    )


@login_required
def ultimos_reembolsos_gestor(request):
    """Lista os últimos reembolsos aprovados e rejeitados pelo gestor simples."""
    if not _is_gestor_simples(request.user):
        return HttpResponse("Acesso restrito a Gestores.", status=403)
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    tabela_atual = request.GET.get('tabela_atual', 'em-processo')  # Tabela atual sendo visualizada
    
    # Construir filtros base para 3 categorias: Em Processo, Concluído, Rejeitado
    # Em Processo: tudo que não é concluído ou rejeitado pelo gestor
    filtros_em_processo = (
        Q(
            aprovado_por_gestor=request.user,
            concluido=False,
        )
        & ~Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
        & ~Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
    )
    
    filtros_rejeitados = Q(
        status_gestor=SolicitacaoReembolso.STATUS_REJEITADO,
        aprovado_por_gestor=request.user
    )
    
    filtros_concluidos = (
        Q(concluido=True, aprovado_por_gestor=request.user)
        | Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO, aprovado_por_gestor=request.user)
    )
    
    # Aplicar filtros comuns
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_em_processo &= Q(pk=id_valor)
            filtros_rejeitados &= Q(pk=id_valor)
            filtros_concluidos &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor__date__gte=data_inicio_obj)
            filtros_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__lte=data_fim_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor__date__lte=data_fim_obj)
            filtros_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_em_processo &= Q(centro_custo=centro_custo_filtro)
        filtros_rejeitados &= Q(centro_custo=centro_custo_filtro)
        filtros_concluidos &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de status - aplicar apenas na tabela atual
    # IMPORTANTE: Este filtro deve ser aplicado DEPOIS dos outros filtros comuns
    # para garantir que apenas a tabela atual seja filtrada
    if status_filtro:
        if tabela_atual == 'concluidos':
            # Para concluídos, filtrar por status CONCLUIDO
            if status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
                # Aplicar filtro de status: mostrar APENAS os que têm status=CONCLUIDO
                # Substituir o filtro base para garantir que mostra apenas status=CONCLUIDO
                # Manter os outros filtros já aplicados (id, data, centro_custo, etc)
                filtros_base_concluidos = Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO, aprovado_por_gestor=request.user)
                # Reaplicar filtros comuns que já foram aplicados
                if id_filtro:
                    try:
                        id_valor = int(id_filtro)
                        filtros_base_concluidos &= Q(pk=id_valor)
                    except ValueError:
                        pass
                if data_inicio:
                    try:
                        data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
                    except ValueError:
                        pass
                if data_fim:
                    try:
                        data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
                    except ValueError:
                        pass
                if centro_custo_filtro:
                    filtros_base_concluidos &= Q(centro_custo=centro_custo_filtro)
                filtros_concluidos = filtros_base_concluidos
            else:
                filtros_concluidos = Q(pk__in=[])  # Nenhum resultado se o status não for CONCLUIDO
        elif tabela_atual == 'rejeitados':
            # Para rejeitados, verificar status_gestor
            if status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
                # O filtro base já inclui status_gestor=REJEITADO, então apenas manter
                # Mas vamos garantir que também verifica o campo status
                filtros_rejeitados = filtros_rejeitados & (Q(status=SolicitacaoReembolso.STATUS_REJEITADO) | Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO))
            else:
                filtros_rejeitados = Q(pk__in=[])  # Nenhum resultado se o status não for REJEITADO
        else:  # em-processo
            # Para em-processo, aplicar filtro de status específico
            # Substituir o filtro base para garantir que mostra APENAS o status selecionado
            # O filtro base de em-processo inclui várias condições, mas quando há filtro de status,
            # devemos mostrar APENAS o status selecionado
            filtros_base_em_processo = (
                Q(status=status_filtro, aprovado_por_gestor=request.user, concluido=False)
                & ~Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
                & ~Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
            )
            # Reaplicar filtros comuns que já foram aplicados
            if id_filtro:
                try:
                    id_valor = int(id_filtro)
                    filtros_base_em_processo &= Q(pk=id_valor)
                except ValueError:
                    pass
            if data_inicio:
                try:
                    data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
                except ValueError:
                    pass
            if data_fim:
                try:
                    data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__lte=data_fim_obj)
                except ValueError:
                    pass
            if centro_custo_filtro:
                filtros_base_em_processo &= Q(centro_custo=centro_custo_filtro)
            filtros_em_processo = filtros_base_em_processo
    
    # Filtro de tipo de despesa (via itens)
    if tipo_despesa_filtro:
        filtros_itens = Q(tipo_despesa=tipo_despesa_filtro)
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Se houver filtro de status, aplicar também no filtro de itens
        if status_filtro:
            filtros_itens &= Q(solicitacao__status=status_filtro)
        
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        # Aplicar apenas na tabela atual se houver filtro de status
        if status_filtro:
            if tabela_atual == 'concluidos':
                filtros_concluidos &= Q(pk__in=solicitacoes_ids)
            elif tabela_atual == 'rejeitados':
                filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            else:  # em-processo
                # Garantir que o filtro de status não seja sobrescrito
                filtros_em_processo = filtros_em_processo & Q(pk__in=solicitacoes_ids)
        else:
            filtros_em_processo &= Q(pk__in=solicitacoes_ids)
            filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            filtros_concluidos &= Q(pk__in=solicitacoes_ids)
    
    # Buscar solicitações nas 3 categorias com prefetch_related para evitar N+1
    em_processo_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_em_processo
    ).order_by('-criado_em')
    
    rejeitados_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_rejeitados
    ).order_by('-aprovado_em_gestor')
    
    concluidos_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_concluidos
    ).order_by('-concluido_em')
    
    # Paginação - 10 por página
    page_em_processo = request.GET.get('page_em_processo', 1)
    page_rejeitados = request.GET.get('page_rejeitados', 1)
    page_concluidos = request.GET.get('page_concluidos', 1)
    
    paginator_em_processo = Paginator(em_processo_queryset, 10)
    paginator_rejeitados = Paginator(rejeitados_queryset, 10)
    paginator_concluidos = Paginator(concluidos_queryset, 10)
    
    page_obj_em_processo = paginator_em_processo.get_page(page_em_processo)
    page_obj_rejeitados = paginator_rejeitados.get_page(page_rejeitados)
    page_obj_concluidos = paginator_concluidos.get_page(page_concluidos)
    
    # Consultar status DocuSign em paralelo para todas as solicitações
    em_processo_list = list(page_obj_em_processo)
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        em_processo_list,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Preparar dados para exibição - Em Processo
    em_processo_com_data = []
    for sol in em_processo_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        sol.status_descritivo = _get_status_descritivo(sol)
        em_processo_com_data.append(sol)
    
    rejeitados_list = list(page_obj_rejeitados)
    rejeitados_com_data = []
    for sol in rejeitados_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Adicionar status descritivo
        sol.status_descritivo = _get_status_descritivo(sol)
        rejeitados_com_data.append(sol)
    
    concluidos_list = list(page_obj_concluidos)
    concluidos_com_data = []
    for sol in concluidos_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Adicionar status descritivo
        sol.status_descritivo = _get_status_descritivo(sol)
        concluidos_com_data.append(sol)
    
    # Função helper para construir URL sem um filtro específico
    def get_url_without_filter(exclude_param):
        params = {}
        if data_inicio and exclude_param != 'data_inicio':
            params['data_inicio'] = data_inicio
        if data_fim and exclude_param != 'data_fim':
            params['data_fim'] = data_fim
        if status_filtro and exclude_param != 'status':
            params['status'] = status_filtro
        if centro_custo_filtro and exclude_param != 'centro_custo':
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro and exclude_param != 'tipo_despesa':
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro and exclude_param != 'id':
            params['id'] = id_filtro
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # Labels para os filtros - usar os nomes do STATUS_CHOICES
    status_labels = dict(SolicitacaoReembolso.STATUS_CHOICES)
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    
    # Construir lista de badges de filtros ativos
    active_filter_badges = []
    if data_inicio:
        active_filter_badges.append({
            'label': f'Data Início: {data_inicio}',
            'remove_url': get_url_without_filter('data_inicio')
        })
    if data_fim:
        active_filter_badges.append({
            'label': f'Data Fim: {data_fim}',
            'remove_url': get_url_without_filter('data_fim')
        })
    if status_filtro:
        active_filter_badges.append({
            'label': f'Status: {status_labels.get(status_filtro, status_filtro)}',
            'remove_url': get_url_without_filter('status')
        })
    if centro_custo_filtro:
        active_filter_badges.append({
            'label': f'Centro de Custo: {centro_labels.get(centro_custo_filtro, centro_custo_filtro)}',
            'remove_url': get_url_without_filter('centro_custo')
        })
    if tipo_despesa_filtro:
        active_filter_badges.append({
            'label': f'Tipo de Despesa: {tipo_labels.get(tipo_despesa_filtro, tipo_despesa_filtro)}',
            'remove_url': get_url_without_filter('tipo_despesa')
        })
    if id_filtro:
        active_filter_badges.append({
            'label': f'ID: #{id_filtro}',
            'remove_url': get_url_without_filter('id')
        })
    
    # Opções para status baseado na tabela atual
    # Em Processo: apenas status que aparecem nessa tabela
    # Concluídos: apenas CONCLUIDO
    # Rejeitados: apenas REJEITADO
    if tabela_atual == 'concluidos':
        status_choices = [
            (SolicitacaoReembolso.STATUS_CONCLUIDO, 'Concluído'),
        ]
    elif tabela_atual == 'rejeitados':
        status_choices = [
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
        ]
    else:  # em-processo
        status_choices = [
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aprovado - Aguardando pagamento'),
            (SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, 'Solicitação aprovada - Pagamento agendado'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando assinaturas'),
        ]
    
    return render(
        request,
        "intra/ultimos_reembolsos_gestor.html",
        {
            "em_processo": em_processo_com_data,
            "rejeitados": rejeitados_com_data,
            "concluidos": concluidos_com_data,
            "page_obj_em_processo": page_obj_em_processo,
            "page_obj_rejeitados": page_obj_rejeitados,
            "page_obj_concluidos": page_obj_concluidos,
            "tabela_atual": tabela_atual,
            "filtros": {
                "data_inicio": data_inicio,
                "data_fim": data_fim,
                "status": status_filtro,
                "centro_custo": centro_custo_filtro,
                "tipo_despesa": tipo_despesa_filtro,
                "id": id_filtro,
            },
            "status_choices": status_choices,
            "centros_custo": CENTROS_CUSTO,
            "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
            "active_filter_badges": active_filter_badges,
        },
    )


@login_required
def concluir_reembolso(request, pk):
    """Conclui uma solicitação de reembolso aprovada."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se está aprovado e não concluído
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_APROVADO:
        messages.error(request, "Apenas solicitações aprovadas podem ser concluídas.")
        return redirect("intra:ultimos_reembolsos")
    
    if sol.concluido:
        messages.warning(request, "Esta solicitação já foi concluída.")
        return redirect("intra:ultimos_reembolsos")
    
    if request.method == "POST":
        sol.concluido = True
        sol.concluido_em = timezone.now()
        sol.save()
        messages.success(request, f"Solicitação #{sol.pk} concluída com sucesso!")
        return redirect("intra:ultimos_reembolsos")
    
    return redirect("intra:ultimos_reembolsos")
