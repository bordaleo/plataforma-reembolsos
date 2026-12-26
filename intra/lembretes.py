"""E-mails que saem com o passar do tempo: rascunho parado que será apagado.

O sistema não tem relógio próprio. O prazo é conferido quando alguém abre a tela de início, no máximo uma vez
por hora, e os e-mails saem em segundo plano.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone

from . import privacidade, segundo_plano
from .emails import avisar_rascunho_parado
from .enderecos import url_publica
from .models import SolicitacaoReembolso as S

logger = logging.getLogger(__name__)
POR_VEZ = 20


def conferir(request):
    if not settings.DEMO and cache.add("lembretes", True, 60 * 60):
        segundo_plano.depois(_enviar, request)


def _enviar(request):
    for pedidos, mandar in ((_parados(), _avisar_rascunho),):
        for pk in list(pedidos.values_list("pk", flat=True)[:POR_VEZ]):
            try:
                mandar(pk, request)
            except Exception:
                logger.exception("Erro no lembrete da solicitação #%s", pk)


def _parados():
    """A quem avisar. Sem conta ativa e e-mail, ninguém recebe o aviso, e o rascunho fica.

    O que falhou espera um dia e vai para o fim da fila: não tira a vez dos outros.
    """
    return privacidade.rascunhos_parados(privacidade.UM_ANO - privacidade.AVISO_ANTES).filter(
        Q(aviso_tentado_em=None) | Q(aviso_tentado_em__lt=timezone.now() - timedelta(days=1)),
        aviso_apagar_em=None, user__is_active=True,
    ).exclude(user__email="").order_by(F("aviso_tentado_em").asc(nulls_first=True), "parado_desde", "pk")


def _avisar_rascunho(pk, request):
    # Quem marca primeiro manda: dois servidores não enviam o mesmo aviso.
    if not _parados().filter(pk=pk).order_by().update(aviso_tentado_em=timezone.now()):
        return
    sol = S.objects.select_related("user").get(pk=pk)
    sol.aviso_apagar_em = timezone.now()
    link = url_publica(request, f"{reverse('intra:reembolso')}?editar={pk}")
    if avisar_rascunho_parado(sol, privacidade.apaga_em(sol), link):
        # O prazo de 30 dias só começa com o aviso enviado, e não vale para o que foi salvo enquanto ele saía.
        S.objects.filter(pk=pk, status=S.STATUS_RASCUNHO, rascunho_em=sol.rascunho_em).update(
            aviso_apagar_em=sol.aviso_apagar_em
        )
