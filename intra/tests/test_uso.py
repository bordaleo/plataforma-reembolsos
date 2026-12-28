"""Contador de pessoas que pedem reembolso por mês."""
import zipfile
from datetime import date, datetime
from importlib import import_module
from io import BytesIO, StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from intra import decisoes, privacidade, situacao, uso
from intra.models import EnvioNoMes, HistoricoReembolso

from .base import BaseReembolso, S


def dia(ano, mes, dia, hora=12):
    return timezone.make_aware(datetime(ano, mes, dia, hora))


class ContadorTest(BaseReembolso):
    def enviar(self, quem=None, quando=None, acao="enviar", **campos):
        dados = {
            "acao": acao, "valor_km": "1.10", "centro_custo": "Area", "nome_gestor": self.chefe.email,
            "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "Banco", "pix_cpf": "11144477735",
            "data_despesa_0": "2026-01-10", "tipo_despesa_0": "PASSAGENS", "cod_despesa_0": "1",
            "descricao_0": "recibo", "valor_0": "10,00", **campos,
        }
        if "editar_id" in campos:
            dados["versao"] = situacao.versao(campos["editar_id"])
        self.entrar(quem or self.dono)
        with patch("django.utils.timezone.now", return_value=quando or dia(2026, 12, 10)):
            return self.client.post(reverse("intra:reembolso"), dados)

    def contagem(self, hoje=date(2026, 12, 31)):
        with patch("django.utils.timezone.localdate", return_value=hoje):
            return {linha["mes"]: linha["pessoas"] for linha in uso.por_mes() if linha["pessoas"]}

    def test_cada_pessoa_conta_uma_vez_por_mes(self):
        self.enviar()
        self.enviar()
        self.enviar(self.chefe, nome_gestor="outro@example.test")
        self.enviar(quando=dia(2026, 11, 30, 23))
        self.assertEqual(self.contagem(), {date(2026, 12, 1): 2, date(2026, 11, 1): 1})

    def test_so_o_envio_que_deu_certo_conta(self):
        self.enviar(acao="rascunho")
        self.enviar(valor_0="0")
        self.assertEqual(self.contagem(), {})
        self.enviar(editar_id=S.objects.get().pk)
        self.assertEqual(self.contagem(), {date(2026, 12, 1): 1})

    def test_reenvio_conta_uma_vez_no_mes_em_que_aconteceu(self):
        self.enviar(quando=dia(2026, 11, 5))
        sol = S.objects.get()
        decisoes.decidir_como_gestor(sol.pk, self.chefe, False, None, "corrigir")
        self.enviar(quando=dia(2026, 11, 6), editar_id=sol.pk, descricao_0="b")
        self.assertEqual(self.contagem(), {date(2026, 11, 1): 1})
        decisoes.decidir_como_gestor(sol.pk, self.chefe, False, None, "corrigir")
        self.enviar(quando=dia(2026, 12, 6), editar_id=sol.pk, descricao_0="c")
        self.assertEqual(self.contagem(), {date(2026, 11, 1): 1, date(2026, 12, 1): 1})

    def test_excluir_o_pedido_ou_a_conta_nao_muda_o_mes(self):
        self.enviar()
        privacidade.apagar_pedido(S.objects.get(), por=self.financeiro)
        self.dono.delete()
        self.assertEqual(self.contagem(), {date(2026, 12, 1): 1})
        self.assertIsNone(EnvioNoMes.objects.get().pessoa)

    def test_conta_excluida_que_guarda_pedido_pago_deixa_so_o_numero(self):
        self.enviar()
        S.objects.update(pago=True, status=S.STATUS_CONCLUIDO, concluido=True, concluido_em=timezone.now())
        privacidade.excluir(self.dono, self.financeiro)
        self.dono.refresh_from_db()
        self.assertIsNone(EnvioNoMes.objects.get().pessoa)
        self.assertEqual(self.contagem(), {date(2026, 12, 1): 1})

    def test_aviso_e_copia_dos_dados_falam_dos_meses(self):
        self.enviar()
        EnvioNoMes.objects.create(pessoa=self.chefe, mes=date(2026, 3, 1))
        with zipfile.ZipFile(privacidade.copia(self.dono)) as pacote:
            livro = load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))
        self.assertEqual([c.value for (c,) in livro["Meses com pedido"]], ["Mês", "12/2026"])
        self.assertContains(self.client.get("/privacidade/"), "Meses em que você enviou pedido")
        # A tela com o total só existe com a personalização ligada.
        self.assertNotContains(self.client.get("/privacidade/"), "mostra só o total")
        with override_settings(PERSONALIZACAO_ATIVA=True):
            self.assertContains(self.client.get("/privacidade/"), "mostra só o total")

    def test_demonstracao_ja_vem_contada(self):
        get_user_model().objects.all().delete()
        with patch.dict("os.environ", {"DEMO_SENHA": "senha-de-teste-9"}), override_settings(DEMO=True):
            call_command("semear_demo", stdout=StringIO())
        esperado = {
            (dono, timezone.localtime(quando).date().replace(day=1))
            for dono, quando in S.objects.values_list("user_id", "criado_em")
        }
        self.assertTrue(esperado)
        self.assertEqual(set(EnvioNoMes.objects.values_list("pessoa", "mes")), esperado)

    def test_mostra_o_mes_e_os_doze_anteriores_com_zeros(self):
        for mes in (date(2025, 12, 1), date(2026, 1, 1), date(2027, 1, 1)):
            EnvioNoMes.objects.create(pessoa=self.dono, mes=mes)
        with patch("django.utils.timezone.localdate", return_value=date(2027, 1, 31)):
            linhas = uso.por_mes()
        self.assertEqual(len(linhas), 13)
        self.assertEqual(linhas[0], {"mes": date(2027, 1, 1), "pessoas": 1})
        self.assertEqual(linhas[1], {"mes": date(2026, 12, 1), "pessoas": 0})
        self.assertEqual(linhas[-1], {"mes": date(2026, 1, 1), "pessoas": 1})

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_so_o_financeiro_ve(self):
        self.enviar(quando=timezone.now())
        url = reverse("intra:configuracao")
        resposta = self.entrar(self.financeiro).get(url)
        self.assertContains(resposta, "Pessoas que pediram reembolso")
        self.assertEqual(resposta.context["uso"][0]["pessoas"], 1)
        for pessoa in (self.dono, self.chefe):
            self.assertEqual(self.entrar(pessoa).get(url).status_code, 403)

    def test_migracao_conta_os_pedidos_que_ja_existiam(self):
        def pedido(quando, user=self.dono, **campos):
            sol = self.solicitacao(user=user, **campos)
            S.objects.filter(pk=sol.pk).update(criado_em=quando)
            return sol

        pedido(dia(2026, 10, 31, 23))  # no horário de Londres já é novembro
        pedido(dia(2026, 10, 2))
        pedido(dia(2026, 9, 2), status=S.STATUS_RASCUNHO)  # nunca enviado
        pedido(dia(2026, 8, 2), status=S.STATUS_RASCUNHO, aprovado_em_gestor=dia(2026, 8, 3))  # já decidido
        reenviado = pedido(dia(2026, 12, 2), user=self.chefe)
        for quem, acao in ((self.chefe, "Solicitação editada"), (self.financeiro, "Solicitação editada"),
                           (self.chefe, "Rascunho salvo")):
            linha = HistoricoReembolso.objects.create(solicitacao=reenviado, usuario=quem, acao=acao)
            mes = 7 if acao == "Solicitação editada" else 6
            HistoricoReembolso.objects.filter(pk=linha.pk).update(criado_em=dia(2026, mes, 2))
        excluida = get_user_model().objects.create(username="x", is_active=False)
        get_user_model().objects.filter(pk=excluida.pk).update(username=f"excluido-{excluida.pk}")
        pedido(dia(2026, 5, 2), user=excluida)
        parecida = get_user_model().objects.create(username="excluido-outra", is_active=False)
        pedido(dia(2026, 4, 2), user=parecida)
        editor = SimpleNamespace(connection=connection)
        import_module("intra.migrations.0050_pessoas_que_pedem").contar_os_antigos(apps, editor)
        self.assertEqual(set(EnvioNoMes.objects.values_list("pessoa", "mes")), {
            (self.dono.pk, date(2026, 10, 1)), (self.dono.pk, date(2026, 8, 1)),
            (self.chefe.pk, date(2026, 12, 1)), (self.chefe.pk, date(2026, 7, 1)), (None, date(2026, 5, 1)),
            (parecida.pk, date(2026, 4, 1)),
        })

    def test_completar_acrescenta_so_quem_faltava(self):
        def pedido(quando, user, **campos):
            sol = self.solicitacao(user=user, **campos)
            S.objects.filter(pk=sol.pk).update(criado_em=quando)
            return sol

        def excluida(nome):
            conta = get_user_model().objects.create(username=nome, is_active=False)
            get_user_model().objects.filter(pk=conta.pk).update(username=f"excluido-{conta.pk}")
            return conta

        outubro, novembro = date(2026, 10, 1), date(2026, 11, 1)
        pedido(dia(2026, 10, 31, 23), self.dono)
        reenviado = pedido(dia(2026, 11, 2), self.dono)
        pedido(dia(2026, 10, 31, 23), self.chefe)  # no horário de Londres já é novembro
        pedido(dia(2026, 9, 2), self.chefe, status=S.STATUS_RASCUNHO)
        for quem, mes in ((self.dono, 8), (self.financeiro, 7)):
            linha = HistoricoReembolso.objects.create(solicitacao=reenviado, usuario=quem, acao="Solicitação editada")
            HistoricoReembolso.objects.filter(pk=linha.pk).update(criado_em=dia(2026, mes, 2))
        for nome in ("x", "y"):
            pedido(dia(2026, 11, 3), excluida(nome))
        # Já contados: um com pedido, um cujo pedido saiu, e uma das duas contas excluídas.
        for pessoa, mes in ((self.dono, outubro), (self.dono, date(2026, 5, 1)), (None, novembro), (None, outubro)):
            EnvioNoMes.objects.create(pessoa=pessoa, mes=mes)
        antes = set(EnvioNoMes.objects.values_list("pk", "pessoa", "mes"))

        def comando(**opcoes):
            saida = StringIO()
            call_command("completar_contagem", stdout=saida, **opcoes)
            return saida.getvalue()

        self.assertIn("11/2026: 2 pessoa(s) fora da contagem.", comando())
        self.assertEqual(set(EnvioNoMes.objects.values_list("pk", "pessoa", "mes")), antes)
        saida = comando(confirmar=True)
        self.assertIn("08/2026: 1 pessoa(s) acrescentada(s).\n10/2026: 1 pessoa(s) acrescentada(s).\n11/2026: 2", saida)
        depois = set(EnvioNoMes.objects.values_list("pk", "pessoa", "mes"))
        self.assertTrue(antes <= depois)
        self.assertCountEqual([linha[1:] for linha in depois - antes], [
            (self.dono.pk, date(2026, 8, 1)), (self.chefe.pk, outubro), (self.dono.pk, novembro), (None, novembro),
        ])
        self.assertEqual(comando(confirmar=True), "Não achei ninguém fora da contagem.\n")
        self.assertEqual(set(EnvioNoMes.objects.values_list("pk", "pessoa", "mes")), depois)

    def test_completar_nao_conta_de_novo_quem_a_versao_antiga_excluiu(self):
        """A versão antiga exclui a conta sem tirar o nome da linha já contada."""
        contas = [get_user_model().objects.create(username=nome, is_active=False) for nome in "abc"]
        for conta in contas:
            get_user_model().objects.filter(pk=conta.pk).update(username=f"excluido-{conta.pk}")
            S.objects.filter(pk=self.solicitacao(user=conta).pk).update(criado_em=dia(2026, 12, 2))
        dezembro = date(2026, 12, 1)
        EnvioNoMes.objects.bulk_create(EnvioNoMes(pessoa=p, mes=dezembro) for p in (contas[0], None))
        EnvioNoMes.objects.create(pessoa=self.dono, mes=dezembro)
        self.assertEqual(uso.completar(), {dezembro: 1})  # a terceira
        self.assertTrue(EnvioNoMes.objects.filter(pessoa=contas[0]).exists())
        self.assertEqual(uso.completar(gravar=True), {dezembro: 1})
        for _ in range(2):
            self.assertCountEqual(EnvioNoMes.objects.values_list("pessoa", flat=True), [None, None, None, self.dono.pk])
            self.assertEqual(uso.completar(gravar=True), {})
