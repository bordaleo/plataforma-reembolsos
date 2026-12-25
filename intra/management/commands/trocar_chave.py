"""Cifra de novo CPF, PIX, agência e conta com a primeira chave de DADOS_CHAVE."""
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from intra import protecao


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        def trocar(texto):
            return protecao.cifrar(protecao.decifrar(texto))

        try:
            with transaction.atomic():
                totais = [
                    (modelo._meta.verbose_name_plural, protecao.regravar(modelo, campos, trocar))
                    for modelo, campos in (
                        (apps.get_model("intra", nome), campos) for nome, campos in protecao.CAMPOS.items()
                    )
                ]
        except protecao.ChaveErrada as erro:
            raise CommandError(f"{erro} Nada foi mudado.") from erro
        for nome, total in totais:
            self.stdout.write(f"{nome}: {total}")
        self.stdout.write("Pronto. A chave antiga já pode sair de DADOS_CHAVE.")
