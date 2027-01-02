"""O que precisa acontecer todo dia sem ninguém abrir uma tela. Chame uma vez por dia no agendador do servidor.

Pagamentos programados, assinaturas, envelopes do DocuSign, lembretes e convites por e-mail, cópia de segurança e prazo de guarda, nesta ordem. Uma falha
não impede as outras tarefas, mas o comando termina com erro, para o agendador avisar.
"""
import traceback
from contextlib import contextmanager

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import Error, connection

from intra import convites, correio, decisoes, lembretes, pedido_assinatura, privacidade, saude
from intra.enderecos import SemTela
from intra.registro import motivo
from intra.management.commands.copiar_dados import VencidaFicou

LEMBRETES_POR_DIA = 300  # de cada tipo: os serviços de e-mail têm limite por dia
ENVELOPES_POR_DIA = 100
FALHAS_SEGUIDAS = 10
DOCUSIGN_FORA = 3  # falhas seguidas: cada uma pode gastar 25 segundos
PESSOAS_COM_FALHA = 3


class Falhou(Exception):
    """A tarefa não terminou como devia. O texto já serve para mostrar."""


class Pendente(Falhou):
    """O sistema está bem, e alguém precisa agir. O comando termina com erro, mas a página de saúde não acusa.

    Senão, um só endereço errado deixaria o vigia em alarme todos os dias, e ninguém notaria uma cópia que falhou.
    """


def _numeros(pks):
    return ", ".join(f"#{pk}" for pk in pks[:20]) + (f" e outros, {len(pks)} no total" if len(pks) > 20 else "")


def _sem_como_avisar(pks):
    if not pks:
        return ""
    return f" Falta assinar, mas alguém está sem conta ativa ou sem e-mail, avise por outro meio: {_numeros(pks)}."


def _recados(tela):
    resto = len(tela.recados) - 20
    return "".join(f" {texto}" for texto in tela.recados[:20]) + (f" Mais {resto} aviso(s) no histórico dos pedidos." if resto > 0 else "")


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

    def handle(self, *args, aceitar_faltando, traceback=False, **options):
        if settings.DEMO:
            raise CommandError("Na demonstração, este comando não roda.")
        self.aceitar_faltando, self.erro_inteiro, self.copia_boa = aceitar_faltando, traceback, False
        self.graves = []
        with _um_por_vez() as livre:
            if not livre:
                self.stdout.write("Outro tarefas_do_dia está rodando. Este não fez nada.")
                return
            saude.comecou()
            falharam = [
                nome for nome, tarefa in (
                    ("Pagamentos programados", self.pagamentos),
                    ("Assinaturas não pedidas", self.assinaturas),
                    ("DocuSign", self.docusign),
                    ("Lembretes", self.lembretes),
                    ("Convites", self.convites),
                    ("Cópia de segurança", self.copia),
                    ("Prazo de guarda", self.guarda),
                    ("Sessões vencidas", self.sessoes),
                ) if not self._rodar(nome, tarefa)
            ]
            resultado = f"Com problema: {', '.join(falharam)}." if falharam else "Todas rodaram."
            saude.anotar(saude.TODAS, not self.graves, resultado)
            self._testar_email()
        if falharam:
            raise CommandError(f"{resultado} As outras tarefas rodaram.")

    def _rodar(self, nome, tarefa):
        certo = bem = False
        try:
            _conexao_boa()
            with correio.uma_vez():
                texto = tarefa()
            self.stdout.write(f"{nome}: {texto}")
            certo = bem = True
        except Exception as erro:
            # O texto dos erros previstos já serve para mostrar. O dos outros pode ter dado de pessoa.
            previsto, bem = isinstance(erro, (Falhou, CommandError)), isinstance(erro, Pendente)
            texto = str(erro) if previsto else f"deu erro ({motivo(erro)}). O erro inteiro sai com --traceback."
            self.stderr.write(f"{nome}: {texto}")
            self._mostrar_inteiro()
        _conexao_boa()
        saude.anotar(nome, bem, texto)
        if not bem:
            self.graves.append(nome)
        if not certo:
            saude.registrar_erro("Tarefa pendente" if bem else "Tarefa com problema", f"tarefas_do_dia, em {nome}")
        return certo

    def _testar_email(self):
        aceitou = correio.testar()
        if aceitou is not None:
            self.stdout.write(f"Servidor de e-mail: {'aceita envios' if aceitou else 'NÃO respondeu ou recusou o remetente'}.")

    def _mostrar_inteiro(self):
        if self.erro_inteiro:
            self.stderr.write(traceback.format_exc())

    def _sem_tela(self):
        try:
            return SemTela()
        except ValueError as erro:
            raise Falhou(f"{erro} Nada foi feito.") from erro

    def pagamentos(self):
        tela = self._sem_tela()
        pagos, parados, falharam, sem_email, sem_aviso = decisoes.pagar_programados(tela, desiste=FALHAS_SEGUIDAS)
        texto = f"{len(pagos)} marcado(s) como pago(s)."
        if parados:
            texto += f" Quem aprovou saiu, e não podem ser pagos: {_numeros(parados)}."
        if falharam:
            texto += f" Falhou o pagamento ou o pedido de assinatura de {_numeros(falharam)}."
        if sem_email:
            texto += f" Algum e-mail não saiu em {_numeros(sem_email)}."
        texto += _sem_como_avisar(sem_aviso) + _recados(tela)
        if parados or falharam or sem_email:
            raise (Falhou if falharam else Pendente)(texto)
        return texto

    def assinaturas(self):
        pedidos, sem_email, faltam, sem_aviso = decisoes.pedir_assinaturas_que_faltam(tela := self._sem_tela())
        texto = f"{pedidos} pedida(s) agora."
        if sem_email:
            texto += f" Algum e-mail não saiu em {_numeros(sem_email)}."
        if faltam:
            texto += f" Continuam sem, peça na tela: {_numeros(faltam)}."
        texto += _sem_como_avisar(sem_aviso) + _recados(tela)
        if sem_email or faltam:
            # No DocuSign, só dá para apontar: conferir lá depende de alguém.
            raise (Falhou if faltam and settings.ASSINATURA_PROVEDOR != "docusign" else Pendente)(texto)
        return texto

    def docusign(self):
        """Conclui o que todos assinaram e avisa do que foi recusado, mesmo que ninguém abra uma lista."""
        consultados, falharam, fora, sumidos = 0, [], False, []
        if settings.DOCUSIGN_INTEGRATION_KEY:
            consultados, falharam, fora, sumidos = pedido_assinatura.consultar_envelopes(ENVELOPES_POR_DIA, DOCUSIGN_FORA)
        avisados, sem_email = [], []
        if pedido_assinatura._sem_avisar(sumidos).exists():
            avisados, sem_email = pedido_assinatura.avisar_interrompidos(
                self._sem_tela(), LEMBRETES_POR_DIA, FALHAS_SEGUIDAS, sumidos
            )
        if not (consultados or falharam or avisados or sem_email):
            return "nenhum envelope para consultar."
        texto = f"{consultados} envelope(s) consultado(s)."
        if avisados:
            texto += f" Recusado, cancelado ou não encontrado, peça a assinatura de novo na tela: {_numeros(avisados)}."
        if falharam:
            texto += f" Não consegui consultar {_numeros(falharam)}."
        if fora:
            texto += " O DocuSign não estava respondendo, e os outros ficaram para a próxima vez."
        if sem_email:
            texto += f" Recusado, cancelado ou não encontrado, e o aviso ao financeiro não saiu: {_numeros(sem_email)}."
        if falharam or sem_email:
            raise (Falhou if fora else Pendente)(texto)
        return texto

    def lembretes(self):
        sairam, falharam, quebraram = lembretes._enviar(self._sem_tela(), LEMBRETES_POR_DIA, FALHAS_SEGUIDAS)
        texto = f"{sairam} pedido(s) com e-mail enviado."
        if falharam:
            texto += f" Algum e-mail não saiu em {_numeros(list(falharam))}."
        if quebraram:
            texto += f" Deu erro em {_numeros(quebraram)}."
        if falharam or quebraram:
            # Um endereço errado depende de alguém, mesmo com muitos pedidos esperando a mesma pessoa. Muitas falhas, para
            # pessoas diferentes, e nenhum e-mail que saia é o serviço que não envia.
            pessoas = set().union(*falharam.values())
            muitas = len(pessoas) >= FALHAS_SEGUIDAS or (
                len(falharam) >= FALHAS_SEGUIDAS and len(pessoas) >= PESSOAS_COM_FALHA
            )
            ninguem = muitas and not sairam
            raise (Falhou if quebraram or ninguem else Pendente)(texto)
        return texto

    def convites(self):
        if not convites.na_fila().exists():
            return "nenhum na fila."
        sairam, recusados, ficaram = convites.enviar(self._sem_tela())
        texto = f"{sairam} enviado(s)."
        if recusados:
            texto += f" O endereço de {recusados} pessoa(s) recusou: corrija em Gestão de cadastros."
        if ficaram:
            texto += f" {ficaram} {'ficou' if ficaram == 1 else 'ficaram'} para a próxima vez."
        # Com o limite do dia gasto, esperar é o normal.
        limite = ficaram and not convites.cabem_hoje()
        if limite:
            texto += f" Já saíram os {convites.POR_DIA} de hoje."
        if recusados or (ficaram and not limite):
            # Uma recusa sozinha depende de alguém. Muitas, e nenhum que saia, é o serviço que não envia.
            parou = ficaram >= convites.FALHAS_SEGUIDAS and not sairam and not limite
            raise (Falhou if parou else Pendente)(texto)
        return texto

    def copia(self):
        if not settings.COPIA_CHAVES_SECRETAS and not settings.COPIA_DESTINO:
            return "não está configurada (COPIA_CHAVE e COPIA_DESTINO). Nada foi copiado."
        try:
            call_command("copiar_dados", aceitar_faltando=self.aceitar_faltando, stdout=self.stdout, stderr=self.stderr)
        except VencidaFicou:
            self.copia_boa = True
            raise
        self.copia_boa = True
        return "feita."

    def guarda(self):
        vencidos = privacidade.pedidos_vencidos().count()
        if not settings.LIMPEZA_AUTOMATICA:
            texto = "nenhum pedido passou do prazo."
            if vencidos:
                texto = f"{vencidos} pedido(s) passaram do prazo. Veja quais com limpar_dados; nada foi apagado."
            if soltos := len(privacidade.arquivos_sem_dono()):
                texto += f" {soltos} arquivo(s) que nenhum pedido usa: confira com limpar_dados."
            return texto
        # Só vale a cópia feita agora, por este comando: outra do mesmo destino pode ser de outro banco.
        if not self.copia_boa:
            raise Falhou("nada foi apagado, porque esta execução não fez uma cópia de segurança completa.")
        call_command("limpar_dados", confirmar=True, deixar_sem_dono=True, stdout=self.stdout, stderr=self.stderr)
        return "limpeza feita."

    def sessoes(self):
        call_command("clearsessions")
        return "apagadas."
