from django.db import migrations

PIX = ("pix_chave", "pix_banco", "pix_cpf")
TRANSFERENCIA = ("transf_banco", "transf_agencia", "transf_conta_tipo", "transf_conta_numero", "transf_cpf")
SO_NO_BANCO = ("transf_agencia", "transf_conta_tipo")  # a carteira digital não os usa


def limpar(apps, schema_editor):
    """Pedidos antigos guardavam também a conta que estava no campo escondido. Nenhuma tela nem documento a mostra."""
    pedidos = apps.get_model("intra", "SolicitacaoReembolso").objects.using(schema_editor.connection.alias)
    pedidos.filter(forma_pagamento="PIX").update(**dict.fromkeys(TRANSFERENCIA))
    pedidos.filter(forma_pagamento="TRANSFERENCIA").update(**dict.fromkeys(PIX))
    pedidos.filter(forma_pagamento="TRANSFERENCIA", transf_banco="Carteira Digital").update(**dict.fromkeys(SO_NO_BANCO))


class Migration(migrations.Migration):

    dependencies = [("intra", "0042_aviso_do_novo_gestor")]

    # A volta não traz de volta a conta que ninguém via, e o sistema anterior não precisa dela.
    operations = [migrations.RunPython(limpar, migrations.RunPython.noop)]
