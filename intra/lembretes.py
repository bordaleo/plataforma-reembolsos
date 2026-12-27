"""E-mails que saem com o passar do tempo: falta assinar, e rascunho parado que será apagado.

O sistema não tem relógio próprio. Os prazos são conferidos quando alguém abre a tela de início, no máximo uma vez
por hora, e os e-mails saem em segundo plano.
"""
import logging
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
CADA = timedelta(days=7)
DESISTE = timedelta(days=60)  # depois disso, o aviso na tela de início continua
POR_VEZ = 20


def conferir(request):
    if not settings.DEMO and cache.add("lembretes", True, 60 * 60):
        segundo_plano.depois(_enviar, request)


def _enviar(request, por_vez=None, desiste=None):
    """Devolve quantos lembretes e avisos saíram e os números dos que falharam.

    `desiste`: depois de quantas falhas seguidas o e-mail é dado como fora do ar, e o resto fica para a próxima vez.
    """
    sairam, falharam = 0, []
    for pedidos, mandar in ((_sem_assinar(), _lembrar_assinatura), (_parados(), _avisar_rascunho)):
        seguidas = 0
        for pk in list(pedidos.values_list("pk", flat=True)[:por_vez or POR_VEZ]):
            try:
                saiu = mandar(pk, request)
            except Exception:
                logger.exception("Erro no lembrete da solicitação #%s", pk)
                saiu = False
            if saiu:
                sairam += 1
            elif saiu is False:
                falharam.append(pk)
            seguidas = seguidas + 1 if saiu is False else 0
            if seguidas == desiste:
                break
    return sairam, falharam


def _sem_assinar():
    """Pagos há até 60 dias, com assinatura no próprio sistema, e sem e-mail nos últimos 7. O DocuSign tem os dele."""
    if settings.ASSINATURA_PROVEDOR == "docusign":
        return S.objects.none()
    agora = timezone.now()
    return S.objects.annotate(pedida_em=Coalesce("assinatura_pedida_em", "pago_em")).filter(
        Q(envelope_id_docusign=None) | Q(envelope_id_docusign=""),
        pago=True, concluido=False, pago_em__gt=agora - DESISTE, pedida_em__lte=agora - CADA,
    ).exclude(status=S.STATUS_RASCUNHO).order_by("pedida_em", "pk")


def _lembrar_assinatura(pk, request):
    """Devolve se saiu algum e-mail, ou None se não havia a quem mandar."""
    # Quem marca primeiro manda: dois servidores não enviam o mesmo lembrete.
    if _sem_assinar().filter(pk=pk).order_by().update(assinatura_pedida_em=timezone.now()):
        sol = S.objects.get(pk=pk)
        faltam = [parte for parte in assinaturas.signatarios(sol) if not parte["assinatura"]]
        if len(assinaturas.avisar(sol, request, lembrete=True)) == len(faltam):
            # Nenhum e-mail saiu: tenta de novo em um dia, e não em sete.
            S.objects.filter(pk=pk).update(assinatura_pedida_em=timezone.now() - CADA + timedelta(days=1))
            return False if any(parte["entra"] and parte["email"] for parte in faltam) else None
        return True
    return None


def _parados():
    """A quem avisar. Sem conta ativa e e-mail, ninguém recebe o aviso, e o rascunho fica.

    O que falhou espera um dia e vai para o fim da fila: não tira a vez dos outros.
    """
    return privacidade.rascunhos_parados(privacidade.UM_ANO - privacidade.AVISO_ANTES).filter(
        Q(aviso_tentado_em=None) | Q(aviso_tentado_em__lt=timezone.now() - timedelta(days=1)),
        aviso_apagar_em=None, user__is_active=True,
    ).exclude(user__email="").order_by(F("aviso_tentado_em").asc(nulls_first=True), "parado_desde", "pk")


def _avisar_rascunho(pk, request):
    # Quem marca primeiro manda: dois servidores não enviam o mesmo aviso. A trava vem antes porque a fila olha
    # também a conta, e só uma consulta feita depois da espera enxerga o que o outro marcou.
    with transaction.atomic():
        S.objects.select_for_update().filter(pk=pk).first()
        if not _parados().filter(pk=pk).order_by().update(aviso_tentado_em=timezone.now()):
            return None
    sol = S.objects.select_related("user").get(pk=pk)
    sol.aviso_apagar_em = timezone.now()
    link = url_publica(request, f"{reverse('intra:reembolso')}?editar={pk}")
    if avisar_rascunho_parado(sol, privacidade.apaga_em(sol), link):
        # O prazo de 30 dias só começa com o aviso enviado, e não vale para o que foi salvo enquanto ele saía.
        S.objects.filter(pk=pk, status=S.STATUS_RASCUNHO, rascunho_em=sol.rascunho_em).update(
            aviso_apagar_em=sol.aviso_apagar_em
        )
        return True
    return False
