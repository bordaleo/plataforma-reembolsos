"""Cifra de novo CPF, PIX, agência e conta com a primeira chave de DADOS_CHAVE."""
from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from intra import protecao


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        if not settings.TEM_DADOS_CHAVE:
            raise CommandError(
                "DADOS_CHAVE não está definida: quem abre os dados é DJANGO_SECRET_KEY. "
                "Defina DADOS_CHAVE com a chave nova e, no fim, a atual. Nada foi mudado."
            )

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
        except DatabaseError as erro:
            raise CommandError(f"O banco recusou a troca ({erro}). Nada foi mudado. Tente de novo.") from erro
        for nome, total in totais:
            self.stdout.write(f"{nome}: {total}")
        self.stdout.write(
            "Pronto. Agora só a PRIMEIRA chave de DADOS_CHAVE abre estes dados: não tire nem perca essa. "
            "As outras da lista já podem sair, mas guarde-as enquanto houver cópia de segurança feita com elas."
        )
