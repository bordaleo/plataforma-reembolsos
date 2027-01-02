"""O que acontece depois do pagamento: pedir assinaturas, aqui ou no DocuSign."""
import logging
from concurrent.futures import as_completed, ThreadPoolExecutor
from datetime import timezone as fuso

from django.contrib import messages
from django.core.cache import cache
from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q, Value
from django.db.models.functions import Concat
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import assinaturas, emails
from .docusign_integration import (
    cancelar_envelope, consultar_status_envelope, conta_confere, EnvelopeNaoAchado, EnvelopeRecusado,
    enviar_documento_para_assinatura, ErroDocusign, Prazo,
)
from .enderecos import SemTela
from .models import HistoricoReembolso, SolicitacaoReembolso
from .pdf_reembolso import ComprovanteIndisponivel, gerar_pdf
from .pessoas import conta_que_assina_como_gestor, gestor_que_assina, nome_de

logger = logging.getLogger(__name__)
ASSINOU = ("completed", "signed")
# O envelope acabou sem todas as assinaturas: o que houve, como as telas, o histórico e o e-mail contam.
NAO_ANDA = {"declined": "foi recusado", "voided": "foi cancelado ou venceu"}
PEDIR_DE_NOVO = " O financeiro precisa pedir a assinatura de novo."
NAO_ACHADO = "não foi encontrado"
CONFIRA_A_CONTA = "Confira se a conta é a mesma de quando ele foi enviado."


class PrecisaConfirmar(ErroDocusign):
    """O envelope não existe na conta do DocuSign. Outro só vai se o financeiro confirmar."""


def _nao_anda(sol):
    return (sol.status_docusign or "").lower() in NAO_ANDA


def _quando_concluiu(texto):
    """A hora em que todos assinaram, pelo DocuSign. Sem ela, ou se não der para ler, vale agora."""
    agora = timezone.now()
    try:
        quando = parse_datetime(texto or "")
    except (TypeError, ValueError):
        quando = None
    if not quando:
        return agora
    return min(agora, quando if timezone.is_aware(quando) else quando.replace(tzinfo=fuso.utc))


@transaction.atomic
def _guardar_status_docusign(sol, status, concluido_em=None):
    """Grava o status novo. Quando todos assinam, conclui o pedido pago uma vez só e registra.

    `concluido_em`: a hora da última assinatura, como o DocuSign a escreve.
    """
    # A resposta demora: se o envelope foi trocado no meio, ela fala do antigo e não vale.
    do_envelope = SolicitacaoReembolso.objects.filter(pk=sol.pk, envelope_id_docusign=sol.envelope_id_docusign)
    if status != sol.status_docusign:
        sol.status_docusign = status
        # O que terminou não volta: outro processo pode ter guardado uma resposta mais antiga.
        mudou = do_envelope.exclude(status_docusign__in=assinaturas.ENVELOPE_ENCERRADO).update(status_docusign=status)
        if mudou and _nao_anda(sol):
            HistoricoReembolso.objects.create(
                solicitacao=sol, acao="Assinatura interrompida no DocuSign",
                descricao=f"O envelope {sol.envelope_id_docusign} {NAO_ANDA[status.lower()]}. É preciso pedir a assinatura de novo.",
            )
    if status.lower() not in ASSINOU or sol.status == SolicitacaoReembolso.STATUS_CONCLUIDO:
        return
    if not sol.pago:
        return
    sol.status = SolicitacaoReembolso.STATUS_CONCLUIDO
    sol.concluido = True
    sol.concluido_em = sol.concluido_em or _quando_concluiu(concluido_em)
    concluiu = do_envelope.filter(pago=True).exclude(status=sol.status).update(
        status=sol.status, concluido=True, concluido_em=sol.concluido_em
    )
    if concluiu:
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao="Concluída",
            descricao="Concluída automaticamente: todas as partes assinaram no DocuSign.",
        )


def _quem_assina_agora(sol):
    """E-mail e nome de cada um, pelo número que recebe no envelope: 1 é quem pediu, e 2, o gestor."""
    email_gestor, nome_gestor = gestor_que_assina(sol)
    pessoas = {"1": (sol.user.email, nome_de(sol.user)), "2": (email_gestor, nome_gestor)}
    return {numero: ((email or "").strip().lower(), nome) for numero, (email, nome) in pessoas.items()}


def quem_mudou_de_email(sol, signers):
    """Os nomes de quem falta assinar com um e-mail que não é mais o dele. `signers`: quem está no envelope."""
    agora = _quem_assina_agora(sol)
    email_de_quem_pediu = agora["1"][0]
    if not signers or not email_de_quem_pediu:  # sem e-mail, não haveria como pedir de novo
        return []
    no_envelope, nomes = {str(s.get("recipientId")): s for s in signers}, []
    for numero, (email, nome) in agora.items():
        pessoa = no_envelope.get(numero)
        if pessoa is None:
            # Com o mesmo e-mail, quem pediu e o gestor são uma pessoa só no envelope.
            mudou = email != (no_envelope.get("1", {}).get("email") or "").strip().lower()
        else:
            mudou = (
                (pessoa.get("status") or "").lower() not in ASSINOU
                and email != (pessoa.get("email") or "").strip().lower()
            )
        if email and nome and mudou and nome not in nomes:
            nomes.append(nome)
    return nomes


def aviso_do_envelope(sol, signers):
    """Por que ninguém deve assinar este envelope, ou vazio."""
    if _nao_anda(sol):
        return f"O documento {NAO_ANDA[sol.status_docusign.lower()]} no DocuSign.{PEDIR_DE_NOVO}"
    if nomes := quem_mudou_de_email(sol, signers):
        return f"O e-mail de {' e de '.join(nomes)} mudou depois do envio ao DocuSign.{PEDIR_DE_NOVO}"
    return ""


def numero_no_envelope(user, sol):
    """O lugar desta pessoa no envelope, ou vazio. Vale a conta ligada ao pedido, como na assinatura interna."""
    papel = assinaturas.papel_de(user, sol)
    if papel:
        return "1" if papel == assinaturas.A.SOLICITANTE else "2"
    # O gestor indicado pelo e-mail, sem conta ligada ao pedido: o e-mail é tudo o que se sabe dele.
    email = (user.email or "").strip().lower()
    return "2" if email and not conta_que_assina_como_gestor(sol) and email == _quem_assina_agora(sol)["2"][0] else ""


def com_aviso(sol, info):
    """Acrescenta à situação do envelope o que impede a assinatura. Confere na hora: o e-mail muda sem o DocuSign saber."""
    if not info or not sol.envelope_id_docusign:
        return info
    if info.get("nao_achado") and not (sol.concluido or assinaturas.completa(sol)):
        return {**info, "aviso": "O DocuSign não encontrou o documento deste pedido. O financeiro precisa conferir."}
    aviso = aviso_do_envelope(sol, info["signers"])
    return {
        **info, "aviso": aviso, "email_mudou": bool(aviso) and not _nao_anda(sol),
        "ja_assinaram": [s["nome"] for s in info["signers"] if s["status"] in ASSINOU] if aviso else [],
    }


def _get_status_assinatura_docusign(solicitacao, use_cache=True, prazo=None):
    """Quem já assinou e quem falta. Guarda a resposta do DocuSign por 5 minutos, e a falha, por 1."""
    envelope_id = solicitacao.envelope_id_docusign
    if not envelope_id:
        return assinaturas.situacao(solicitacao)
    if _nao_anda(solicitacao):  # não muda mais: não há o que perguntar
        return {
            "status": solicitacao.status_docusign,
            "status_legivel": _traduzir_status_docusign(solicitacao.status_docusign),
            "signers": [],
            "aguardando_assinatura": [],
        }

    cache_key = f"docusign_status_{envelope_id}"
    guardado = cache.get(cache_key) if use_cache else None
    if guardado is not None:
        if guardado.get("status"):
            _guardar_status_docusign(solicitacao, guardado["status"], guardado.get("concluido_em"))
        return guardado

    try:
        resposta = consultar_status_envelope(envelope_id, prazo)
        status = resposta.get("status", solicitacao.status_docusign or "sent")
        _guardar_status_docusign(solicitacao, status, resposta.get("completedDateTime"))
        signers = [
            {
                "nome": pessoa.get("name", ""),
                "email": pessoa.get("email", ""),
                "status": pessoa.get("status", "").lower(),
                "routing_order": pessoa.get("routingOrder", ""),
                "recipientId": pessoa.get("recipientId"),
            }
            for pessoa in resposta.get("recipients", {}).get("signers", [])
        ]
        resultado = {
            "status": status,
            "status_legivel": _traduzir_status_docusign(status),
            "signers": signers,
            "concluido_em": resposta.get("completedDateTime"),
            # created = ainda não chegou a vez; sent/delivered = documento já enviado.
            "aguardando_assinatura": [
                s for s in signers if s["status"] in ("created", "sent", "delivered")
            ],
        }
        guardar, validade = cache.set, 300
    except Exception as e:
        logger.warning(f"Erro ao consultar status DocuSign: {e}")
        nao_achado, status = isinstance(e, EnvelopeNaoAchado), solicitacao.status_docusign or ""
        if not status and not nao_achado:
            return None
        resultado = {
            "status": status,
            "status_legivel": _traduzir_status_docusign(status),
            "signers": [],
            "aguardando_assinatura": [],
            "sem_resposta": True,
            "nao_achado": nao_achado,
        }
        # Uma falha passageira não tira a resposta boa, que continua só até o prazo dela. Quem chamou recebe a falha.
        guardar, validade = cache.set if nao_achado else cache.add, 60
    guardar(cache_key, resultado, validade)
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
    
    for sol in solicitacoes_para_consultar:
        resultados[sol.pk] = com_aviso(sol, resultados.get(sol.pk))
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


def _enviar_docusign_para_solicitacao(sol, comeco=None):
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
        pdf_bytes = gerar_pdf(sol, para_assinar=True, comeco=comeco)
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
    except (ErroDocusign, ComprovanteIndisponivel) as e:
        logger.error("Erro ao enviar solicitação #%s ao DocuSign: %s", sol.pk, e)
        return "error", str(e)
    except Exception:
        logger.exception("Erro ao enviar solicitação #%s ao DocuSign", sol.pk)
        return "error", "não foi possível enviar o documento ao DocuSign"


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


def liberar_novo_envelope(pk, user, confirmado=""):
    """Tira do pedido o envelope em que ninguém mais deve assinar, para outro poder ir. O pagamento não muda.

    É o recusado, o cancelado e o que tem um e-mail antigo de quem falta assinar. Devolve quem já tinha assinado
    este último e vai precisar assinar de novo. `confirmado`: o envelope que o financeiro aceitou trocar porque o
    DocuSign não o encontrou. Sem isso, levanta PrecisaConfirmar.
    """
    sol, prazo = SolicitacaoReembolso.objects.get(pk=pk), Prazo()
    envelope = sol.envelope_id_docusign
    ja_mudou = ErroDocusign("O pedido mudou depois da sua confirmação. Confira na lista antes de pedir de novo")
    if confirmado and confirmado != envelope:
        raise ja_mudou
    if not envelope:
        return []
    info = _get_status_assinatura_docusign(sol, use_cache=False, prazo=prazo)
    sumiu = bool(info and info.get("nao_achado")) and not assinaturas.completa(sol)
    if sumiu:
        if not conta_confere(prazo):
            raise ErroDocusign(
                "O DocuSign não encontrou o documento deste pedido nem confirmou a conta configurada aqui. Nada mudou. "
                "Peça a quem cuida do sistema para conferir a conta, o endereço e as chaves do DocuSign"
            )
        if not confirmado:
            raise PrecisaConfirmar(
                f"O DocuSign não encontrou o documento deste pedido. {CONFIRA_A_CONTA} Pedir de novo cria outro documento."
            )
    elif not info or info.get("sem_resposta"):
        raise ErroDocusign(
            "Esta solicitação já possui um envelope, e o DocuSign não respondeu sobre ele. Tente de novo em alguns minutos"
        )
    with transaction.atomic():
        sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=pk).first()
        # Outra pessoa pode ter pedido antes, ou desfeito o pagamento.
        if not sol or not sol.pago or sol.envelope_id_docusign != envelope:
            if confirmado:
                raise ja_mudou
            return []
        if _nao_anda(sol):
            assinaturas.descartar(sol, user, "O envelope foi recusado ou cancelado no DocuSign.")
            return []
        if sumiu:
            if sol.concluido or assinaturas.completa(sol):
                return []
            sol.status_docusign = "voided"  # não há o que cancelar lá
            assinaturas.descartar(
                sol, user, "O DocuSign não encontrou o envelope, e o financeiro confirmou o pedido de outro documento."
            )
            return []
        info = com_aviso(sol, info)
        if not info["email_mudou"] or assinaturas.completa(sol):
            return []
        # Cancela com o pedido travado e antes de mandar outro: nunca ficam dois valendo, e ninguém lê este
        # cancelamento como se fosse um problema.
        if not cancelar_envelope(envelope, motivo="O e-mail de quem assina mudou.", prazo=prazo):
            raise ErroDocusign(
                "O DocuSign não confirmou o cancelamento do envelope antigo, e outro não foi enviado. "
                "Tente de novo em alguns minutos"
            )
        sol.status_docusign = "voided"
        assinaturas.descartar(sol, user, info["aviso"].removesuffix(PEDIR_DE_NOVO))
        return info["ja_assinaram"]


def envelopes_em_aberto():
    """Pagos cujo envelope ainda espera assinatura no DocuSign."""
    return SolicitacaoReembolso.objects.filter(pago=True, concluido=False).exclude(
        Q(envelope_id_docusign=None) | Q(envelope_id_docusign="")
    ).exclude(status_docusign__in=assinaturas.ENVELOPE_ENCERRADO)


def consultar_envelopes(quantos, desiste):
    """Pergunta ao DocuSign pelos envelopes em aberto, sem ninguém abrir uma lista.

    Devolve quantos foram consultados, os números dos que falharam, se ele parou de responder e os envelopes que ele
    diz que não existem, com a conta conferida. `desiste`: depois de quantas falhas seguidas para.
    """
    pks = list(envelopes_em_aberto().order_by("pk").values_list("pk", flat=True))
    # Se não cabem todos num dia, cada dia começa de onde o anterior parou.
    inicio = timezone.localdate().toordinal() * quantos % len(pks) if len(pks) > quantos else 0
    consultados, falharam, seguidas, sumidos, conta_certa = 0, [], 0, [], None
    for pk in (pks[inicio:] + pks[:inicio])[:quantos]:
        sol = envelopes_em_aberto().filter(pk=pk).first()
        if not sol:
            continue  # alguém abriu a lista enquanto isso
        try:
            resposta = consultar_status_envelope(sol.envelope_id_docusign)
            _guardar_status_docusign(sol, resposta["status"], resposta.get("completedDateTime"))
            consultados, seguidas = consultados + 1, 0
        except Exception as erro:
            if isinstance(erro, EnvelopeNaoAchado):
                conta_certa = conta_confere() if conta_certa is None else conta_certa  # uma vez por execução
                if conta_certa:
                    sumidos.append(sol.envelope_id_docusign)
                    consultados, seguidas = consultados + 1, 0
                    continue
            logger.warning("Envelope da solicitação #%s não foi consultado (%s)", pk, type(erro).__name__)
            falharam.append(pk)
            # O que o DocuSign respondeu que não existe é problema só dele.
            seguidas = 0 if isinstance(erro, EnvelopeRecusado) else seguidas + 1
            if seguidas == desiste:
                return consultados, falharam, True, sumidos
    return consultados, falharam, False, sumidos


AVISADO = "Financeiro avisado por e-mail"


def _sem_avisar(sumidos=()):
    """Pedidos pagos com o envelope recusado, cancelado ou em `sumidos`, de que o financeiro ainda não soube por e-mail."""
    # Cada envelope avisa uma vez: o que for pedido de novo e recusado de novo é outro. Não ser encontrado e, depois,
    # ser recusado são duas notícias.
    avisados = HistoricoReembolso.objects.filter(
        solicitacao=OuterRef("pk"), acao=AVISADO,
        descricao__startswith=Concat(Value("O envelope "), OuterRef("envelope_id_docusign"), Value(" ")),
    )
    nao_achado = Q(descricao__endswith=f"{NAO_ACHADO}.")
    return SolicitacaoReembolso.objects.filter(
        Q(~Exists(avisados.exclude(nao_achado)), status_docusign__in=list(NAO_ANDA))
        | Q(~Exists(avisados.filter(nao_achado)), envelope_id_docusign__in=sumidos),
        pago=True, concluido=False,
    ).exclude(Q(envelope_id_docusign=None) | Q(envelope_id_docusign=""))


def avisar_interrompidos(tela, quantos, desiste, sumidos=()):
    """Conta ao financeiro, uma vez, cada envelope que acabou sem as assinaturas. Devolve os avisados e os que falharam."""
    avisados, falharam, seguidas = [], [], 0
    for pk in list(_sem_avisar(sumidos).order_by("pk").values_list("pk", flat=True)[:quantos]):
        if seguidas == desiste:
            falharam.append(pk)
            continue
        with transaction.atomic():
            # Com o pedido travado até registrar: dois comandos juntos mandam um e-mail só.
            if not SolicitacaoReembolso.objects.select_for_update().filter(pk=pk).first():
                continue
            sol = _sem_avisar(sumidos).filter(pk=pk).first()
            if not sol:
                continue
            o_que_houve = NAO_ANDA[sol.status_docusign.lower()] if _nao_anda(sol) else NAO_ACHADO
            confira = CONFIRA_A_CONTA if o_que_houve == NAO_ACHADO else ""
            if emails.avisar_envelope_interrompido(sol, tela, o_que_houve, confira):
                HistoricoReembolso.objects.create(
                    solicitacao=sol, acao=AVISADO, descricao=f"O envelope {sol.envelope_id_docusign} {o_que_houve}.",
                )
                avisados.append(pk)
                seguidas = 0
            else:
                falharam.append(pk)
                seguidas += 1
    return avisados, falharam


def dizer(request, texto):
    """Avisa na tela de quem está nela ou, no trabalho do dia, no resultado dele."""
    if isinstance(request, SemTela):
        request.recados.append(texto)
    else:
        messages.warning(request, texto, fail_silently=True)


def _pedir_assinaturas(sol, request):
    """
    Depois de pagar: guarda o documento e avisa quem assina, ou envia ao DocuSign.
    Retorna o mesmo que _enviar_docusign_para_solicitacao, ou ('sem_aviso', motivo) quando o
    documento está pronto e alguém não recebeu o e-mail. Falha fica no histórico.
    """
    falta, comeco = "", getattr(request, "comeco_dos_pagamentos", None)
    if assinaturas.interna(sol):
        try:
            falta = getattr(assinaturas.preparar(sol, request.user, comeco), "falta", "")
            sem_aviso = assinaturas.avisar(sol, request)
            resultado = ("sem_aviso", f"o e-mail não saiu para {' e '.join(sem_aviso)}") if sem_aviso else ("ok", None)
        except assinaturas.ErroAssinatura as erro:
            texto = str(erro).rstrip(".")
            resultado = "error", texto[:1].lower() + texto[1:]  # entra no meio de uma frase
        except Exception:
            logger.exception("Erro ao pedir assinaturas da solicitação #%s", sol.pk)
            resultado = "error", "não foi possível gerar o documento"
    else:
        resultado = _enviar_docusign_para_solicitacao(sol, comeco)
        if resultado[0] == "ok":
            falta = assinaturas.registrar_o_que_falta(sol, sol.sem_mostrar, request.user)
    if falta:
        dizer(request, f"#{sol.pk}: {falta}")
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
        messages.success(request, f"{inicio}Pedido marcado como pago. Quem precisa assinar foi avisado por e-mail.")
