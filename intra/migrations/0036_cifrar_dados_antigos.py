"""Cifra CPF, PIX, agência e conta que já estavam no banco. A volta decifra."""
from django.db import migrations

from intra import protecao

# Cópia da lista do dia desta migração: não acompanha mudanças futuras nos modelos.
CAMPOS = {
    "PerfilSolicitante": ("chave_pix", "cpf_pix", "agencia", "conta_numero", "cpf_transferencia"),
    "SolicitacaoReembolso": ("pix_chave", "pix_cpf", "transf_agencia", "transf_conta_numero", "transf_cpf"),
}


def _regravar(apps, schema_editor, mudar):
    for nome, campos in CAMPOS.items():
        protecao.regravar(apps.get_model("intra", nome), campos, mudar, schema_editor.connection.alias)


def cifrar(apps, schema_editor):
    _regravar(apps, schema_editor, lambda t: t if protecao.cifrado(t) else protecao.cifrar(t))


def decifrar(apps, schema_editor):
    _regravar(apps, schema_editor, protecao.decifrar)


class Migration(migrations.Migration):

    dependencies = [
        ("intra", "0035_protecao_dados"),
    ]

    operations = [
        migrations.RunPython(cifrar, decifrar),
    ]
