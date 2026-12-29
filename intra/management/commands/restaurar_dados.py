"""Confere uma cópia de segurança e, com --confirmar, põe os dados num banco vazio. Sem o nome, lista as cópias."""
import os
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from intra import copia as modulo
from intra.registro import motivo

NAO_ACHEI = "Não achei essa cópia. Sem o nome, o comando lista as que existem."


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("copia", nargs="?", help="Nome da cópia em COPIA_DESTINO, ou o caminho de um arquivo.")
        parser.add_argument("--confirmar", action="store_true", help="Restaura de verdade. Sem isto, só confere.")
        parser.add_argument(
            "--aceitar-ilegiveis", action="store_true", help="Restaura mesmo que DADOS_CHAVE não abra algum CPF, PIX, conta ou arquivo."
        )

        parser.add_argument(
            "--usar-arquivos-que-ja-estao", action="store_true",
            help="Aceita que comprovantes da cópia já estejam no lugar dos arquivos. Nunca use num teste.",
        )

    def handle(self, *args, confirmar, **options):
        self.gravou = False
        try:
            self._rodar(options["copia"], confirmar, options["aceitar_ilegiveis"], options["usar_arquivos_que_ja_estao"])
        except modulo.NaoDeu as erro:
            raise CommandError(f"{erro} {self._resultado(erro)}") from erro
        except modulo.Incerto as erro:
            raise CommandError(str(erro)) from erro
        except Exception as erro:  # sem isto, o log do servidor receberia dados de pessoas
            raise CommandError(f"Deu erro ({motivo(erro)}). {self._resultado(erro)} O erro inteiro sai com --traceback.") from erro

    def _resultado(self, erro):
        if self.gravou:
            return "Mas a cópia FOI restaurada."
        if sobrou := modulo.o_que_sobrou(erro):
            return f"O banco ficou como estava.{sobrou}"
        return "Nada foi gravado."

    def _rodar(self, nome, confirmar, aceitar_ilegiveis, usar_os_que_ja_estao):
        if not nome and confirmar:
            raise modulo.NaoDeu("Diga qual cópia. Sem o nome e sem --confirmar, o comando lista as que existem.")
        if not nome:
            nomes = modulo.listar(modulo.destino())
            self.stdout.write("\n".join(nomes) or "Nenhuma cópia em COPIA_DESTINO.")
            return

        if not os.path.isfile(nome) and not modulo.NOME.fullmatch(nome):
            raise modulo.NaoDeu(NAO_ACHEI)

        def abrir():
            try:
                return open(nome, "rb") if os.path.isfile(nome) else modulo.destino().open(nome, "rb")
            except FileNotFoundError as erro:
                raise modulo.NaoDeu(NAO_ACHEI) from erro

        if confirmar:
            lida = modulo.restaurar(abrir, aceitar_ilegiveis, usar_os_que_ja_estao)
            self.gravou = True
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
            self.stdout.write(f"DADOS_CHAVE não abre {lida['nao_abrem']} dado(s) ou arquivo(s) desta cópia.")
        if not confirmar:
            self.stdout.write("Nada foi gravado. Para restaurar num banco vazio, use --confirmar.")
            return
        self.stdout.write(
            "".join(
                f"Pedido #{pk}: tirei o agendamento{f' de {data:%d/%m/%Y}' if data else ''}. Confira no banco se já foi pago.\n"
                for pk, data in lida["agendados"]
            )
            + "O que aconteceu depois da cópia não está nela. Siga o fim do roteiro do README antes de abrir o sistema."
        )
