"""Regras da empresa: valor do pedido, códigos de despesa, exclusão registrada, prazos de guarda e lembretes."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from intra import situacao

from .base import PDF, S
from .test_edicao_do_financeiro import ComFinanceiro

RASCUNHO, REJEITADO, PENDENTE = S.STATUS_RASCUNHO, S.STATUS_REJEITADO, S.STATUS_PENDENTE


class ValorTest(ComFinanceiro):
    def enviar(self, valor, acao="enviar", **campos):
        self.entrar(self.dono)
        resposta = self.client.post(reverse("intra:reembolso"), {**self.tela_nova(valor, acao), **campos}, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def tela_nova(self, valor, acao):
        return {
            "centro_custo": "Área", "nome_gestor": self.chefe.email, "tipo_despesa_0": "PASSAGENS",
            "cod_despesa_0": "1", "data_despesa_0": "2026-01-10", "descricao_0": "ida", "valor_0": valor,
            "anexo_0": SimpleUploadedFile("a.pdf", PDF, "application/pdf"),
            "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "Banco", "pix_cpf": "52998224725", "acao": acao,
        }

    def test_pedido_de_zero_nao_e_enviado(self):
        self.assertIn("não pode ser R$ 0,00", self.enviar("0,00"))
        self.assertFalse(S.objects.exists())
        self.assertIn("sucesso", self.enviar("0,01"))
        self.assertEqual(S.objects.get().valor_total.as_tuple().digits, (1,))

    def test_rascunho_ainda_pode_ficar_zerado(self):
        self.assertIn("salvo", self.enviar("0,00", acao="rascunho"))
        self.assertEqual(S.objects.get().status, RASCUNHO)

    def test_rascunho_e_rejeitado_nao_sao_enviados_com_zero(self):
        for status in (RASCUNHO, REJEITADO):
            with self.subTest(status):
                sol = self.solicitacao(status=status, status_gestor=status)
                editar = {"editar_id": sol.pk, "versao": situacao.versao(sol.pk)}
                self.assertIn("não pode ser R$ 0,00", self.enviar("0,00", **editar))
                sol.refresh_from_db()
                self.assertEqual((sol.status, sol.valor_total), (status, 10))

    def test_financeiro_nao_zera_mas_ainda_resolve_o_que_ja_era_zero(self):
        sol = self.aprovada()
        self.assertIn("não pode ser R$ 0,00", self.salvar(sol, valor_0="0,00"))
        self.assertEqual(sol.valor_total, 10)
        antigo = self.aprovada(valor_total=0)
        antigo.itens.update(valor=0)
        self.assertIn("modificada", self.salvar(
            antigo, valor_0="0,00", status_admin="rejeitado_gestor_admin", motivo_rejeicao="sem valor",
        ))
        self.assertEqual(antigo.status, REJEITADO)

    def test_pedido_antigo_de_zero_abre_e_o_gestor_pode_rejeitar(self):
        antigo = self.solicitacao(valor_total=0, gestor=self.chefe)
        antigo.itens.update(valor=0)
        self.assertEqual(self.client.get(self.url(antigo)).status_code, 200)
        self.entrar(self.chefe).post(reverse("intra:reembolso_decidir", args=[antigo.pk]), {
            "acao": "rejeitar", "motivo_rejeicao": "sem valor", "versoes": self.versoes(antigo)})
        antigo.refresh_from_db()
        self.assertEqual(antigo.status_gestor, REJEITADO)
