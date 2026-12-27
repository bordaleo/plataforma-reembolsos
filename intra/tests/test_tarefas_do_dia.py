"""O comando que o servidor chama uma vez por dia."""
import os
import shutil
import tempfile
import threading
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from intra import copia, decisoes, lembretes, privacidade
from intra.enderecos import SemTela
from intra.management.commands import tarefas_do_dia
from intra.models import HistoricoReembolso, RegraUsuario

from .base import BaseReembolso, S

CHAVE = "chave de copia usada so nos testes, sem valor"
SEM_COPIA = {"COPIA_CHAVES_SECRETAS": [], "COPIA_DESTINO": ""}


def ha(dias):
    return timezone.now() - timedelta(days=dias)


@override_settings(CSRF_TRUSTED_ORIGINS=["https://*.exemplo.test", "https://reembolsos.example.test/"])
class ComTarefas(TransactionTestCase):
    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, True)
        ajustes = override_settings(COPIA_CHAVES_SECRETAS=[CHAVE], COPIA_DESTINO=self.pasta)
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", RegraUsuario.ROLE_GESTOR)

    def rodar(self, erro=None, **opcoes):
        self.saida = StringIO()
        if erro is None:
            call_command("tarefas_do_dia", stdout=self.saida, stderr=self.saida, **opcoes)
        else:
            with self.assertRaisesMessage(CommandError, erro):
                call_command("tarefas_do_dia", stdout=self.saida, stderr=self.saida, **opcoes)
        return self.saida.getvalue()

    def agendada(self, **campos):
        return self.aprovada(
            aprovado_por_gestor=self.chefe, status=S.STATUS_PAGAMENTO_AGENDADO,
            data_pagamento_programada=timezone.localdate(), **campos,
        )

    def sem_assinar(self, **campos):
        return self.aprovada(
            aprovado_por_gestor=self.chefe, pago=True, pago_em=ha(8), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, **campos,
        )

    def vencida(self):
        return self.sem_assinar_ha_muito()

    def sem_assinar_ha_muito(self):
        sol = self.sem_assinar()
        S.objects.filter(pk=sol.pk).update(pago_em=ha(365 * 6))
        HistoricoReembolso.objects.filter(solicitacao=sol).delete()
        return sol


class TarefasTest(ComTarefas):
    def test_faz_tudo_e_a_segunda_vez_nao_repete_nada(self):
        agendadas = [self.agendada() for _ in range(12)]  # mais do que cabe numa abertura de tela
        amanha = self.agendada()
        S.objects.filter(pk=amanha.pk).update(data_pagamento_programada=timezone.localdate() + timedelta(days=1))
        self.sem_assinar()
        self.solicitacao(status=S.STATUS_RASCUNHO, rascunho_em=ha(400))
        Session.objects.create(session_key="velha", expire_date=ha(1))
        Session.objects.create(session_key="nova", expire_date=ha(-1))
        saida = self.rodar()
        self.assertIn("Pagamentos programados: 12 marcado(s)", saida)
        self.assertIn("Lembretes: 2 enviado(s)", saida)
        self.assertEqual(S.objects.filter(pk__in=[s.pk for s in agendadas], pago=True).count(), 12)
        self.assertFalse(S.objects.get(pk=amanha.pk).pago)
        self.assertEqual(len(mail.outbox), 12 * 2 + 2 + 1)
        for carta in mail.outbox:
            self.assertIn("https://reembolsos.example.test/reembolso/", carta.body)
        self.assertEqual(len(copia.listar(copia.destino())), 1)
        self.assertEqual(list(Session.objects.values_list("session_key", flat=True)), ["nova"])

        registros = HistoricoReembolso.objects.count()
        saida = self.rodar()
        self.assertIn("a de hoje já está feita", saida)
        self.assertEqual(len(mail.outbox), 27)
        self.assertEqual(HistoricoReembolso.objects.count(), registros)
        self.assertEqual(len(copia.listar(copia.destino())), 1)

    def test_a_tela_continua_fazendo_poucos_por_vez(self):
        for _ in range(12):
            self.agendada()
        cache.clear()
        for _ in range(2):
            decisoes.processar_pagamentos_programados(SemTela())
        self.assertEqual(S.objects.filter(pago=True).count(), 10)

    def test_a_falha_de_uma_nao_impede_as_outras(self):
        alvos = {
            "Pagamentos programados": (decisoes, "pagar_programados"),
            "Lembretes": (lembretes, "_enviar"),
            "Cópia de segurança": (copia, "copiar"),
            "Prazo de guarda": (privacidade, "pedidos_vencidos"),
            "Sessões vencidas": (tarefas_do_dia.Command, "sessoes"),
        }
        for nome, (onde, funcao) in alvos.items():
            with self.subTest(nome):
                for antiga in os.listdir(self.pasta):
                    os.remove(os.path.join(self.pasta, antiga))
                with patch.object(onde, funcao, side_effect=RuntimeError("dono@example.test")):
                    saida = self.rodar(f"Com problema: {nome}. As outras")
                self.assertNotIn("dono@", saida)
                for outra in alvos:
                    self.assertIn(f"{outra}: ", saida)
                self.assertEqual(saida.count("deu erro") + saida.count("A cópia não foi feita"), 1)

    def test_um_pagamento_que_falha_nao_segura_os_outros(self):
        ruim, bom = self.agendada(), self.agendada()
        marcar = decisoes._marcar_paga

        def as_vezes(sol, *args):
            if sol.pk == ruim.pk:
                raise RuntimeError("x")
            marcar(sol, *args)

        with patch.object(decisoes, "_marcar_paga", as_vezes), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Pagamentos programados.")
        self.assertIn(f"1 marcado(s) como pago(s). Falhou o pagamento ou o pedido de assinatura de #{ruim.pk}.", saida)
        self.assertTrue(S.objects.get(pk=bom.pk).pago)

    def test_pago_sem_o_pedido_de_assinatura_aparece(self):
        sol = self.agendada()
        with patch("intra.assinaturas.preparar", side_effect=RuntimeError("x")), self.assertLogs("intra", "ERROR"):
            self.assertIn(f"de #{sol.pk}.", self.rodar("Pagamentos programados"))
        self.assertTrue(S.objects.get(pk=sol.pk).pago)
        self.assertTrue(HistoricoReembolso.objects.filter(acao="Pedido de assinatura falhou", usuario=None).exists())

    def test_quem_nao_pode_ser_pago_aparece_sem_ser_erro(self):
        sol = self.agendada()
        with patch.object(decisoes, "_conferir_pagamento", side_effect=decisoes.NaoPermitido("x")):
            self.assertIn(f"Não podem ser pagos, veja na tela do pedido: #{sol.pk}.", self.rodar())

    def test_email_fora_do_ar(self):
        for _ in range(tarefas_do_dia.FALHAS_SEGUIDAS + 2):
            self.sem_assinar()
        with patch("intra.assinaturas.send_mail", side_effect=OSError("fora")) as enviar, self.assertLogs("intra", "ERROR"):
            self.assertIn("0 enviado(s). O e-mail não saiu para", self.rodar("Com problema: Lembretes."))
        self.assertEqual(enviar.call_count, tarefas_do_dia.FALHAS_SEGUIDAS * 2)

    def test_quem_nao_tem_como_receber_nao_e_erro(self):
        self.sem_assinar()
        type(self.dono).objects.update(email="")
        self.assertIn("Lembretes: 0 enviado(s).", self.rodar())

    def test_sem_endereco_nao_manda_link_errado_nem_paga(self):
        sol = self.agendada()
        self.sem_assinar()
        for enderecos in ([], ["https://*.exemplo.test"], ["http://localhost:8000"]):
            with override_settings(CSRF_TRUSTED_ORIGINS=enderecos):
                self.assertIn("DJANGO_CSRF_TRUSTED_ORIGINS", self.rodar("Pagamentos programados, Lembretes."))
        self.assertFalse(S.objects.get(pk=sol.pk).pago)
        self.assertEqual(mail.outbox, [])
        with self.assertRaises(ValueError), override_settings(CSRF_TRUSTED_ORIGINS=[]):
            SemTela()

    def test_na_demonstracao_nao_roda(self):
        sol = self.agendada()
        with override_settings(DEMO=True):
            self.rodar("Na demonstração")
        self.assertFalse(S.objects.get(pk=sol.pk).pago)

    def test_copia_sem_configurar_ou_pela_metade(self):
        with override_settings(**SEM_COPIA):
            self.assertIn("não está configurada", self.rodar())
        for falta in SEM_COPIA:
            with override_settings(**{falta: SEM_COPIA[falta]}):
                self.assertIn("Defina COPIA_", self.rodar("Com problema: Cópia de segurança."))

    def test_copia_incompleta_nao_conta_como_a_de_hoje(self):
        sol = self.sem_assinar()
        item = sol.itens.get()
        type(item).objects.filter(pk=item.pk).update(anexo="reembolsos/anexos/perdido.pdf")
        for _ in range(2):
            self.rodar("Com problema: Cópia de segurança.")
        self.assertTrue(all("-incompleta" in nome for nome in copia.listar(copia.destino())))
        self.rodar(aceitar_faltando=1)
        self.assertIn("a de hoje já está feita", self.rodar())

    def test_copia_de_ontem_nao_conta(self):
        ontem = timezone.localtime(ha(1)).strftime(copia.DATA_NO_NOME)
        open(os.path.join(self.pasta, f"copia-{ontem}-abc123.reeflua"), "wb").close()
        self.assertIn("Cópia feita e conferida", self.rodar())

    def test_prazo_de_guarda_so_avisa(self):
        sol = self.vencida()
        self.assertIn("1 pedido(s) passaram do prazo", self.rodar())
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())

    def test_limpeza_ligada_so_apaga_com_copia_de_hoje(self):
        sol = self.vencida()
        with override_settings(LIMPEZA_AUTOMATICA=True):
            with override_settings(**SEM_COPIA):
                self.assertIn("não há cópia de segurança boa de hoje", self.rodar("Com problema: Prazo de guarda."))
            with patch.object(copia, "copiar", side_effect=OSError(28, "cheio")):
                self.rodar("Com problema: Cópia de segurança, Prazo de guarda.")
            self.assertTrue(S.objects.filter(pk=sol.pk).exists())
            self.rodar()
        self.assertFalse(S.objects.filter(pk=sol.pk).exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_dois_ao_mesmo_tempo_so_um_trabalha(self):
        self.agendada()
        saidas, pagar = [], decisoes.pagar_programados

        def outro():
            try:
                saida = StringIO()
                call_command("tarefas_do_dia", stdout=saida, stderr=saida)
                saidas.append(saida.getvalue())
            finally:
                connection.close()

        def no_meio(*args):
            if not saidas:
                linha = threading.Thread(target=outro)
                linha.start()
                linha.join(30)
            return pagar(*args)

        with patch.object(decisoes, "pagar_programados", no_meio):
            self.rodar()
        self.assertEqual(saidas, ["Outro tarefas_do_dia está rodando. Este não fez nada.\n"])
        self.assertEqual(len(mail.outbox), 2)
        linha = threading.Thread(target=outro)  # em outra conexão, para ver que a trava foi solta
        linha.start()
        linha.join(30)
        self.assertIn("nenhum pedido", saidas[1])
