"""Regras da empresa: valor do pedido, códigos de despesa, exclusão registrada, prazos de guarda e lembretes."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib import admin
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from intra import admin as admin_do_sistema, assinaturas, pdf_folha, privacidade, situacao
from intra.models import CentroCusto, ExclusaoPedido, RegraUsuario

from .base import PDF, S, SENHA, BaseReembolso, User
from .test_edicao_do_financeiro import ComFinanceiro

RASCUNHO, REJEITADO, PENDENTE = S.STATUS_RASCUNHO, S.STATUS_REJEITADO, S.STATUS_PENDENTE


def ha(dias):
    return timezone.now() - timedelta(days=dias)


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

    def test_nenhum_codigo_de_despesa_e_fixo_no_sistema(self):
        self.assertNotIn("2.5", pdf_folha._nomes_do_catalogo()[0])
        CentroCusto.objects.create(PROGRAMA="Área", CODIGO="2.5", DESCRICAO="Material da empresa")
        self.assertEqual(pdf_folha._nomes_do_catalogo()[0]["2.5"], "Material da empresa")
        self.assertContains(self.entrar(self.dono).get(reverse("intra:reembolso")), "Material da empresa")

    def test_documento_em_andamento_com_o_codigo_antigo_fica_como_esta(self):
        sol = self.aprovada(centro_custo="Área", pix_banco="Banco", pix_cpf="52998224725")
        sol.itens.update(tipo_despesa="PASSAGENS", cod_despesa="2.5", data_despesa="2026-01-10")
        self.pagar(sol)
        doc = assinaturas.documento_atual(sol)
        with doc.arquivo.open("rb") as arquivo:
            antes = arquivo.read()
        CentroCusto.objects.create(PROGRAMA="Área", CODIGO="2.5", DESCRICAO="Outro nome")
        self.assertIn("modificada", self.salvar(sol, cod_despesa_0="2.5"))
        atual = assinaturas.documento_atual(sol)
        with atual.arquivo.open("rb") as arquivo:
            self.assertEqual((atual.pk, atual.sha256, arquivo.read()), (doc.pk, doc.sha256, antes))

    def test_pedido_pago_nao_muda_de_valor_sem_desfazer_o_pagamento(self):
        for campos in ({"status_admin": "pago_aguardando_assinaturas"}, {"status_admin": "aguardando_pagamento"}):
            for valor in ("8,00", "12,00"):
                with self.subTest(valor, **campos):
                    sol = self.aprovada()
                    self.pagar(sol)
                    self.assertIn("Desfaça o pagamento", self.salvar(sol, valor_0=valor, **campos))
                    self.assertEqual((sol.pago, sol.valor_total), (True, 10))
        self.assertIn("modificada", self.salvar(sol, status_admin="aguardando_pagamento"))
        self.assertIn("modificada", self.salvar(sol, valor_0="8,00"))
        self.assertEqual((sol.pago, sol.valor_total), (False, 8))

    def test_pedido_pago_com_total_diferente_da_soma_ainda_e_desfeito(self):
        for total in (5, 12):  # a soma dos itens é 10
            with self.subTest(total):
                sol = self.aprovada()
                self.pagar(sol)
                S.objects.filter(pk=sol.pk).update(valor_total=total)
                sol.refresh_from_db()
                self.salvar(sol, descricao_0="só o texto")
                self.assertEqual((sol.pago, sol.valor_total, sol.itens.get().descricao), (True, total, "só o texto"))
                self.salvar(sol, status_admin="aguardando_pagamento")
                self.assertEqual((sol.pago, sol.valor_total), (False, total))


class ExclusaoRegistradaTest(BaseReembolso):
    def excluir(self, sol, por=None):
        self.entrar(por or self.financeiro)
        return self.client.post(reverse("intra:reembolso_admin_excluir", args=[sol.pk]))

    def test_aprovado_e_nao_pago_deixa_registro_com_quem_qual_e_quando(self):
        sol = self.aprovada(valor_total="123.45")
        self.excluir(sol)
        self.assertFalse(S.objects.exists())
        registro = ExclusaoPedido.objects.get()
        self.assertEqual(
            (registro.pedido, registro.quem, registro.pessoa, str(registro.valor), registro.situacao),
            (sol.pk, self.financeiro, self.dono, "123.45", "Aguarda pagamento"),
        )
        self.assertLess(timezone.now() - registro.criado_em, timedelta(minutes=1))
        tela = self.client.get(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]))
        self.assertContains(tela, f"pedido #{sol.pk}, de R$ 123,45, que estava em “Aguarda pagamento”")
        self.assertContains(tela, "Excluído por Financeiro")

    def test_quem_nao_e_do_financeiro_nao_exclui_nem_registra(self):
        sol = self.aprovada()
        for pessoa in (self.dono, self.chefe):
            self.assertEqual(self.excluir(sol, pessoa).status_code, 403)
        self.excluir(self.aprovada(pago=True))
        self.assertEqual((S.objects.count(), ExclusaoPedido.objects.count()), (2, 0))

    def test_excluir_a_pessoa_registra_os_pedidos_que_saem_e_nao_diz_de_quem_eram(self):
        rejeitado = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO)
        pago = self.aprovada(pago=True, pago_em=timezone.now())
        S.objects.filter(pk=pago.pk).update(concluido=True, concluido_em=timezone.now(), status=S.STATUS_CONCLUIDO)
        privacidade.excluir(self.dono, self.financeiro)
        self.assertEqual(list(S.objects.values_list("pk", flat=True)), [pago.pk])
        registro = ExclusaoPedido.objects.get()
        self.assertEqual((registro.pedido, registro.quem, registro.pessoa), (rejeitado.pk, self.financeiro, None))

    def test_painel_registra_um_a_um_e_em_lote_e_nao_mexe_no_registro(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        um, dois = self.aprovada(), self.solicitacao()
        self.entrar(raiz)
        self.client.post(reverse("admin:intra_solicitacaoreembolso_delete", args=[um.pk]), {"post": "yes"})
        self.client.post(reverse("admin:intra_solicitacaoreembolso_changelist"), {
            "action": "delete_selected", "_selected_action": [dois.pk], "post": "yes",
        })
        self.assertFalse(S.objects.exists())
        self.assertEqual(
            list(ExclusaoPedido.objects.order_by("pk").values_list("pedido", "quem", "situacao")),
            [(um.pk, raiz.pk, "Aguarda pagamento"), (dois.pk, raiz.pk, "Aguarda gestor")],
        )
        registro = ExclusaoPedido.objects.first()
        self.client.post(reverse("admin:intra_exclusaopedido_delete", args=[registro.pk]), {"post": "yes"})
        self.client.post(reverse("admin:intra_exclusaopedido_change", args=[registro.pk]), {"valor": "1"})
        self.assertEqual(self.client.get(reverse("admin:intra_exclusaopedido_add")).status_code, 403)
        registro.refresh_from_db()
        self.assertEqual(registro.valor, 10)

    @override_settings(PRAZO_GUARDA_ANOS=5)
    def test_apagar_a_conta_no_painel_registra_cada_pedido(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", "x")
        self.client.force_login(raiz)
        for em_lote in (False, True):
            with self.subTest(em_lote=em_lote):
                ExclusaoPedido.objects.all().delete()
                pessoa = self.pessoa(f"sai{em_lote}")
                numeros = {self.solicitacao(user=pessoa).pk, self.solicitacao(user=pessoa, status=REJEITADO).pk}
                if em_lote:
                    self.client.post(reverse("admin:auth_user_changelist"), {
                        "action": "delete_selected", "_selected_action": [pessoa.pk], "post": "yes"})
                else:
                    self.client.post(reverse("admin:auth_user_delete", args=[pessoa.pk]), {"post": "yes"})
                self.assertFalse(User.objects.filter(pk=pessoa.pk).exists())
                registros = ExclusaoPedido.objects.filter(quem=raiz, pessoa=None)
                self.assertEqual(set(registros.values_list("pedido", flat=True)), numeros)

    def test_pago_enquanto_a_conta_sai_em_lote_fica(self):
        sol = self.aprovada()
        painel, certo = admin.site.get_model_admin(User), admin_do_sistema._segurar_para_apagar
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", "x")

        def pago_antes(quem, pks):
            S.objects.filter(pk=sol.pk).update(pago=True)
            return certo(quem, pks)

        with patch.object(admin_do_sistema, "_segurar_para_apagar", pago_antes), \
                patch.object(admin_do_sistema.messages, "warning") as aviso, \
                patch("django.contrib.admin.ModelAdmin.message_user"):
            painel.delete_queryset(SimpleNamespace(user=raiz), User.objects.filter(pk__in=[self.dono.pk, self.colega.pk]))
        self.assertTrue(S.objects.filter(pk=sol.pk, user=self.dono).exists())
        self.assertFalse(User.objects.filter(pk=self.colega.pk).exists())
        self.assertIn(self.dono.username, aviso.call_args.args[1])

    def test_registro_guarda_o_nome_de_quem_excluiu_e_solta_o_de_quem_pediu(self):
        """Com pedido pago, a conta de quem pediu não é apagada, só esvaziada."""
        outro = self.pessoa("outro_fin", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        nome = privacidade.nome_de(outro)
        self.aprovada(pago=True, concluido=True, concluido_em=ha(1))
        self.excluir(self.aprovada(), outro)
        privacidade.excluir(outro, self.financeiro)
        self.assertContains(self.entrar(self.financeiro).get(
            reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])), f"Excluído por {nome}")
        privacidade.excluir(self.dono, self.financeiro)
        registro = ExclusaoPedido.objects.get()
        self.assertEqual((registro.quem, registro.quem_nome, registro.pessoa), (None, nome, None))

    def test_registro_sobrevive_a_conta_e_sai_no_prazo(self):
        self.excluir(self.aprovada())
        privacidade.excluir(self.dono, self.financeiro)
        registro = ExclusaoPedido.objects.get()
        self.assertIsNone(registro.pessoa)
        privacidade.limpar_vencidos()
        self.assertTrue(ExclusaoPedido.objects.exists())
        ExclusaoPedido.objects.update(criado_em=ha(365 * 5 + 10))
        self.assertEqual(privacidade.contar_vencidos()[3], 1)
        self.assertEqual(privacidade.limpar_vencidos()[3], 1)
        self.assertFalse(ExclusaoPedido.objects.exists())
