"""Apaga pedidos e registros depois do prazo de guarda, arquivos sem dono e nomes sem uso."""
from django.conf import settings
from django.core.management.base import BaseCommand

from intra import privacidade


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirmar", action="store_true", help="Apaga de verdade. Sem isto, só mostra."
        )

    def handle(self, *args, confirmar, **options):
        if confirmar:
            pedidos, arquivos, contas, registros = privacidade.limpar_vencidos()
        else:
            pedidos, arquivos, contas, registros = privacidade.contar_vencidos()
        self.stdout.write(
            f"{'Apagados' if confirmar else 'Seriam apagados'}: {pedidos} pedido(s) encerrado(s) há "
            f"mais de {settings.PRAZO_GUARDA_ANOS} anos, {arquivos} arquivo(s) sem dono, "
            f"{contas} nome(s) sem uso, {registros} registro(s) de consulta, de troca de acesso ou de pedido excluído."
        )
        if not confirmar:
            self.stdout.write("Nada foi apagado. Para apagar, use --confirmar. Não dá para desfazer.")
