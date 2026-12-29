"""Faz uma cópia de segurança cifrada do banco e dos arquivos em COPIA_DESTINO, confere e apaga as vencidas."""
from django.core.management.base import BaseCommand, CommandError

from intra import copia
from intra.registro import motivo


class VencidaFicou(CommandError):
    """A cópia nova está boa. O problema é outro."""

    def __init__(self):
        super().__init__(
            "A cópia nova está boa, mas não consegui apagar as vencidas. Elas guardam dados além do prazo do aviso de "
            "privacidade: confira a permissão de listar e apagar em COPIA_DESTINO."
        )


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--aceitar-faltando", type=int, default=0, metavar="QUANTOS",
            help="Quantos comprovantes ou documentos já se perderam de vez. Até esse número, o comando segue sem erro.",
        )

    def handle(self, *args, aceitar_faltando, **options):
        try:
            feita = copia.copiar(aceitar_faltando)
        except copia.NaoDeu as erro:
            raise CommandError(f"{erro}{copia.o_que_sobrou(erro)}") from erro
        except Exception as erro:  # sem isto, o log do servidor receberia dados de pessoas
            raise CommandError(
                f"A cópia não foi feita ({motivo(erro)}).{copia.o_que_sobrou(erro)} O erro inteiro sai com --traceback."
            ) from erro
        self.stdout.write(
            f"Cópia feita e conferida: {feita['nome']} ({feita['tamanho'] / 1024 / 1024:.1f} MB), com "
            f"{sum(feita['linhas'].values())} registro(s) e {feita['arquivos']} arquivo(s). "
            f"Cópias vencidas apagadas: {feita['apagadas']}."
        )
        if feita["nao_abrem"]:
            self.stderr.write(
                f"DADOS_CHAVE não abre {feita['nao_abrem']} dado(s) pessoais. A cópia os leva como estão: confira se a "
                "chave é a mesma do sistema."
            )
        if feita["faltam"]:
            self.stderr.write(
                f"{len(feita['faltam'])} arquivo(s) não foram achados ou não abriram e ficaram fora: {', '.join(feita['faltam'][:20])}"
                + (" e outros." if len(feita["faltam"]) > 20 else ".")
            )
        if feita["faltam_demais"]:
            raise CommandError(
                "Nenhuma cópia antiga foi apagada: os arquivos que faltam podem estar nela. Se eles se perderam mesmo, "
                f"rode com --aceitar-faltando {len(feita['faltam'])}."
            )
        if feita["vencida_ficou"]:
            raise VencidaFicou()
