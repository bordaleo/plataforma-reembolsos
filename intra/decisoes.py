"""Aprovar, rejeitar, pagar e concluir.

Toda mudança de dinheiro passa por aqui. Cada função trava o pedido no banco, confere
de novo se a pessoa pode agir, grava e registra no histórico, tudo junto. Assim, dois
cliques ou duas pessoas ao mesmo tempo não decidem nem pagam duas vezes. Os e-mails
saem só depois que a decisão foi gravada.
"""
import logging
import time
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import assinaturas, empresa
from .emails import (
    _enviar_email_aprovacao_final,
    _enviar_email_aprovacao_gestor,
    _enviar_email_nova_solicitacao_gestor_admin,
    _moeda,
)
from .filtros import q_concluido
from .models import DocumentoAssinatura, HistoricoReembolso, SolicitacaoReembolso as S
from .pedido_assinatura import _pedir_assinaturas, dizer
from .permissao import financeiro_ativo, pode_decidir_como_gestor
from .pessoas import CONTA_PARADA, contas_excluidas, segurar
from .situacao import aprovador_saiu, versao as versao_atual
from .textos import ate, quais, tempo_acabou

logger = logging.getLogger(__name__)
DATA_PASSADA = "A data do pagamento já passou. Se o dinheiro já saiu, marque como pago."
APROVADOR_SAIU = (
    "A conta de quem aprovou este pedido como gestor foi excluída, e ninguém poderia assinar por ela. "
    "Em Modificar, indique outro gestor e escolha Aguarda gestor."
)
# Depois disto, a requisição não começa outro pedido: o último ainda precisa montar o documento e mandar os e-mails.
SEGUNDOS_PARA_COMECAR = 20
FALTA_MOTIVO = "É obrigatório informar o motivo da rejeição."


class NaoPermitido(Exception):
    """A decisão não pode ser tomada. O texto já serve para mostrar à pessoa."""


class PedidoMudou(NaoPermitido):
    """A pessoa ia aprovar ou pagar algo diferente do que estava na tela dela."""


def _conferir_versao(sol, versao):
    """Com o pedido travado e antes de gravar. None é para quem não decide por uma tela."""
    if versao is not None and not constant_time_compare(versao, versao_atual(sol.pk)):
        raise PedidoMudou(
            f"O pedido #{sol.pk} mudou enquanto a tela estava aberta, e nada foi feito. "
            "Confira os dados atuais e decida de novo."
        )


def travar(pk, user=None):
    """Lê o pedido e o segura até o fim da transação, com a conta de quem decide."""
    sol = S.objects.select_for_update().filter(pk=pk).first()
    if not sol:
        raise NaoPermitido("Esta solicitação não existe mais.")
    if user and not segurar(user):
        raise NaoPermitido(CONTA_PARADA)
    return sol


def _abertos(**campos):
    """Nem pagos nem concluídos: um registro antigo pode já estar pago e ainda ter decisão pendente."""
    return S.objects.filter(pago=False, **campos).exclude(q_concluido())


def _concluido(sol):
    return sol.concluido or sol.status == S.STATUS_CONCLUIDO


def fila_do_gestor(user):
    """Pedidos que esperam a primeira aprovação desta pessoa, menos os dela mesma."""
    return (
        _abertos(gestor=user, status_gestor=S.STATUS_PENDENTE)
        .exclude(status=S.STATUS_RASCUNHO)
        .exclude(user=user)
    )


def _esperam_o_financeiro():
    return _abertos(
        status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_PENDENTE
    ).exclude(status=S.STATUS_RASCUNHO)


def fila_do_financeiro(user):
    """Pedidos aprovados pelo gestor que esperam a segunda aprovação desta pessoa."""
    fila = _esperam_o_financeiro()
    if empresa.atual().pessoas_diferentes:
        fila = fila.exclude(aprovado_por_gestor=user)
    return fila if empresa.atual().financeiro_aprova_proprio else fila.exclude(user=user)


def _em_nenhuma_fila(parados, fila):
    """Quantos destes pedidos não estão na fila de ninguém do financeiro."""
    parados = set(parados.values_list("pk", flat=True))
    for user in financeiro_ativo():
        parados -= set(fila(user).values_list("pk", flat=True))
    return len(parados)


def sem_quem_decida():
    """Quantos pedidos esperam a segunda aprovação e, pelas regras da empresa, ninguém do financeiro pode dar."""
    regras = empresa.atual()
    if regras.financeiro_aprova_proprio and not regras.pessoas_diferentes:
        return 0
    return _em_nenhuma_fila(_esperam_o_financeiro(), fila_do_financeiro)


def _esperam_o_pagamento():
    """Já aprovados e ainda nem pagos nem agendados. O agendado o sistema paga sozinho na data."""
    return _abertos(
        status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_APROVADO
    ).exclude(status__in=(S.STATUS_RASCUNHO, S.STATUS_PAGAMENTO_AGENDADO))


def sem_quem_pague():
    """Quantos pedidos esperam o pagamento e, pelas regras da empresa, ninguém do financeiro pode pagar."""
    if empresa.atual().financeiro_aprova_proprio:
        return 0
    return _em_nenhuma_fila(_esperam_o_pagamento(), fila_de_pagamento)


def fila_de_pagamento(user):
    """Pedidos que o financeiro já aprovou e ainda não pagou nem agendou."""
    fila = _esperam_o_pagamento()
    return fila if empresa.atual().financeiro_aprova_proprio else fila.exclude(user=user)


def quantos_esperam(user, como_gestor, como_financeiro):
    """Quantos pedidos esperam a decisão desta pessoa, nos papéis que ela tem."""
    papeis = ((como_gestor, fila_do_gestor), (como_financeiro, fila_do_financeiro))
    return sum(fila(user).count() for tem, fila in papeis if tem)


def _registrar(sol, user, acao, descricao):
    HistoricoReembolso.objects.create(solicitacao=sol, usuario=user, acao=acao, descricao=descricao)


def _no_lote(em_lote):
    return " (em lote)" if em_lote else ""


def decidir_como_gestor(pk, user, aprovar, request, motivo="", em_lote=False, versao=None):
    """Primeira aprovação: só o gestor indicado, e nunca no próprio pedido."""
    motivo = ate(500, motivo)
    if not aprovar and not motivo:
        raise NaoPermitido(FALTA_MOTIVO)
    with transaction.atomic():
        sol = travar(pk, user)
        if sol.status == S.STATUS_RASCUNHO or sol.status_gestor != S.STATUS_PENDENTE or sol.pago or _concluido(sol):
            raise NaoPermitido("Esta solicitação já foi processada pelo gestor.")
        if sol.user_id == user.pk:
            raise NaoPermitido("Você não pode aprovar o próprio pedido.")
        if not pode_decidir_como_gestor(user, sol):
            raise NaoPermitido("Você não é o gestor indicado nesta solicitação.")
        if aprovar:
            _conferir_versao(sol, versao)
        sol.aprovado_por_gestor = user
        sol.aprovado_em_gestor = timezone.now()
        sol.motivo_rejeicao_gestor = "" if aprovar else motivo
        if aprovar:
            sol.status_gestor = S.STATUS_APROVADO
            sol.so_gestor_decide = False
            texto = f"Solicitação aprovada pelo gestor{_no_lote(em_lote)}. Valor total: {_moeda(sol.valor_total)}"
        else:
            sol.status_gestor = sol.status = S.STATUS_REJEITADO
            texto = f"Rejeitada pelo gestor{_no_lote(em_lote)}. Motivo: {motivo}"
        sol.save()
        _registrar(sol, user, "Aprovada pelo gestor" if aprovar else "Rejeitada pelo gestor", texto)
    _enviar_email_aprovacao_gestor(sol, aprovado=aprovar)
    if aprovar:
        _enviar_email_nova_solicitacao_gestor_admin(sol, request)
    return sol


def _conferir_vez_do_financeiro(sol, user):
    if sol.status_gestor != S.STATUS_APROVADO:
        raise NaoPermitido("Esta solicitação ainda não foi aprovada pelo gestor.")
    if sol.status_gestor_admin != S.STATUS_PENDENTE or sol.pago or _concluido(sol):
        raise NaoPermitido("Esta solicitação já foi processada pelo gestor administrativo.")
    if empresa.bloqueia_proprio_pedido(user, sol):
        raise NaoPermitido("Outra pessoa do financeiro precisa decidir o seu pedido.")
    if empresa.bloqueia_segunda_aprovacao(user, sol):
        raise NaoPermitido("Você já deu a primeira aprovação. Outra pessoa do financeiro precisa dar a segunda.")


def _aprovar_no_financeiro(sol, user, em_lote=False):
    _conferir_vez_do_financeiro(sol, user)
    sol.status_gestor_admin = S.STATUS_APROVADO
    sol.status = S.STATUS_AGUARDANDO_PAGAMENTO
    sol.pago = False
    sol.data_pagamento_programada = None
    sol.aprovado_por_gestor_admin = user
    sol.aprovado_em_gestor_admin = timezone.now()
    sol.motivo_rejeicao_gestor_admin = ""
    _registrar(
        sol, user, "Aprovada pelo gestor administrativo",
        f"Solicitação aprovada pelo gestor administrativo{_no_lote(em_lote)}. Valor total: {_moeda(sol.valor_total)}.",
    )


def aprovar_no_financeiro(pk, user, versao=None):
    """Segunda aprovação, sem pagar ainda."""
    with transaction.atomic():
        sol = travar(pk, user)
        _aprovar_no_financeiro(sol, user)
        _conferir_versao(sol, versao)
        sol.save()
    _enviar_email_aprovacao_final(sol, aprovado=True)
    return sol


def rejeitar_no_financeiro(pk, user, motivo, em_lote=False):
    motivo = ate(500, motivo)
    if not motivo:
        raise NaoPermitido(FALTA_MOTIVO)
    with transaction.atomic():
        sol = travar(pk, user)
        _conferir_vez_do_financeiro(sol, user)
        sol.status_gestor_admin = sol.status = S.STATUS_REJEITADO
        sol.aprovado_por_gestor_admin = user
        sol.aprovado_em_gestor_admin = timezone.now()
        sol.motivo_rejeicao_gestor_admin = motivo
        sol.save()
        _registrar(
            sol, user, "Rejeitada pelo gestor administrativo",
            f"Rejeitada pelo gestor administrativo{_no_lote(em_lote)}. Motivo: {motivo}",
        )
    _enviar_email_aprovacao_final(sol, aprovado=False)
    return sol


def _conferir_pagamento(sol, user):
    if sol.pago:
        raise NaoPermitido("Esta solicitação já foi paga.")
    if _concluido(sol):
        raise NaoPermitido("Esta solicitação já foi concluída.")
    if not sol.status_gestor == sol.status_gestor_admin == S.STATUS_APROVADO:
        raise NaoPermitido("Esta solicitação não pode ser marcada como paga.")
    if aprovador_saiu(sol):
        raise NaoPermitido(APROVADOR_SAIU)
    if user and empresa.bloqueia_proprio_pedido(user, sol):
        raise NaoPermitido("Outra pessoa do financeiro precisa pagar o seu pedido.")


def _marcar_paga(sol, user, texto, dia=None):
    """`dia`: a data programada. Registrado com atraso, o pagamento fica com ela, e não com o dia do registro."""
    _conferir_pagamento(sol, user)
    sol.pago = True
    atrasado = dia and dia < timezone.localdate()
    sol.pago_em = timezone.make_aware(datetime(dia.year, dia.month, dia.day, 12)) if atrasado else timezone.now()
    sol.status = S.STATUS_PAGO_AGUARDANDO_ASSINATURAS
    sol.data_pagamento_programada = None
    sol.save()
    assinaturas.descartar(sol, user)
    _registrar(sol, user, "PAGAMENTO_REALIZADO", f"{texto} Valor: {_moeda(sol.valor_total)}.")


def _agendar(sol, user, data, em_lote):
    _conferir_pagamento(sol, user)
    anterior = sol.data_pagamento_programada
    sol.data_pagamento_programada = data
    sol.status = S.STATUS_PAGAMENTO_AGENDADO
    sol.save()
    if not anterior:
        _registrar(
            sol, user, "PROGRAMACAO_PAGAMENTO",
            f"Data de pagamento programada para {data:%d/%m/%Y}{_no_lote(em_lote)}",
        )
    elif anterior != data:
        _registrar(
            sol, user, "ALTERACAO_DATA_PAGAMENTO",
            f"Data de pagamento alterada de {anterior:%d/%m/%Y} para {data:%d/%m/%Y}",
        )


def marcar_paga(pk, user, request, versao=None):
    """Registra o pagamento de um pedido já aprovado. Devolve o resultado do pedido de assinatura."""
    with transaction.atomic():
        sol = travar(pk, user)
        _conferir_pagamento(sol, user)
        _conferir_versao(sol, versao)
        _marcar_paga(sol, user, "Marcada como paga.")
    return _pedir_assinaturas(sol, request)


def pagar_ou_agendar(pk, user, request, data=None, em_lote=False, versao=None):
    """Aprova no financeiro, se faltar, e paga ou agenda. Data de hoje paga já.

    Devolve (agendou, resultado do pedido de assinatura).
    """
    if data and data < timezone.localdate():
        raise NaoPermitido(DATA_PASSADA)
    agendou = bool(data) and data > timezone.localdate()
    with transaction.atomic():
        sol = travar(pk, user)
        if sol.pago:
            raise NaoPermitido("Esta solicitação já foi paga.")
        aprovou = sol.status_gestor_admin != S.STATUS_APROVADO
        if aprovou:
            _aprovar_no_financeiro(sol, user, em_lote)
        _conferir_pagamento(sol, user)
        _conferir_versao(sol, versao)
        if agendou:
            _agendar(sol, user, data, em_lote)
        else:
            _marcar_paga(sol, user, f"Marcada como paga{_no_lote(em_lote)}.")
    if aprovou:
        _enviar_email_aprovacao_final(sol, aprovado=True)
    return agendou, None if agendou else _pedir_assinaturas(sol, request)


def processar_pagamentos_programados(request):
    """Quando alguém abre as listas: até 10 pedidos, no máximo uma vez por minuto."""
    if cache.add("processar_pagamentos_programados", True, 60):
        request.comeco_dos_pagamentos = time.monotonic()
        pagos, _, falharam, *_ = pagar_programados(request, 10)
        sem_pedido, sem_pagar = [pk for pk in falharam if pk in pagos], [pk for pk in falharam if pk not in pagos]
        if sem_pedido:
            consta = "constam como pagos" if len(sem_pedido) > 1 else "consta como pago"
            dizer(
                request, f"Pagamentos programados: {quais(sem_pedido)} já {consta}, mas o pedido de assinatura falhou. "
                "Use Pedir assinatura em Últimos reembolsos.",
            )
        if sem_pagar:
            dizer(request, f"Pagamentos programados: não foi possível pagar {quais(sem_pagar)}. Abra cada um para ver.")


def ha_tempo(request):
    """Se dá para começar outro pedido nesta requisição. O servidor derruba a que passa de 60 segundos."""
    return time.monotonic() < request.comeco_dos_pagamentos + SEGUNDOS_PARA_COMECAR


def programados_vencidos():
    """Agendados cuja data chegou e que o sistema ainda não registrou como pagos."""
    return S.objects.filter(
        data_pagamento_programada__lte=timezone.localdate(),
        pago=False, concluido=False,
        status_gestor=S.STATUS_APROVADO,
        status_gestor_admin=S.STATUS_APROVADO,
        status=S.STATUS_PAGAMENTO_AGENDADO,
    )


def pagar_programados(request, quantos=None, desiste=None):
    """Marca como pagos os pedidos cuja data chegou. Devolve os números: pagos, parados, com falha, sem e-mail e sem aviso.

    Parado é o que não pode ser pago porque o aprovador saiu. Está em "com falha" também o que foi pago e ficou sem o
    pedido de assinatura. Sem e-mail é o que foi pago, com a assinatura pedida, mas algum e-mail falhou. Sem aviso é o que tem alguém sem conta ativa ou sem e-mail, que precisa
    saber por outro caminho que falta assinar. `desiste`: depois de quantas falhas seguidas os outros são pagos sem
    pedir a assinatura agora.
    """
    pagos, falharam, sem_email, sem_aviso, seguidas = [], [], [], [], 0
    chegou = programados_vencidos()
    # Quem saiu não ocupa a vez dos outros.
    parados = list(chegou.filter(aprovado_por_gestor__in=contas_excluidas()).values_list("pk", flat=True))
    vencidos = chegou.exclude(pk__in=parados).order_by("data_pagamento_programada", "pk").values_list("pk", flat=True)[:quantos]
    vencidos = list(vencidos)
    for posicao, pk in enumerate(vencidos):
        if posicao and hasattr(request, "comeco_dos_pagamentos") and not ha_tempo(request):
            dizer(
                request, f"Pagamentos programados: o {tempo_acabou(vencidos[posicao:])}, e "
                "o sistema tenta de novo quando alguém abrir esta lista.",
            )
            break
        try:
            with transaction.atomic():
                sol = travar(pk)
                data = sol.data_pagamento_programada
                if sol.status != S.STATUS_PAGAMENTO_AGENDADO or not data or data > timezone.localdate():
                    continue  # alguém mudou a data ou a situação enquanto isso
                _marcar_paga(sol, None, f"Paga automaticamente na data programada, {data:%d/%m/%Y}.", data)
            pagos.append(pk)
            resultado = "error" if seguidas == desiste else _pedir_assinaturas(sol, request)[0]
            if resultado == "error":
                falharam.append(pk)
            elif getattr(sol, "email_falhou", False):
                sem_email.append(pk)
            if getattr(sol, "sem_contato", False):
                sem_aviso.append(pk)
            if seguidas != desiste:
                seguidas = seguidas + 1 if resultado == "error" else 0
        except NaoPermitido:
            continue
        except Exception:
            logger.exception("Erro no pagamento programado da solicitação #%s", pk)
            falharam.append(pk)
    return pagos, parados, falharam, sem_email, sem_aviso


def pedir_assinaturas_que_faltam(request):
    """O pagamento foi gravado, mas as assinaturas não foram pedidas: algo falhou, ou o sistema parou no meio.

    No próprio sistema, tenta de novo até 7 dias depois do registro do pagamento. No DocuSign, só aponta, até 60 dias: se
    a resposta dele se perdeu, o envelope pode existir, e pedir sozinho criaria outro igual. A última hora fica de fora,
    porque pode ser de alguém pagando agora.

    Devolve quantos foram pedidos e os números daqueles em que algum e-mail falhou, dos que continuam sem pedido e dos que
    têm alguém sem conta ativa ou sem e-mail.
    """
    agora, no_docusign = timezone.now(), settings.ASSINATURA_PROVEDOR == "docusign"
    # O documento vigente mostra que a assinatura foi pedida aqui, mesmo que hoje o provedor seja outro.
    vigentes = DocumentoAssinatura.objects.filter(solicitacao=OuterRef("pk"), substituido_em=None)
    fila = S.objects.annotate(registrado=assinaturas.pagamento_registrado_em()).filter(
        Q(envelope_id_docusign=None) | Q(envelope_id_docusign=""), pago=True, concluido=False,
        registrado__lt=agora - timedelta(hours=1), registrado__gt=agora - timedelta(days=60 if no_docusign else 7),
    ).exclude(status=S.STATUS_RASCUNHO)
    if no_docusign:
        return 0, [], list(fila.filter(~Exists(vigentes)).order_by("pk").values_list("pk", flat=True)), []
    fila = fila.filter(~Exists(vigentes) | Q(assinatura_pedida_em=None))
    pedidos, sem_email, faltam, sem_aviso = 0, [], [], []
    for pk in list(fila.order_by("pago_em", "pk").values_list("pk", flat=True)):
        sol = fila.filter(pk=pk).first()  # de novo: alguém pode ter pedido pela tela enquanto a fila andava
        if not sol:
            continue
        try:
            resultado = _pedir_assinaturas(sol, request)[0]
        except Exception:
            logger.exception("Erro ao pedir de novo as assinaturas da solicitação #%s", pk)
            resultado = "error"
        if resultado == "error":
            faltam.append(pk)
            continue
        pedidos += 1
        if getattr(sol, "email_falhou", False):
            sem_email.append(pk)
        if getattr(sol, "sem_contato", False):
            sem_aviso.append(pk)
    return pedidos, sem_email, faltam, sem_aviso


def concluir(pk, user):
    """Encerra um pedido aprovado, pago e assinado por todos."""
    with transaction.atomic():
        sol = travar(pk, user)
        if sol.concluido:
            raise NaoPermitido("Esta solicitação já foi concluída.")
        if sol.status_gestor_admin != S.STATUS_APROVADO:
            raise NaoPermitido("Apenas solicitações aprovadas podem ser concluídas.")
        if not sol.pago:
            raise NaoPermitido("Esta solicitação ainda não foi paga.")
        if not assinaturas.completa(sol):
            raise NaoPermitido("A solicitação ainda não foi assinada por todas as partes.")
        sol.concluido = True
        sol.concluido_em = timezone.now()
        sol.status = S.STATUS_CONCLUIDO
        sol.save()
        _registrar(sol, user, "Concluída", "Solicitação concluída pelo gestor administrativo.")
    return sol
