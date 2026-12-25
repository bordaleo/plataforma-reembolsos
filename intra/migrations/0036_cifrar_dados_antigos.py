"""Cifra CPF, PIX, agência e conta que já estavam no banco. A volta decifra."""
import re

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


def _ja_cifrado(texto):
    """O prefixo sozinho não basta: alguém pode ter digitado uma chave PIX que começa com ele."""
    return re.fullmatch(r"c1:gAAAA[\w-]{93,}={0,2}", texto) is not None


def cifrar(apps, schema_editor):
    # O sistema novo pode gravar entre a 0035 e esta: o que já está cifrado fica como está.
    _regravar(apps, schema_editor, lambda t: t if _ja_cifrado(t) else protecao.cifrar(t))


def decifrar(apps, schema_editor):
    _regravar(apps, schema_editor, protecao.decifrar)


class Migration(migrations.Migration):

    dependencies = [
        ("intra", "0035_protecao_dados"),
    ]

    operations = [
        migrations.RunPython(cifrar, decifrar),
    ]
