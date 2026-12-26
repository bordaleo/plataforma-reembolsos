from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("intra", "0044_exclusao_pedido")]

    operations = [
        migrations.AddField(
            model_name="solicitacaoreembolso",
            name="aviso_apagar_em",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="Avisado de que será apagado em"),
        ),
        migrations.AddField(
            model_name="solicitacaoreembolso",
            name="aviso_tentado_em",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="Aviso tentado em"),
        ),
        migrations.AddField(
            model_name="solicitacaoreembolso",
            name="rascunho_em",
            field=models.DateTimeField(blank=True, editable=False, null=True, verbose_name="Rascunho salvo em"),
        ),
    ]
