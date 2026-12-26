import re

from django.db import migrations
from django.db.models import Q
from django.utils import timezone

PAGAMENTO = ("PAGAMENTO_REALIZADO", "PAGAMENTO_DESFEITO", "CONCLUSAO_DESFEITA")
MODIFICADA = "Modificada pelo gestor administrativo"
# Os nomes que a situação de pago e a de concluído já tiveram no texto do histórico.
PAGOS = "Pago - Aguardando assinaturas|Aguarda assinatura|Concluído"
FOI_PAGO = re.compile(rf"Status: '(?:(?:{PAGOS})' → '|[^']*' → '(?:{PAGOS})')")


def registrar_pagamentos(apps, schema_editor):
    """O pagamento de quem hoje não consta como pago passa a ter registro no histórico, com a data dele.

    A data no pedido também sai: ela é de um pagamento que não vale mais.
    """
    banco = schema_editor.connection.alias
    pedidos = apps.get_model("intra", "SolicitacaoReembolso").objects.using(banco)
    historico = apps.get_model("intra", "HistoricoReembolso").objects.using(banco)

    datas = {}
    for registro in historico.filter(Q(acao="Concluída") | Q(acao=MODIFICADA, descricao__contains="Status: '")).order_by(
        "criado_em", "pk"
    ).iterator():
        if registro.acao == "Concluída" or FOI_PAGO.search(registro.descricao):
            datas.setdefault(registro.solicitacao_id, registro.criado_em)
    sem_marca = pedidos.filter(pago=False, concluido=False)
    com_data = Q(pago_em__isnull=False) | Q(concluido_em__isnull=False)
    for pk, pago_em, concluido_em in sem_marca.filter(com_data).values_list("pk", "pago_em", "concluido_em"):
        datas[pk] = pago_em or concluido_em

    ja_tem = set(historico.filter(acao__in=PAGAMENTO).values_list("solicitacao_id", flat=True))
    existem = set(sem_marca.values_list("pk", flat=True))
    for pk in sorted((datas.keys() & existem) - ja_tem):
        novo = historico.create(
            solicitacao_id=pk, acao="PAGAMENTO_REALIZADO",
            descricao="O pedido já constou como pago. Registro feito na atualização do sistema.",
        )
        historico.filter(pk=novo.pk).update(criado_em=datas[pk])  # a data de criação é sempre a de agora
    sem_marca.filter(com_data).update(pago_em=None, concluido_em=None)


def datar_rascunhos(apps, schema_editor):
    """Não se sabe quando o rascunho antigo foi salvo: o prazo dele conta de hoje."""
    pedidos = apps.get_model("intra", "SolicitacaoReembolso").objects.using(schema_editor.connection.alias)
    pedidos.filter(status="RASCUNHO", rascunho_em=None).update(rascunho_em=timezone.now())


class Migration(migrations.Migration):

    dependencies = [("intra", "0046_lembrete_de_assinatura")]

    # A volta deixa o registro no histórico, e a ida seguinte não o repete.
    operations = [
        migrations.RunPython(registrar_pagamentos, migrations.RunPython.noop),
        migrations.RunPython(datar_rascunhos, migrations.RunPython.noop),
    ]
