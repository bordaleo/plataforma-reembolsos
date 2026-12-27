"""Faz uma cópia de segurança cifrada do banco e dos arquivos em COPIA_DESTINO, confere e apaga as vencidas."""
from django.core.management.base import BaseCommand, CommandError

from intra import copia


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--aceitar-faltando", action="store_true",
            help="Apaga as cópias vencidas mesmo com comprovante ou documento faltando, e não termina com erro.",
        )

    def handle(self, *args, aceitar_faltando, **options):
        try:
            feita = copia.copiar(aceitar_faltando)
        except copia.NaoDeu as erro:
            raise CommandError(str(erro)) from erro
        except Exception as erro:  # sem isto, o log do servidor receberia dados de pessoas
            raise CommandError(f"A cópia não foi feita ({copia.motivo(erro)}). O erro inteiro sai com --traceback.") from erro
        self.stdout.write(
            f"Cópia feita e conferida: {feita['nome']} ({feita['tamanho'] / 1024 / 1024:.1f} MB), com "
            f"{sum(feita['linhas'].values())} registro(s) e {feita['arquivos']} arquivo(s). "
            f"Cópias vencidas apagadas: {feita['apagadas']}."
        )
        if feita["faltam"]:
            aviso = (
                f"{len(feita['faltam'])} arquivo(s) não foram achados e ficaram fora: {', '.join(feita['faltam'][:20])}"
                + (" e outros." if len(feita["faltam"]) > 20 else ".")
            )
            if not aceitar_faltando:
                raise CommandError(
                    f"{aviso} Nenhuma cópia antiga foi apagada: eles podem estar nela. Se eles se perderam mesmo, "
                    "rode com --aceitar-faltando."
                )
            self.stderr.write(aviso)
