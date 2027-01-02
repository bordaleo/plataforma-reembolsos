"""Ninguém aprova, como gestor, o próprio pedido."""
from django.urls import reverse

from intra import situacao
from .base import S, BaseReembolso


class ProprioPedidoTest(BaseReembolso):
    lista = "/aprovar-reembolsos/"

    def setUp(self):
        super().setUp()
        self.proprio = self.solicitacao(user=self.chefe)
        self.de_outro = self.solicitacao()
        self.entrar(self.chefe)

    def conferir(self):
        self.proprio.refresh_from_db()
        self.assertEqual(self.proprio.status_gestor, S.STATUS_PENDENTE)

    def test_nao_aprova_nem_rejeita(self):
        for acao in ("aprovar", "rejeitar"):
            self.client.post(
                f"/reembolso/{self.proprio.pk}/decidir/",
                {"acao": acao, "motivo_rejeicao": "x", "versoes": self.versoes(self.proprio)},
            )
            self.conferir()

    def test_nao_aprova_em_lote(self):
        url = "/reembolso/decidir-lote/"
        juntos = (self.proprio, self.de_outro)
        self.client.post(url, {"acao": "aprovar", "ids": [p.pk for p in juntos], "versoes": self.versoes(*juntos)})
        self.conferir()
        self.de_outro.refresh_from_db()
        self.assertEqual(self.de_outro.status_gestor, S.STATUS_APROVADO)

    def test_lista_mostra_so_o_que_pode_decidir(self):
        resposta = self.client.get(self.lista)
        self.assertEqual(
            [s.pk for s in resposta.context["solicitacoes"]], [self.de_outro.pk]
        )

    def test_gestor_continua_decidindo_o_dos_outros(self):
        self.client.post(f"/reembolso/{self.de_outro.pk}/decidir/", {"acao": "aprovar", "versoes": self.versoes(self.de_outro)})
        self.de_outro.refresh_from_db()
        self.assertEqual(self.de_outro.status_gestor, S.STATUS_APROVADO)
        self.assertEqual(self.de_outro.aprovado_por_gestor, self.chefe)

    def test_motivo_do_tamanho_que_a_tela_aceita_chega_inteiro(self):
        linhas = ["x" * 99] * 5  # 499 letras na tela, com as quebras; no envio cada quebra chega como duas
        self.client.post(f"/reembolso/{self.de_outro.pk}/decidir/", {
            "acao": "rejeitar", "motivo_rejeicao": "\r\n".join(linhas), "versoes": self.versoes(self.de_outro),
        })
        self.de_outro.refresh_from_db()
        self.assertEqual(self.de_outro.motivo_rejeicao_gestor.split(), linhas)
        self.assertLessEqual(len(self.de_outro.motivo_rejeicao_gestor), 500)

    def test_gestor_nao_indicado_nao_decide(self):
        self.entrar(self.outro_gestor)
        self.client.post(f"/reembolso/{self.de_outro.pk}/decidir/", {"acao": "aprovar", "versoes": self.versoes(self.de_outro)})
        self.de_outro.refresh_from_db()
        self.assertEqual(self.de_outro.status_gestor, S.STATUS_PENDENTE)


class IndicarASiMesmoTest(BaseReembolso):
    AVISO = "não pode ser quem fez o pedido"

    def avisos(self, resposta):
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_formulario_recusa(self):
        self.entrar(self.dono)
        dados = {
            "centro_custo": "Área",
            "tipo_despesa_0": "X",
            "cod_despesa_0": "1",
            "data_despesa_0": "2026-01-10",
            "descricao_0": "recibo",
            "valor_0": "10,00",
            "nome_gestor": self.dono.email.upper(),
            "forma_pagamento": "PIX",
        }
        resposta = self.client.post(reverse("intra:reembolso"), dados, follow=True)
        self.assertIn(self.AVISO, self.avisos(resposta))
        self.assertEqual(S.objects.count(), 0)

    def test_edicao_do_financeiro_recusa(self):
        sol = self.solicitacao()
        self.entrar(self.financeiro)
        url = reverse("intra:reembolso_admin_editar", args=[sol.pk])
        resposta = self.client.post(url, {"nome_gestor": self.dono.email, "versao": situacao.versao(sol.pk)}, follow=True)
        self.assertIn(self.AVISO, self.avisos(resposta))
        sol.refresh_from_db()
        self.assertEqual(sol.nome_gestor, self.chefe.email)
