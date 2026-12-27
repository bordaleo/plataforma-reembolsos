"""O que precisa acontecer todo dia sem ninguém abrir uma tela. Chame uma vez por dia no agendador do servidor.

Pagamentos programados, assinaturas, lembretes por e-mail, cópia de segurança e prazo de guarda, nesta ordem. Uma falha não impede
as outras tarefas, mas o comando termina com erro, para o agendador avisar.
"""
from contextlib import contextmanager

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import Error, connection

from intra import copia, correio, decisoes, lembretes, privacidade
from intra.enderecos import SemTela
from intra.management.commands.copiar_dados import VencidaFicou

LEMBRETES_POR_DIA = 300  # de cada tipo: os serviços de e-mail têm limite por dia
FALHAS_SEGUIDAS = 10


class Falhou(Exception):
    """A tarefa não terminou como devia. O texto já serve para mostrar."""


def _numeros(pks):
    return ", ".join(f"#{pk}" for pk in pks[:20]) + (" e outros" if len(pks) > 20 else "")


@contextmanager
def _um_por_vez():
    """No PostgreSQL, diz se este é o único comando rodando. O SQLite não tem essa trava."""
    if connection.vendor != "postgresql":
        yield True
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(hashtext('intra.tarefas_do_dia'))")
        livre = cursor.fetchone()[0]
    try:
        yield livre
    finally:
        if livre:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(hashtext('intra.tarefas_do_dia'))")
            except Error:
                connection.close()  # a trava é da conexão: sai junto com ela


def _conexao_boa():
    """Entre uma tarefa e outra, troca a conexão que o banco derrubou. O Django só faz isso entre requisições.

    A trava se perde junto, mas cada pedido é conferido de novo na sua vez, como quando as telas trabalham ao mesmo tempo.
    """
    if connection.connection and not connection.in_atomic_block and not connection.is_usable():
        connection.close()


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--aceitar-faltando", type=int, default=0, metavar="QUANTOS", help="O mesmo de copiar_dados."
        )

    def handle(self, *args, aceitar_faltando, **options):
        if settings.DEMO:
            raise CommandError("Na demonstração, este comando não roda.")
        self.aceitar_faltando, self.copia_de_hoje = aceitar_faltando, False
        with _um_por_vez() as livre:
            if not livre:
                self.stdout.write("Outro tarefas_do_dia está rodando. Este não fez nada.")
                return
            falharam = [
                nome for nome, tarefa in (
                    ("Pagamentos programados", self.pagamentos),
                    ("Assinaturas não pedidas", self.assinaturas),
                    ("Lembretes", self.lembretes),
                    ("Cópia de segurança", self.copia),
                    ("Prazo de guarda", self.guarda),
                    ("Sessões vencidas", self.sessoes),
                ) if not self._rodar(nome, tarefa)
            ]
        if falharam:
            raise CommandError(f"Com problema: {', '.join(falharam)}. As outras tarefas rodaram.")

    def _rodar(self, nome, tarefa):
        try:
            _conexao_boa()
            with correio.uma_vez():
                self.stdout.write(f"{nome}: {tarefa()}")
            return True
        except (Falhou, CommandError) as erro:
            self.stderr.write(f"{nome}: {erro}")
        except Exception as erro:  # o texto do erro pode ter dado de pessoa
            self.stderr.write(f"{nome}: deu erro ({copia.motivo(erro)}).")
        return False

    def _sem_tela(self):
        try:
            return SemTela()
        except ValueError as erro:
            raise Falhou(f"{erro} Nada foi feito.") from erro

    def pagamentos(self):
        pagos, parados, falharam = decisoes.pagar_programados(self._sem_tela(), desiste=FALHAS_SEGUIDAS)
        texto = f"{len(pagos)} marcado(s) como pago(s)."
        if parados:
            texto += f" Quem aprovou saiu, e não podem ser pagos: {_numeros(parados)}."
        if falharam:
            texto += f" Falhou o pagamento ou o pedido de assinatura de {_numeros(falharam)}."
        if parados or falharam:
            raise Falhou(texto)
        return texto

    def assinaturas(self):
        pedidos, sem_aviso, faltam = decisoes.pedir_assinaturas_que_faltam(self._sem_tela())
        texto = f"{pedidos} pedida(s) agora."
        if sem_aviso:
            texto += f" Alguém ficou sem o e-mail, veja no histórico: {_numeros(sem_aviso)}."
        if faltam:
            raise Falhou(f"{texto} Continuam sem, peça na tela: {_numeros(faltam)}.")
        return texto

    def lembretes(self):
        sairam, falharam = lembretes._enviar(self._sem_tela(), LEMBRETES_POR_DIA, FALHAS_SEGUIDAS)
        if falharam:
            raise Falhou(f"{sairam} pedido(s) com e-mail enviado. Algum e-mail não saiu em {_numeros(falharam)}.")
        return f"{sairam} pedido(s) com e-mail enviado."

    def copia(self):
        if not settings.COPIA_CHAVES_SECRETAS and not settings.COPIA_DESTINO:
            return "não está configurada (COPIA_CHAVE e COPIA_DESTINO). Nada foi copiado."
        try:
            vencida_ficou = copia.aproveitar_a_de_hoje()
        except copia.NaoDeu as erro:
            raise Falhou(str(erro)) from erro
        try:
            if vencida_ficou:
                raise VencidaFicou()
            if vencida_ficou is None:
                call_command(
                    "copiar_dados", aceitar_faltando=self.aceitar_faltando, stdout=self.stdout, stderr=self.stderr
                )
        except VencidaFicou:
            self.copia_de_hoje = True
            raise
        self.copia_de_hoje = True
        return "feita." if vencida_ficou is None else "a de hoje já está feita e foi conferida de novo."

    def guarda(self):
        vencidos = privacidade.pedidos_vencidos().count()
        if not settings.LIMPEZA_AUTOMATICA:
            if not vencidos:
                return "nenhum pedido passou do prazo."
            return f"{vencidos} pedido(s) passaram do prazo. Veja quais com limpar_dados; nada foi apagado."
        if not self.copia_de_hoje:
            raise Falhou("nada foi apagado, porque não há cópia de segurança boa de hoje.")
        call_command("limpar_dados", confirmar=True, stdout=self.stdout, stderr=self.stderr)
        return "limpeza feita."

    def sessoes(self):
        call_command("clearsessions")
        return "apagadas."
