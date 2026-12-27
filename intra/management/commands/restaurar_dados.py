"""Confere uma cópia de segurança e, com --confirmar, põe os dados num banco vazio. Sem o nome, lista as cópias."""
import os
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils import timezone

from intra import copia as modulo


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("copia", nargs="?", help="Nome da cópia em COPIA_DESTINO, ou o caminho de um arquivo.")
        parser.add_argument("--confirmar", action="store_true", help="Restaura de verdade. Sem isto, só confere.")
        parser.add_argument(
            "--aceitar-ilegiveis", action="store_true", help="Restaura mesmo que DADOS_CHAVE não abra algum CPF, PIX ou conta."
        )

    def handle(self, *args, confirmar, aceitar_ilegiveis, **options):
        try:
            self._rodar(options["copia"], confirmar, aceitar_ilegiveis)
        except modulo.NaoDeu as erro:
            raise CommandError(f"{erro} Nada foi gravado.") from erro
        except (OSError, DatabaseError) as erro:
            raise CommandError(f"Não consegui ler ou gravar ({modulo.primeira_linha(erro)}). Nada foi gravado.") from erro

    def _rodar(self, nome, confirmar, aceitar_ilegiveis):
        if not nome:
            nomes = modulo.listar(modulo.destino())
            self.stdout.write("\n".join(nomes) or "Nenhuma cópia em COPIA_DESTINO.")
            return

        def abrir():
            return open(nome, "rb") if os.path.isfile(nome) else modulo.destino().open(nome, "rb")

        if confirmar:
            lida = modulo.restaurar(abrir, aceitar_ilegiveis)
        else:
            modulo._exigir_chave()
            with abrir() as entrada:
                lida = modulo.conferir(entrada)
        fim, quando = lida["fim"], timezone.localtime(datetime.fromisoformat(lida["criada_em"]))
        self.stdout.write(
            f"{'Restaurada' if confirmar else 'A cópia abre e está inteira'}: {quando:%d/%m/%Y %H:%M}, com "
            f"{sum(fim['linhas'].values())} registro(s) e {fim['arquivos']} arquivo(s)."
        )
        if fim["faltam"]:
            self.stdout.write(f"{len(fim['faltam'])} arquivo(s) já faltavam no dia da cópia.")
        if lida["nao_abrem"]:
            self.stdout.write(f"DADOS_CHAVE não abre {lida['nao_abrem']} dado(s) pessoais desta cópia.")
        if not confirmar:
            self.stdout.write("Nada foi gravado. Para restaurar num banco vazio, use --confirmar.")
            return
        self.stdout.write(
            "O que aconteceu depois da cópia não está nela. Antes de abrir o sistema às pessoas:\n"
            "- confira no banco os pagamentos feitos depois dessa data: aqui eles aparecem como não pagos;\n"
            "- exclua de novo as contas e os pedidos excluídos depois dessa data;\n"
            "- reinicie o sistema. Todos precisam entrar de novo."
        )
