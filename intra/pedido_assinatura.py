"""O que acontece depois do pagamento: pedir assinaturas, aqui ou no DocuSign."""
import logging
from concurrent.futures import as_completed, ThreadPoolExecutor

from django.contrib import messages
from django.core.cache import cache
from django.db import connection, transaction
from django.utils import timezone

from . import assinaturas
from .docusign_integration import consultar_status_envelope, enviar_documento_para_assinatura
from .models import HistoricoReembolso, SolicitacaoReembolso
from .pdf_reembolso import gerar_pdf
from .pessoas import gestor_que_assina, nome_de

logger = logging.getLogger(__name__)


def _guardar_status_docusign(sol, status):
    """Grava o status novo. Quando todos assinam, conclui o pedido pago uma vez só e registra."""
    # A resposta demora: se o envelope foi trocado no meio, ela fala do antigo e não vale.
    do_envelope = SolicitacaoReembolso.objects.filter(pk=sol.pk, envelope_id_docusign=sol.envelope_id_docusign)
    if status != sol.status_docusign:
        sol.status_docusign = status
        do_envelope.update(status_docusign=status)
    if status.lower() not in ("completed", "signed") or sol.status == SolicitacaoReembolso.STATUS_CONCLUIDO:
        return
    if not sol.pago:
        return
    sol.status = SolicitacaoReembolso.STATUS_CONCLUIDO
    sol.concluido = True
    sol.concluido_em = sol.concluido_em or timezone.now()
    concluiu = do_envelope.filter(pago=True).exclude(status=sol.status).update(
        status=sol.status, concluido=True, concluido_em=sol.concluido_em
    )
    if concluiu:
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao="Concluída",
            descricao="Concluída automaticamente: todas as partes assinaram no DocuSign.",
        )


def _get_status_assinatura_docusign(solicitacao, use_cache=True):
    """Quem já assinou e quem falta. Guarda a resposta do DocuSign por 5 minutos."""
    envelope_id = solicitacao.envelope_id_docusign
    if not envelope_id:
        return assinaturas.situacao(solicitacao)

    cache_key = f"docusign_status_{envelope_id}"
    guardado = cache.get(cache_key) if use_cache else None
    if guardado is not None:
        if guardado.get("status"):
            _guardar_status_docusign(solicitacao, guardado["status"])
        return guardado

    try:
        resposta = consultar_status_envelope(envelope_id)
        status = resposta.get("status", solicitacao.status_docusign or "sent")
        _guardar_status_docusign(solicitacao, status)
        signers = [
            {
                "nome": pessoa.get("name", ""),
                "email": pessoa.get("email", ""),
                "status": pessoa.get("status", "").lower(),
                "routing_order": pessoa.get("routingOrder", ""),
            }
            for pessoa in resposta.get("recipients", {}).get("signers", [])
        ]
        resultado = {
            "status": status,
            "status_legivel": _traduzir_status_docusign(status),
            "signers": signers,
            # created = ainda não chegou a vez; sent/delivered = documento já enviado.
            "aguardando_assinatura": [
                s for s in signers if s["status"] in ("created", "sent", "delivered")
            ],
        }
        validade = 300
    except Exception as e:
        logger.warning(f"Erro ao consultar status DocuSign: {e}")
        if not solicitacao.status_docusign:
            return None
        resultado = {
            "status": solicitacao.status_docusign,
            "status_legivel": _traduzir_status_docusign(solicitacao.status_docusign),
            "signers": [],
            "aguardando_assinatura": [],
        }
        validade = 60
    cache.set(cache_key, resultado, validade)
    return resultado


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
        finally:
            connection.close()  # a desta linha de execução: o Django só fecha sozinho a da página
    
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


def _enviar_docusign_para_solicitacao(sol):
    """
    Gera o PDF e envia ao DocuSign se a solicitação estiver paga e ainda sem envelope.
    Evita criar um segundo envelope quando já existe ID salvo.
    Retorna ('ok', None), ('skipped', motivo) ou ('error', mensagem).
    """
    if sol.envelope_id_docusign:
        return "skipped", "já existe envelope DocuSign"
    nome_solicitante, email_solicitante = nome_de(sol.user), (sol.user.email or "").strip()
    if not email_solicitante:
        logger.warning(
            "DocuSign não enviado: solicitação #%s sem e-mail do solicitante.",
            sol.pk,
        )
        return "error", "E-mail do solicitante não encontrado"
    try:
        sol.refresh_from_db()
        enviado = assinaturas.retrato(sol)
        pdf_bytes = gerar_pdf(sol, para_assinar=True)
        email_gestor, nome_gestor = gestor_que_assina(sol)
        resposta = enviar_documento_para_assinatura(
            pdf_bytes=pdf_bytes,
            email_solicitante=email_solicitante,
            nome_solicitante=nome_solicitante,
            email_gestor=email_gestor,
            nome_gestor=nome_gestor,
        )
        envelope_id = resposta.get("envelopeId")
        status_envelope = resposta.get("status", "sent")
        outro = _guardar_envelope(sol, envelope_id, status_envelope, enviado)
        if outro:
            assinaturas.cancelar_no_docusign(sol.pk, envelope_id)
        if outro == JA_TEM:
            return "skipped", "já existe envelope DocuSign"
        if outro:
            return "error", "o pedido mudou durante o envio ao DocuSign. Peça a assinatura de novo"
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


JA_TEM, MUDOU = "ja tem", "mudou"


def _guardar_envelope(sol, envelope_id, status, enviado):
    """Só vale para o pedido que foi enviado: o envio demora, e ele pode mudar no meio. Devolve por que não valeu."""
    with transaction.atomic():
        atual = SolicitacaoReembolso.objects.select_for_update().filter(pk=sol.pk).first()
        if atual and atual.pago and atual.envelope_id_docusign:
            return JA_TEM  # duas pessoas pediram ao mesmo tempo: vale o que já está lá, também se o pedido mudou
        if not atual or not atual.pago or assinaturas.retrato(atual) != enviado:
            return MUDOU
        sol.envelope_id_docusign, sol.status_docusign = envelope_id, status
        sol.save(update_fields=["envelope_id_docusign", "status_docusign"])
    return ""


def _pedir_assinaturas(sol, request):
    """
    Depois de pagar: guarda o documento e avisa quem assina, ou envia ao DocuSign.
    Retorna o mesmo que _enviar_docusign_para_solicitacao, ou ('sem_aviso', motivo) quando o
    documento está pronto e alguém não recebeu o e-mail. Com 'ok', o motivo diz que comprovante não aparece no documento. Falha fica no histórico.
    """
    fora = []
    if assinaturas.interna(sol):
        try:
            fora = getattr(assinaturas.preparar(sol), "sem_mostrar", [])
            sem_aviso = assinaturas.avisar(sol, request)
            resultado = ("sem_aviso", f"o e-mail não saiu para {' e '.join(sem_aviso)}") if sem_aviso else ("ok", None)
        except assinaturas.ErroAssinatura as erro:
            resultado = "error", str(erro).rstrip(".")
        except Exception:
            logger.exception("Erro ao pedir assinaturas da solicitação #%s", sol.pk)
            resultado = "error", "não foi possível gerar o documento"
    else:
        resultado = _enviar_docusign_para_solicitacao(sol)
        fora = getattr(sol, "sem_mostrar", [])
    if fora and resultado[0] in ("ok", "sem_aviso"):
        # Quem paga precisa saber: o documento diz que o comprovante não aparece, e ninguém mais avisa.
        numeros = " e ".join(filter(None, (", ".join(map(str, fora[:-1])), str(fora[-1]))))
        falta = f"No documento não {'aparecem os comprovantes dos itens' if len(fora) > 1 else 'aparece o comprovante do item'} {numeros}."
        HistoricoReembolso.objects.create(
            solicitacao=sol, usuario=request.user, acao="Comprovante fora do documento", descricao=falta,
        )
        resultado = resultado[0], f"{resultado[1]}. {falta[:-1]}" if resultado[1] else falta
    if resultado[0] in ("error", "sem_aviso"):
        falhou = resultado[0] == "error"
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            usuario=request.user,
            acao="Pedido de assinatura falhou" if falhou else "Aviso de assinatura não enviado",
            descricao=("As assinaturas não foram pedidas: " if falhou else "O documento está pronto, mas ") + resultado[1][:400],
        )
    return resultado


def _avisar_pagamento(request, resultado, inicio=""):
    """Mensagem única para quem acabou de marcar como paga."""
    tag, erro = resultado
    if tag == "error":
        messages.warning(
            request,
            f"{inicio}Solicitação marcada como paga, mas o pedido de assinatura falhou: {erro}.",
        )
    elif tag == "sem_aviso":
        messages.warning(
            request, f"{inicio}Solicitação marcada como paga, mas {erro}. Peça que entre na plataforma para assinar.",
        )
    else:
        texto = f"{inicio}Pedido marcado como pago. Quem precisa assinar foi avisado por e-mail."
        if erro and tag == "ok":
            messages.warning(request, f"{texto} {erro}")
        else:
            messages.success(request, texto)
