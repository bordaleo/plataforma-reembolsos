"""Quantas pessoas pediram reembolso em cada mês. É a medida da mensalidade.

Quem tem a conta excluída e abre outra no mesmo mês conta duas vezes: evitar isso exigiria guardar quem saiu.
"""
from django.db.models import Count
from django.utils import timezone

from .models import EnvioNoMes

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
