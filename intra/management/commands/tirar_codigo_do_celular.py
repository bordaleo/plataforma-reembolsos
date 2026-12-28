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
        parser.add_argument("conta", nargs="?", default="", help="E-mail ou nome de usuário")
        parser.add_argument("--numero", type=int, help="Número da conta, quando o e-mail ou o nome serve para mais de uma")

    def handle(self, *args, conta, numero, **options):
        if bool(conta) == (numero is not None):
            raise CommandError("Diga o e-mail ou nome de usuário da conta, ou só --numero.")
        qual = Q(pk=numero) if numero is not None else Q(email__iexact=conta) | Q(username=conta)
        contas = list(get_user_model().objects.filter(qual).order_by("pk"))
        if not contas:
            raise CommandError("Nenhuma conta encontrada. Nada foi mudado.")
        if len(contas) > 1:
            lista = "".join(f"\n  --numero {c.pk}: usuário {c.username}, e-mail {c.email or 'nenhum'}" for c in contas)
            raise CommandError(f"Mais de uma conta. Nada foi mudado. Rode de novo com o número da certa:{lista}")
        with transaction.atomic():
            travar_contas(contas[0].pk)
            tirou = segundo_fator.tirar(contas[0], None)
        if not tirou:
            raise CommandError("Esta conta não tem código do celular ligado.")
        self.stdout.write("Pronto: a conta entra só com a senha. Se o código for obrigatório, ela cadastra outro ao entrar.")
