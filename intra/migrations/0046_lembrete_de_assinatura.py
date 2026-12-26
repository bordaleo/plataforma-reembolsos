from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("intra", "0045_rascunho_parado")]

    operations = [
        migrations.AddField(
            model_name="solicitacaoreembolso",
            name="assinatura_pedida_em",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="Último e-mail de assinatura em"),
        ),
    ]
