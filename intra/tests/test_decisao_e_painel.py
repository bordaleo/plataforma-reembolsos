"""A aprovação do gestor só existe se foi dada, e pedido pago fica guardado também no painel."""
import smtplib
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from intra import assinaturas, correio

from .base import S, BaseReembolso
from .test_edicao_do_financeiro import APROVADO, PENDENTE, REJEITADO, ComFinanceiro
from .test_retorno_ao_gestor import Itens

ERRO = ("error", "não foi possível gerar o documento")


class RejeicaoTest(Itens, ComFinanceiro):
    def test_rejeicao_do_financeiro_so_depois_da_aprovacao_do_gestor(self):
        casos = {
            "pendente": {},
            "rejeitado pelo gestor": {
                "status": REJEITADO, "status_gestor": REJEITADO, "motivo_rejeicao_gestor": "gasto pessoal",
            },
        }
        for nome, campos in casos.items():
            with self.subTest(nome):
                sol = self.solicitacao(**campos)
                aviso = self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="falta nota")
                self.assertIn("escolha Rejeitado pelo gestor", aviso)
                self.assertEqual(sol.status_gestor, campos.get("status_gestor", PENDENTE))
                self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="falta nota")
                self.assertEqual(self.situacao_de(sol), "rejeitado_gestor")

    def test_reenvio_de_pedido_que_o_gestor_nao_aprovou_volta_para_ele(self):
        for decisao, esperado in ((PENDENTE, "aguardando_gestor"), (APROVADO, "aguardando_gestor_admin")):
            with self.subTest(decisao):
                sol = self.solicitacao(status=REJEITADO, status_gestor=decisao, status_gestor_admin=REJEITADO)
                self.entrar(self.dono).post("/reembolso/", self.tela(sol, editar_id=sol.pk, acao="enviar", pix_chave="outra"))
                self.assertEqual(self.situacao_de(sol), esperado)

    def test_aprovar_pela_edicao_avisa_como_o_botao(self):
        casos = [("aguardando_gestor_admin", "Aprovada pelo Gestor"), ("aguardando_pagamento", "Reembolso Aprovada -")]
        for alvo, assunto in casos:
            with self.subTest(alvo):
                sol = self.solicitacao()
                mail.outbox.clear()
                self.salvar(sol, status_admin=alvo)
                self.assertEqual(len(mail.outbox), 1)
                self.assertIn(assunto, mail.outbox[0].subject)
                self.salvar(sol, status_admin=alvo, descricao_0="outra")
                self.assertEqual(len(mail.outbox), 1)

    def test_salvar_texto_antigo_com_quebra_mantem_as_assinaturas(self):
        sol = self.aprovada()
        sol.itens.update(
            descricao="um\r\ndois", tipo_despesa="PASSAGENS", cod_despesa="1", data_despesa="2026-01-10",
        )
        S.objects.filter(pk=sol.pk).update(centro_custo="Área", pix_banco="Banco", pix_cpf="52998224725")
        self.pagar(sol)
        doc = assinaturas.documento_atual(sol)
        self.salvar(sol, descricao_0="umdois")
        self.assertEqual(assinaturas.documento_atual(sol), doc)
        self.salvar(sol, descricao_0="três")
        self.assertNotEqual(assinaturas.documento_atual(sol), doc)

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_pago_sem_envelope_aguarda_assinatura(self):
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.assertEqual(self.situacao_de(sol), "pago_aguardando_assinaturas")


class DataELoteTest(ComFinanceiro):
    def lote(self, *pedidos, **campos):
        resposta = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids": [p.pk for p in pedidos], "versoes": self.versoes(*pedidos), **campos,
        }, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def pedido(self):
        return self.solicitacao(status_gestor=APROVADO)

    def test_data_passada_nao_paga(self):
        ontem = (timezone.localdate() - timedelta(days=1)).isoformat()
        for data in (ontem, "0026-12-30"):
            with self.subTest(data):
                sol = self.pedido()
                self.assertIn("já passou", self.lote(sol, data_pagamento=data))
                um = self.client.post(
                    reverse("intra:reembolso_programar_pagamento", args=[sol.pk]),
                    {"data_pagamento": data, "versoes": self.versoes(sol)}, follow=True,
                )
                self.assertContains(um, "já passou")
                sol.refresh_from_db()
                self.assertEqual((sol.pago, sol.status_gestor_admin), (False, PENDENTE))
        self.lote(sol, data_pagamento=timezone.localdate().isoformat())
        sol.refresh_from_db()
        self.assertTrue(sol.pago)

    def test_lote_diz_em_quais_a_assinatura_falhou(self):
        um, dois = self.pedido(), self.pedido()
        with patch("intra.decisoes._pedir_assinaturas", side_effect=lambda sol, r: ERRO if sol.pk == um.pk else ("ok", None)):
            aviso = self.lote(um, dois, marcar_como_pago="on")
        self.assertIn("2 solicitações aprovadas e marcadas como pagas", aviso)
        self.assertIn(f"#{um.pk}: não foi possível gerar o documento", aviso)
        self.assertNotIn(f"#{dois.pk}:", aviso)

    def test_numero_enorme_nao_derruba_a_tela(self):
        gigante = "9" * 5000
        sol = self.pedido()
        for url in (f"/aprovar-reembolsos/?busca={gigante}", f"/ultimos-reembolsos/?id={gigante}", f"/reembolso/?editar={gigante}"):
            with self.subTest(url[:30]):
                self.assertEqual(self.client.get(url, follow=True).status_code, 200)
        resposta = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids": [gigante], "versoes": f"{gigante}:x", "marcar_como_pago": "on"}, follow=True)
        self.assertContains(resposta, "Seleção inválida")
        self.assertIn("1 solicitação aprovada", self.lote(sol, marcar_como_pago="on"))


class PainelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = get_user_model().objects.create_superuser("raiz", "raiz@example.test", "x")
        self.entrar(self.raiz)
        self.pago = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)

    def apagar(self, obj):
        nome = f"admin:{obj._meta.app_label}_{obj._meta.model_name}_delete"
        self.client.post(reverse(nome, args=[obj.pk]), {"post": "yes"})
        return not type(obj).objects.filter(pk=obj.pk).exists()

    def test_pedido_pago_nao_sai(self):
        self.assertFalse(self.apagar(self.pago))
        self.client.post(reverse("admin:intra_solicitacaoreembolso_changelist"), {
            "action": "delete_selected", "_selected_action": [self.pago.pk], "post": "yes"})
        self.assertTrue(S.objects.filter(pk=self.pago.pk).exists())
        self.assertFalse(self.apagar(self.dono))

    def test_pedido_nunca_pago_e_a_conta_dele_saem(self):
        self.assertTrue(self.apagar(self.solicitacao()))
        self.solicitacao(user=self.colega)
        self.assertTrue(self.apagar(self.colega))

    def test_quem_recebe_e_quanto_so_muda_nas_telas(self):
        self.client.post(reverse("admin:intra_solicitacaoreembolso_change", args=[self.pago.pk]), {
            "user": self.colega.pk, "forma_pagamento": "PIX", "pix_chave": "desvio", "cod_despesa": "1",
            "envelope_id_docusign": "x"})
        self.pago.refresh_from_db()
        self.assertEqual(
            (self.pago.user, self.pago.pix_chave, self.pago.envelope_id_docusign or ""), (self.dono, "PIX-SECRETA", ""))


class CorreioTest(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_servidor_parado_e_tentado_uma_vez_so(self):
        with patch.object(smtplib, "SMTP", side_effect=TimeoutError) as smtp:
            for calado in (False, True, False):
                carteiro = correio.Correio(fail_silently=calado)
                if calado:
                    self.assertIsNone(carteiro.open())
                else:
                    self.assertRaises(OSError, carteiro.open)
        self.assertEqual(smtp.call_count, 1)

    def test_falha_calada_tambem_marca(self):
        with patch.object(smtplib, "SMTP", side_effect=TimeoutError):
            self.assertIsNone(correio.Correio(fail_silently=True).open())
        self.assertRaises(correio.CorreioFora, correio.Correio().open)

    def test_servidor_que_responde_segue_normal(self):
        with patch.object(smtplib, "SMTP") as smtp:
            for _ in range(2):
                self.assertTrue(correio.Correio().open())
        self.assertEqual(smtp.call_count, 2)
