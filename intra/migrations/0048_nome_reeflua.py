from django.db import migrations, models

ANTES = "Plataforma de Reembolsos"


def trocar_o_padrao(apps, schema_editor):
    """Quem gravou a configuração sem escolher um nome ficou com o padrão antigo."""
    configuracoes = apps.get_model("intra", "Configuracao").objects.using(schema_editor.connection.alias)
    configuracoes.filter(nome=ANTES).update(nome="Reeflua")


class Migration(migrations.Migration):

    dependencies = [("intra", "0047_guarda_dos_antigos")]

    operations = [
        migrations.AlterField(
            model_name="configuracao",
            name="nome",
            field=models.CharField(default="Reeflua", max_length=60, verbose_name="Nome"),
        ),
        migrations.RunPython(trocar_o_padrao, migrations.RunPython.noop),
    ]
