"""Apaga pedidos e consultas depois do prazo de guarda, arquivos sem dono e nomes sem uso."""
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
            pedidos, arquivos, contas, consultas = privacidade.limpar_vencidos()
        else:
            pedidos = privacidade.pedidos_vencidos().count()
            arquivos = len(privacidade.arquivos_sem_dono())
            contas = len(privacidade.contas_sem_registro())
            consultas = privacidade.consultas_vencidas().count()
        self.stdout.write(
            f"{'Apagados' if confirmar else 'Seriam apagados'}: {pedidos} pedido(s) concluído(s) há "
            f"mais de {settings.PRAZO_GUARDA_ANOS} anos, {arquivos} arquivo(s) sem dono, "
            f"{contas} nome(s) sem uso, {consultas} registro(s) de consulta."
        )
        if not confirmar:
            self.stdout.write("Nada foi apagado. Para apagar, use --confirmar. Não dá para desfazer.")
