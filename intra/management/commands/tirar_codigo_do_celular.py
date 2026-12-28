"""Desliga o código do celular de uma conta. Para o administrador que perdeu o celular e os códigos de reserva."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from intra import segundo_fator
from intra.pessoas import travar_contas


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("conta", help="E-mail ou nome de usuário")

    def handle(self, *args, conta, **options):
        contas = list(get_user_model().objects.filter(Q(email__iexact=conta) | Q(username=conta)))
        if len(contas) != 1:
            raise CommandError(f"{len(contas)} contas com este e-mail ou nome de usuário. Nada foi mudado.")
        with transaction.atomic():
            travar_contas(contas[0].pk)
            tirou = segundo_fator.tirar(contas[0], None)
        if not tirou:
            raise CommandError("Esta conta não tem código do celular ligado.")
        self.stdout.write("Pronto: a conta entra só com a senha. Se o código for obrigatório, ela cadastra outro ao entrar.")
