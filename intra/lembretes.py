"""E-mails que saem com o passar do tempo: falta assinar, e rascunho parado que será apagado.

O sistema não tem relógio próprio. Quem confere os prazos é `tarefas_do_dia`, agendado no servidor, e também quem abre a
tela de início: no máximo uma vez por hora, com os e-mails em segundo plano.
"""
import logging
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from . import assinaturas, privacidade, segundo_plano
from .emails import avisar_rascunho_parado
from .enderecos import url_publica
from .models import SolicitacaoReembolso as S

logger = logging.getLogger(__name__)
CADA = assinaturas.ENTRE_LEMBRETES
FOLGA = timedelta(hours=3)  # quem roda todo dia na mesma hora não perde um dia por segundos
DESISTE = timedelta(days=60)  # depois disso, o aviso na tela de início continua
POR_VEZ = 20


def conferir(request):
    if not settings.DEMO and cache.add("lembretes", True, 60 * 60):
        segundo_plano.depois(_enviar, request)


def _enviar(request, por_vez=None, desiste=None):
    """Devolve quantos pedidos tiveram e-mail e aqueles em que algum e-mail falhou, com as pessoas, e os que deram erro.

    Quem falhou três vezes seguidas não é tentado de novo nesta execução: os outros pedidos dessa pessoa só entram na
    conta. Uma falha só pode ser passageira, e não tira os outros lembretes da pessoa.
    `desiste`: com quantas pessoas seguidas sem receber o e-mail é dado como fora do ar, e o resto fica para a próxima vez.
    """
    sairam, falharam, quebraram, falhas = 0, {}, [], Counter()
    for pedidos, mandar in ((_sem_assinar(), _lembrar_assinatura), (_parados(), _avisar_rascunho)):
        seguidas = set()
        for pk in list(pedidos.values_list("pk", flat=True)[:por_vez or POR_VEZ]):
            try:
                saiu, falhou = mandar(pk, request, falhas)
                if falhou:
                    falharam[pk] = falhou
            except Exception:
                logger.exception("Erro no lembrete da solicitação #%s", pk)
                saiu, falhou = False, {pk}
                quebraram.append(pk)
            sairam += saiu
            # Se um dos dois e-mails do pedido saiu, o servidor está no ar.
            seguidas = set() if saiu else seguidas | falhou
            if desiste and len(seguidas) >= desiste:
                break
    return sairam, falharam, quebraram


def _sem_assinar():
    """Com o pagamento registrado há até 60 dias, assinatura no próprio sistema e nenhum e-mail nos últimos 7. O DocuSign tem os dele."""
    if settings.ASSINATURA_PROVEDOR == "docusign":
        return S.objects.none()
    agora = timezone.now()
    registrado = assinaturas.pagamento_registrado_em()
    return S.objects.annotate(registrado=registrado, pedida_em=Coalesce("assinatura_pedida_em", registrado)).filter(
        Q(envelope_id_docusign=None) | Q(envelope_id_docusign=""),
        pago=True, concluido=False, registrado__gt=agora - DESISTE, pedida_em__lte=agora - CADA + FOLGA,
    ).exclude(status=S.STATUS_RASCUNHO).order_by("pedida_em", "pk")


def _lembrar_assinatura(pk, request, falhas=None):
    """Devolve se algum e-mail saiu e para quem falhou. Quem não tem conta ativa ou e-mail não conta como falha."""
    # Quem marca primeiro manda: dois servidores não enviam o mesmo lembrete.
    if _sem_assinar().filter(pk=pk).order_by().update(assinatura_pedida_em=assinaturas.para_lembrar_amanha()):
        sol = S.objects.get(pk=pk)
        faltam = [parte for parte in assinaturas.signatarios(sol) if not parte["assinatura"]]
        sem_aviso = assinaturas.avisar(sol, request, lembrete=True, falhas=falhas)
        return len(sem_aviso) < len(faltam), sol.email_falhou
    return False, set()


def _parados():
    """A quem avisar. Sem conta ativa e e-mail, ninguém recebe o aviso, e o rascunho fica.

    O que falhou espera um dia e vai para o fim da fila: não tira a vez dos outros.
    """
    return privacidade.rascunhos_parados(privacidade.UM_ANO - privacidade.AVISO_ANTES).filter(
        Q(aviso_tentado_em=None) | Q(aviso_tentado_em__lt=timezone.now() - timedelta(days=1) + FOLGA),
        aviso_apagar_em=None, user__is_active=True,
    ).exclude(user__email="").order_by(F("aviso_tentado_em").asc(nulls_first=True), "parado_desde", "pk")


def _avisar_rascunho(pk, request, falhas=None):
    # Quem marca primeiro manda: dois servidores não enviam o mesmo aviso. A trava vem antes porque a fila olha
    # também a conta, e só uma consulta feita depois da espera enxerga o que o outro marcou.
    with transaction.atomic():
        S.objects.select_for_update().filter(pk=pk).first()
        if not _parados().filter(pk=pk).order_by().update(aviso_tentado_em=timezone.now()):
            return False, set()
    sol = S.objects.select_related("user").get(pk=pk)
    sol.aviso_apagar_em = timezone.now()
    link = url_publica(request, f"{reverse('intra:reembolso')}?editar={pk}")
    falhas, chave = Counter() if falhas is None else falhas, sol.user.email
    if falhas[chave] < assinaturas.SEM_INSISTIR and avisar_rascunho_parado(sol, privacidade.apaga_em(sol), link):
        # O prazo de 30 dias só começa com o aviso enviado, e não vale para o que foi salvo enquanto ele saía.
        S.objects.filter(pk=pk, status=S.STATUS_RASCUNHO, rascunho_em=sol.rascunho_em).update(
            aviso_apagar_em=sol.aviso_apagar_em
        )
        falhas[chave] = 0
        return True, set()
    falhas[chave] += 1
    return False, {chave}
