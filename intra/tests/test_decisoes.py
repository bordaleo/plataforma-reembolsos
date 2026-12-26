"""Decisões travadas, registradas e feitas só por quem pode."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib import import_module
from unittest import mock, skipUnless

from django.apps import apps
from django.core import mail
from django.core.cache import cache
from django.db import close_old_connections, connection, connections
from django.test import RequestFactory, TransactionTestCase
from django.utils import timezone

from intra import decisoes, gestores
from intra.models import PerfilSolicitante

from .base import S, BaseReembolso

LOTE = "/reembolso/decidir-lote/"


class GestorLigadoAContaTest(BaseReembolso):
    def test_pedido_novo_aponta_para_a_conta(self):
        sol = self.solicitacao(nome_gestor=f"  {self.chefe.email.upper()} ")
        self.assertEqual(sol.gestor, self.chefe)

    def test_mesmo_nome_nao_da_acesso(self):
        self.outro_gestor.first_name = self.chefe.first_name = "Ana"
        self.outro_gestor.save()
        self.chefe.save()
        sol = self.solicitacao(nome_gestor="Ana")
        for pessoa in (self.chefe, self.outro_gestor):
            with self.assertRaises(decisoes.NaoPermitido):
                decisoes.decidir_como_gestor(sol.pk, pessoa, True, None)

    def test_trocar_de_email_nao_perde_o_pedido(self):
        sol = self.solicitacao()
        self.chefe.email = "chefe.novo@example.test"
        self.chefe.save()
        self.assertEqual(list(decisoes.fila_do_gestor(self.chefe)), [sol])

    def test_trocar_o_indicado_troca_a_conta(self):
        sol = self.solicitacao()
        sol.indicar_gestor(self.outro_gestor.email)
        sol.save()
        self.assertEqual(sol.gestor, self.outro_gestor)
        sol.indicar_gestor("sem.conta@example.test")
        sol.save()
        self.assertIsNone(sol.gestor)

    def test_conta_criada_depois_assume_o_pedido(self):
        sol = self.solicitacao(nome_gestor="depois@example.test")
        self.assertIsNone(sol.gestor)
        novo = self.pessoa("depois")
        gestores.autorizar(novo.email, self.financeiro)
        self.assertEqual(list(decisoes.fila_do_gestor(novo)), [sol])

    def test_pago_ou_concluido_nao_espera_decisao(self):
        pendente, aprovado = S.STATUS_PENDENTE, S.STATUS_APROVADO
        for campos in ({"pago": True}, {"concluido": True}, {"status": S.STATUS_CONCLUIDO}):
            for gestor, financeiro, fila, quem, decidir in (
                (pendente, pendente, decisoes.fila_do_gestor, self.chefe,
                 lambda pk: decisoes.decidir_como_gestor(pk, self.chefe, True, None)),
                (aprovado, pendente, decisoes.fila_do_financeiro, self.financeiro,
                 lambda pk: decisoes.aprovar_no_financeiro(pk, self.financeiro)),
                (aprovado, aprovado, decisoes.fila_de_pagamento, self.financeiro,
                 lambda pk: decisoes.pagar_ou_agendar(pk, self.financeiro, None)),
            ):
                with self.subTest(campos=campos, fila=fila.__name__):
                    sol = self.solicitacao(gestor=self.chefe, status_gestor=gestor, status_gestor_admin=financeiro)
                    self.assertIn(sol, fila(quem))
                    S.objects.filter(pk=sol.pk).update(**campos)  # como um registro antigo, sem passar pelo save
                    self.assertNotIn(sol, fila(quem))
                    with self.assertRaises(decisoes.NaoPermitido):
                        decidir(sol.pk)

    def test_migracao_liga_por_email_ou_nome_unico(self):
        self.chefe.first_name, self.chefe.last_name = "Ana", "Lima"
        self.chefe.save()
        for user in (self.outro_gestor, self.colega):
            user.first_name = "Bia"
            user.save()
        pedidos = [
            self.solicitacao(nome_gestor=n) for n in (self.chefe.email.upper(), "ana lima", "Bia", "ninguem", "")
        ]
        S.objects.update(gestor=None)
        import_module("intra.migrations.0032_gestor_ligado_a_conta").ligar_pedidos_antigos(apps, None)
        ligados = [S.objects.get(pk=p.pk).gestor for p in pedidos]
        self.assertEqual(ligados, [self.chefe, self.chefe, None, None, None])


class DecisoesTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.request = RequestFactory().get("/")
        self.request.user = self.financeiro

    def acoes(self, sol):
        return list(sol.historico.order_by("pk").values_list("acao", flat=True))

    def test_caminho_inteiro_fica_no_historico(self):
        sol = self.solicitacao()
        decisoes.decidir_como_gestor(sol.pk, self.chefe, True, self.request)
        decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.request)
        self.assertEqual(
            self.acoes(sol),
            ["Aprovada pelo gestor", "Aprovada pelo gestor administrativo", "PAGAMENTO_REALIZADO"],
        )
        self.assertEqual(sol.historico.get(acao="PAGAMENTO_REALIZADO").usuario, self.financeiro)

    def test_repetir_nao_decide_nem_paga_de_novo(self):
        sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.request)
        sol.refresh_from_db()
        quando, antes, avisos = sol.pago_em, self.acoes(sol), len(mail.outbox)
        for repetir in (
            lambda: decisoes.decidir_como_gestor(sol.pk, self.chefe, False, self.request, "x"),
            lambda: decisoes.aprovar_no_financeiro(sol.pk, self.financeiro),
            lambda: decisoes.rejeitar_no_financeiro(sol.pk, self.financeiro, "x"),
            lambda: decisoes.marcar_paga(sol.pk, self.financeiro, self.request),
            lambda: decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.request),
        ):
            with self.assertRaises(decisoes.NaoPermitido):
                repetir()
        sol.refresh_from_db()
        self.assertEqual((sol.pago_em, self.acoes(sol), len(mail.outbox)), (quando, antes, avisos))

    def test_financeiro_nao_paga_antes_do_gestor(self):
        sol = self.solicitacao()
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.request)
        sol.refresh_from_db()
        self.assertFalse(sol.pago)
        self.assertEqual(self.acoes(sol), [])

    def test_rejeitar_exige_motivo(self):
        sol = self.solicitacao()
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.decidir_como_gestor(sol.pk, self.chefe, False, self.request, "  ")

    def test_falha_ao_gravar_desfaz_tudo_e_nao_avisa(self):
        sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        with mock.patch("intra.decisoes._marcar_paga", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.request)
        sol.refresh_from_db()
        self.assertEqual(sol.status_gestor_admin, S.STATUS_PENDENTE)
        self.assertEqual((self.acoes(sol), mail.outbox), ([], []))

    def test_falha_no_pedido_de_assinatura_fica_no_historico(self):
        sol = self.aprovada()
        with mock.patch("intra.assinaturas.preparar", side_effect=RuntimeError):
            tag, _ = decisoes.marcar_paga(sol.pk, self.financeiro, self.request)
        sol.refresh_from_db()
        self.assertEqual(tag, "error")
        self.assertTrue(sol.pago)
        self.assertEqual(self.acoes(sol), ["PAGAMENTO_REALIZADO", "Pedido de assinatura falhou"])

    def test_pagamento_programado_paga_uma_vez(self):
        hoje = timezone.localdate()
        vencida = self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=hoje)
        futura = self.aprovada(
            status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=hoje + timedelta(days=1)
        )
        for _ in range(2):
            cache.clear()
            decisoes.processar_pagamentos_programados(self.request)
        vencida.refresh_from_db()
        futura.refresh_from_db()
        self.assertTrue(vencida.pago)
        self.assertFalse(futura.pago)
        self.assertEqual(self.acoes(vencida), ["PAGAMENTO_REALIZADO"])


class LoteTest(BaseReembolso):
    def lote(self, user, **dados):
        self.entrar(user)
        dados.setdefault("versoes", self.versoes(*S.objects.all()))
        resposta = self.client.post(LOTE, dados, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_financeiro_aprova_e_paga(self):
        pedidos = [self.solicitacao(status_gestor=S.STATUS_APROVADO) for _ in range(2)]
        aviso = self.lote(
            self.financeiro, acao="aprovar", ids=[p.pk for p in pedidos], marcar_como_pago="on"
        )
        self.assertIn("2 solicitações aprovadas e marcadas como pagas.", aviso)
        self.assertTrue(all(S.objects.get(pk=p.pk).pago for p in pedidos))

    def test_financeiro_agenda(self):
        sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        quando = timezone.localdate() + timedelta(days=3)
        aviso = self.lote(self.financeiro, acao="aprovar", ids=[sol.pk], data_pagamento=quando.isoformat())
        sol.refresh_from_db()
        self.assertEqual(sol.data_pagamento_programada, quando)
        self.assertIn(f"programado para {quando:%d/%m/%Y}", aviso)

    def test_rejeitar_exige_motivo_de_cada_um(self):
        a, b = self.solicitacao(), self.solicitacao()
        aviso = self.lote(self.chefe, acao="rejeitar", ids=[a.pk, b.pk], **{f"motivo_{a.pk}": "x"})
        self.assertIn(f"Faltando: #{b.pk}.", aviso)
        self.assertEqual(S.objects.filter(status_gestor=S.STATUS_PENDENTE).count(), 2)
        self.lote(self.chefe, acao="rejeitar", ids=[a.pk, b.pk], **{f"motivo_{a.pk}": "x", f"motivo[{b.pk}]": "y"})
        self.assertEqual(S.objects.filter(status_gestor=S.STATUS_REJEITADO).count(), 2)

    def test_nao_alcanca_pedido_de_outro_gestor(self):
        sol = self.solicitacao(nome_gestor=self.outro_gestor.email)
        self.assertIn(f"Nada foi aprovado. Não esperam mais a sua decisão: #{sol.pk}.", self.lote(self.chefe, acao="aprovar", ids=[sol.pk]))
        self.assertIn("Seleção inválida", self.lote(self.chefe, acao="aprovar", ids_csv="1,x"))

    def test_um_erro_nao_impede_os_outros(self):
        pedidos = [self.solicitacao() for _ in range(2)]
        original = decisoes.decidir_como_gestor

        def falha_no_primeiro(pk, *a, **k):
            if pk == pedidos[0].pk:
                raise RuntimeError
            return original(pk, *a, **k)

        with mock.patch("intra.decisoes.decidir_como_gestor", side_effect=falha_no_primeiro):
            aviso = self.lote(self.chefe, acao="aprovar", ids=[p.pk for p in pedidos])
        self.assertIn("1 solicitação aprovada", aviso)
        self.assertIn(f"Não foi possível aprovar: #{pedidos[0].pk}.", aviso)


@skipUnless(connection.features.has_select_for_update, "só o PostgreSQL trava linhas")
class AoMesmoTempoTest(TransactionTestCase):
    """Oito cliques juntos em "pagar" pagam uma vez."""

    pessoa = BaseReembolso.pessoa
    solicitacao = BaseReembolso.solicitacao

    def test_paga_uma_vez(self):
        self.dono, self.chefe = self.pessoa("dono"), self.pessoa("chefe", "gestor")
        financeiro = self.pessoa("financeiro", "gestor_administrativo")
        sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        self.assertEqual(PerfilSolicitante.objects.count(), 3)
        request = RequestFactory().get("/")
        request.user = financeiro

        def pagar(_):
            close_old_connections()
            try:
                decisoes.pagar_ou_agendar(sol.pk, financeiro, request)
                return True
            except decisoes.NaoPermitido:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(8) as executor:
            pagou = list(executor.map(pagar, range(8)))
        self.assertEqual(pagou.count(True), 1)
        self.assertEqual(sol.historico.filter(acao="PAGAMENTO_REALIZADO").count(), 1)
