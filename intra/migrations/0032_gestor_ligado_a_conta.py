import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def ligar_pedidos_antigos(apps, schema_editor):
    """Liga cada pedido à conta indicada, pelo e-mail ou por um nome que só uma pessoa tem."""
    Solicitacao = apps.get_model("intra", "SolicitacaoReembolso")
    User = apps.get_model(*settings.AUTH_USER_MODEL.split("."))
    por_email, por_nome = {}, {}
    for user in User.objects.filter(is_active=True).order_by("pk"):
        email = (user.email or "").strip().lower()
        nome = " ".join(p.strip() for p in (user.first_name, user.last_name) if p.strip()).lower()
        if email:
            por_email.setdefault(email, user.pk)
        if nome:
            por_nome.setdefault(nome, []).append(user.pk)
    pedidos = Solicitacao.objects.filter(gestor=None).exclude(nome_gestor=None).exclude(nome_gestor="")
    for texto in set(pedidos.values_list("nome_gestor", flat=True)):
        indicado = texto.strip().lower()
        com_o_nome = por_nome.get(indicado, [])
        conta = por_email.get(indicado) or (com_o_nome[0] if len(com_o_nome) == 1 else None)
        if conta:
            Solicitacao.objects.filter(gestor=None, nome_gestor=texto).update(gestor_id=conta)


class Migration(migrations.Migration):
    # A coluna e os dados vão em passos separados no PostgreSQL.
    atomic = False

    dependencies = [
        ("intra", "0031_tentativa_acesso"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="solicitacaoreembolso",
            name="gestor",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="pedidos_indicados",
                to=settings.AUTH_USER_MODEL,
                verbose_name="Conta do gestor",
            ),
        ),
        migrations.RunPython(ligar_pedidos_antigos, migrations.RunPython.noop),
    ]
