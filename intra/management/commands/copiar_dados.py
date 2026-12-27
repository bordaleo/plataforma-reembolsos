"""Faz uma cópia de segurança cifrada do banco e dos arquivos em COPIA_DESTINO, confere e apaga as vencidas."""
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from intra import copia


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        try:
            feita = copia.copiar()
        except copia.NaoDeu as erro:
            raise CommandError(str(erro)) from erro
        except (OSError, DatabaseError) as erro:
            raise CommandError(f"A cópia não foi feita ({copia.primeira_linha(erro)}).") from erro
        self.stdout.write(
            f"Cópia feita e conferida: {feita['nome']} ({feita['tamanho'] / 1024 / 1024:.1f} MB), com "
            f"{sum(feita['linhas'].values())} registro(s) e {feita['arquivos']} arquivo(s). "
            f"Cópias vencidas apagadas: {feita['apagadas']}."
        )
        if feita["faltam"]:
            self.stderr.write(
                f"{len(feita['faltam'])} arquivo(s) não foram achados e ficaram fora: {', '.join(feita['faltam'][:20])}"
                + (" e outros." if len(feita["faltam"]) > 20 else ".")
            )
