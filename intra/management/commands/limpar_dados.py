"""Apaga pedidos e registros depois do prazo de guarda, arquivos sem dono e nomes sem uso."""
from django.core.management.base import BaseCommand, CommandError

from intra import privacidade


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--confirmar", action="store_true", help="Apaga de verdade. Sem isto, só mostra."
        )

    def handle(self, *args, confirmar, **options):
        for regra, numeros in privacidade.vencidos_por_regra():
            if numeros:
                self.stdout.write(f"{regra}: {', '.join(f'#{pk}' for pk in numeros)}")
        if numeros := privacidade.sem_data():
            self.stdout.write(
                "Não serão apagados, porque não têm a data do pagamento ou da conclusão: "
                + ", ".join(f"#{pk}" for pk in numeros)
            )
        abertos = []
        if confirmar:
            try:
                pedidos, arquivos, contas, registros = privacidade.limpar_vencidos(abertos)
            finally:  # mesmo se a limpeza parar no meio: os pedidos já saíram, e não há outro lugar que diga isto
                for pk, envelope in abertos:
                    self.stderr.write(
                        f"O envelope {envelope} do pedido #{pk}, já apagado, não foi cancelado no DocuSign. "
                        "Cancele por lá."
                    )
        else:
            pedidos, arquivos, contas, registros = privacidade.contar_vencidos()
        self.stdout.write(
            f"{'Apagados' if confirmar else 'Seriam apagados'}: {pedidos} pedido(s) fora do prazo, "
            f"{arquivos} arquivo(s) sem dono, "
            f"{contas} nome(s) sem uso, {registros} registro(s) de consulta, de troca de acesso ou de regra, ou de pedido excluído."
        )
        if abertos:
            raise CommandError(f"A limpeza terminou, mas {len(abertos)} envelope(s) não foram cancelados no DocuSign.")
        if not confirmar:
            self.stdout.write("Nada foi apagado. Para apagar, use --confirmar. Não dá para desfazer.")
