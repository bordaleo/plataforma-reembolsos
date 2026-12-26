from decimal import Decimal

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile

from intra import situacao
from intra.models import HistoricoReembolso, TipoDespesa

from .base import BaseReembolso, PDF, S

URL = "/reembolso/"


class FormularioTest(BaseReembolso):
    def dados(self, **campos):
        dados = {
            "centro_custo": "Comercial",
            "nome_gestor": self.chefe.email,
            "tipo_despesa_0": "REFEICAO",
            "cod_despesa_0": "1",
            "data_despesa_0": "2026-12-01",
            "descricao_0": "almoço",
            "valor_0": "1.234,56",
            "anexo_0": SimpleUploadedFile("nota.pdf", PDF),
        }
        dados.update(campos)
        if "editar_id" in campos:
            dados["versao"] = situacao.versao(campos["editar_id"])
        return {campo: valor for campo, valor in dados.items() if valor is not None}

    def enviar(self, **campos):
        return self.entrar(self.dono).post(URL, self.dados(**campos))

    def rejeitada(self, **campos):
        return self.solicitacao(
            status=S.STATUS_REJEITADO,
            status_gestor=S.STATUS_REJEITADO,
            motivo_rejeicao_gestor="faltou a nota",
            **campos,
        )

    def test_carteira_digital_guarda_a_chave(self):
        self.enviar(
            forma_pagamento="TRANSFERENCIA", transf_banco="Carteira Digital",
            transf_carteira_digital="eu@carteira.example", transf_cpf="11144477735",
        )
        self.assertEqual(S.objects.latest("pk").transf_conta_numero, "eu@carteira.example")

    def test_envia_pedido(self):
        resposta = self.enviar()
        sol = S.objects.get()
        self.assertRedirects(resposta, f"/reembolso/{sol.pk}/enviado/")
        self.assertEqual(str(sol.valor_total), "1234.56")
        self.assertEqual(sol.itens.count(), 1)
        self.assertEqual(mail.outbox[0].to, [self.chefe.email])

    def test_rascunho_enviado_pela_primeira_vez_tambem_mostra_o_recibo(self):
        self.enviar(acao="rascunho")
        sol = S.objects.get()
        self.assertRedirects(self.enviar(acao="enviar", editar_id=sol.pk), f"/reembolso/{sol.pk}/enviado/")
        self.assertEqual(S.objects.count(), 1)

    def test_reenvio_volta_para_meus_reembolsos(self):
        sol = self.rejeitada()
        self.assertRedirects(self.enviar(editar_id=sol.pk), "/meus-reembolsos/")

    def test_erro_nao_grava_nada(self):
        casos = {
            "sem centro de custo": {"centro_custo": ""},
            "sem item": {"valor_0": ""},
            "sem descrição": {"descricao_0": ""},
            "sem comprovante": {"anexo_0": None},
            "cpf incompleto": {"forma_pagamento": "PIX", "pix_cpf": "123"},
            "gestor inválido": {"nome_gestor": "abc"},
            "gestor é quem pediu": {"nome_gestor": self.dono.email},
        }
        for nome, campos in casos.items():
            with self.subTest(nome):
                resposta = self.enviar(**campos)
                self.assertEqual(resposta.status_code, 200)
                self.assertEqual(len([m for m in resposta.context["messages"] if m.level_tag == "error"]), 1)
                self.assertFalse(S.objects.exists())
                self.assertEqual(mail.outbox, [])

    def test_erro_no_reenvio_preserva_o_pedido_rejeitado(self):
        sol = self.rejeitada()
        self.enviar(editar_id=sol.pk, descricao_0="")
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_REJEITADO)
        self.assertEqual(sol.itens.get().descricao, "recibo")

    def test_reenvio_guarda_o_motivo_da_rejeicao_no_historico(self):
        sol = self.rejeitada()
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.motivo_rejeicao_gestor), (S.STATUS_PENDENTE, ""))
        historico = HistoricoReembolso.objects.get(solicitacao=sol).descricao
        self.assertIn("Motivo da rejeição pelo gestor: faltou a nota. Alterações", historico)

    def test_erro_do_financeiro_preserva_os_itens(self):
        sol = self.aprovada()
        self.entrar(self.financeiro).post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(anexo_0=None))
        self.assertEqual(sol.itens.get().descricao, "recibo")
        sol.refresh_from_db()
        self.assertEqual(sol.valor_total, 10)

    def test_guarda_os_quilometros(self):
        TipoDespesa.objects.update_or_create(codigo="DESLOCAMENTO", defaults={"nome": "Carro", "exige_km": True})
        self.enviar(tipo_despesa_0="DESLOCAMENTO", km_0="12,5")
        self.assertEqual(S.objects.get().itens.get().km, Decimal("12.50"))

    def test_tipo_com_comprovante_opcional(self):
        TipoDespesa.objects.create(codigo="GORJETA", nome="Gorjeta", anexo_opcional=True)
        self.enviar(tipo_despesa_0="GORJETA", anexo_0=None)
        self.assertEqual(S.objects.get().itens.count(), 1)

    def test_nao_edita_pedido_de_outra_pessoa(self):
        sol = self.rejeitada(user=self.colega)
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_REJEITADO)
        self.assertEqual(S.objects.count(), 1)
