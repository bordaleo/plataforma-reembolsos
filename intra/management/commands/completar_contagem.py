"""Acrescenta à contagem de pessoas por mês quem enviou pedido e ficou de fora. Não apaga nada."""
from django.core.management.base import BaseCommand

from intra import uso


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--confirmar", action="store_true", help="Acrescenta de verdade. Sem isto, só mostra.")

    def handle(self, *args, confirmar, **options):
        faltavam = uso.completar(gravar=confirmar)
        for mes, quantas in faltavam.items():
            self.stdout.write(f"{mes:%m/%Y}: {quantas} pessoa(s) {'acrescentada(s)' if confirmar else 'fora da contagem'}.")
        if not faltavam:
            self.stdout.write("Não achei ninguém fora da contagem.")
        elif not confirmar:
            self.stdout.write("Nada foi gravado. Para acrescentar, use --confirmar.")
