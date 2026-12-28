"""Quantas pessoas pediram reembolso em cada mês. É a medida da mensalidade.

Quem tem a conta excluída e abre outra no mesmo mês conta duas vezes: evitar isso exigiria guardar quem saiu.
"""
from collections import Counter

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, F
from django.utils import timezone

from .models import EnvioNoMes, HistoricoReembolso, SolicitacaoReembolso
from .pessoas import contas_excluidas

MESES_ANTERIORES = 12


def contar_envio(pessoa):
    """Chame na mesma transação que envia o pedido: se o envio falhar, a pessoa não conta."""
    EnvioNoMes.objects.get_or_create(pessoa=pessoa, mes=timezone.localdate().replace(day=1))


def por_mes():
    """O mês de hoje e os 12 anteriores, do mais novo ao mais antigo, com zero onde ninguém pediu."""
    mes, meses = timezone.localdate().replace(day=1), []
    for _ in range(MESES_ANTERIORES + 1):
        meses.append(mes)
        mes = mes.replace(year=mes.year - 1, month=12) if mes.month == 1 else mes.replace(month=mes.month - 1)
    contados = dict(
        EnvioNoMes.objects.filter(mes__gte=meses[-1]).order_by().values_list("mes").annotate(Count("pk"))
    )
    return [{"mes": mes, "pessoas": contados.get(mes, 0)} for mes in meses]


def _envios_registrados():
    """Pessoa e mês do último envio de cada pedido e de cada reenvio: o que ainda dá para saber sem a contagem."""
    enviados = SolicitacaoReembolso.objects.exclude(
        status=SolicitacaoReembolso.STATUS_RASCUNHO, aprovado_em_gestor=None
    ).values_list("user_id", "criado_em")
    reenviados = HistoricoReembolso.objects.filter(
        acao="Solicitação editada", usuario_id=F("solicitacao__user_id")
    ).values_list("usuario_id", "criado_em")
    return {
        (pessoa, timezone.localtime(quando).date().replace(day=1))
        for lista in (enviados, reenviados) for pessoa, quando in lista.iterator()
    }


def completar(gravar=False):
    """Acha quem enviou pedido e não foi contado, como durante a troca de versão. Não apaga nada.

    Devolve quantas pessoas faltavam em cada mês. Da conta excluída a contagem só guarda o número: aí falta quando há
    menos números do que pessoas excluídas com pedido naquele mês. A linha que ainda tem o nome de uma conta excluída, de
    quando a versão antiga excluiu, já conta a pessoa: ao gravar, só perde o nome.
    """
    with transaction.atomic():
        envios = _envios_registrados()
        faltam = envios - set(EnvioNoMes.objects.exclude(pessoa=None).values_list("pessoa_id", "mes"))
        # A conta que está sendo excluída agora espera, ou já aparece como excluída na linha de baixo.
        list(get_user_model().objects.select_for_update().filter(pk__in={p for p, _ in faltam}).order_by("pk"))
        excluidas = set(contas_excluidas().values_list("pk", flat=True))
        novos = [(pessoa, mes) for pessoa, mes in sorted(faltam) if pessoa not in excluidas]
        sem_nome = Counter(mes for pessoa, mes in faltam if pessoa in excluidas)
        sem_nome.subtract(EnvioNoMes.objects.filter(pessoa=None).values_list("mes", flat=True))
        novos += [(None, mes) for mes, quantas in sorted(sem_nome.items()) for _ in range(quantas)]
        if gravar:
            EnvioNoMes.objects.filter(pessoa__in=excluidas).update(pessoa=None)
            # Quem enviar neste instante já conta sozinho: o conflito é ignorado.
            EnvioNoMes.objects.bulk_create(
                [EnvioNoMes(pessoa_id=pessoa, mes=mes) for pessoa, mes in novos], ignore_conflicts=True, batch_size=500
            )
    return dict(sorted(Counter(mes for _, mes in novos).items()))
