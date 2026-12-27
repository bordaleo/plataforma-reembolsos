"""Regras da empresa: valor do pedido, códigos de despesa, exclusão registrada, prazos de guarda e lembretes."""
import threading
from datetime import timedelta
from contextlib import nullcontext
from importlib import import_module
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.apps import apps
from django.contrib import admin
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection, connections
from django.db.models import F
from django.test import RequestFactory, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from intra import admin as admin_do_sistema, assinaturas, gestores, lembretes, pdf_folha, privacidade, situacao
from intra.models import CentroCusto, ExclusaoPedido, GestorAutorizado, HistoricoReembolso, PerfilSolicitante, RegraUsuario
from intra.views import reembolso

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
        self.assertIn("enviado.", self.enviar("0,01"))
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

    def test_quem_excluiu_sem_ter_nome(self):
        """Sem nome, vale o e-mail, que sai com a conta; sem e-mail, o nome de usuário."""
        for apagar in ("tela", "painel"):
            with self.subTest(apagar):
                outro = self.pessoa(f"fin-{apagar}", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
                PerfilSolicitante.objects.filter(user=outro).update(nome_solicitante="")
                outro = User.objects.get(pk=outro.pk)
                self.excluir(self.aprovada(), outro)
                registro = ExclusaoPedido.objects.first()
                self.assertEqual(registro.quem_nome, outro.email)
                if apagar == "tela":
                    privacidade.excluir(outro, self.financeiro)
                else:
                    painel = admin.site._registry[User]
                    numero = outro.pk
                    with self.assertLogs("intra.privacidade", "INFO") as log, self.captureOnCommitCallbacks(execute=True):
                        painel.delete_model(SimpleNamespace(user=self.financeiro), outro)
                    self.assertIn(f"Excluído: conta {numero}", str(log.output))
                registro.refresh_from_db()
                self.assertEqual(registro.quem_nome, "Pessoa excluída")
        raiz = User.objects.create_superuser("raiz", "", SENHA)
        privacidade.apagar_pedido(self.aprovada(), por=raiz)
        self.assertEqual(ExclusaoPedido.objects.first().quem_nome, "raiz")
        privacidade.tirar_email_dos_registros(raiz)
        self.assertEqual(ExclusaoPedido.objects.first().quem_nome, "raiz")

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


class RejeitadosPeloGestorTest(BaseReembolso):
    def lista(self, pessoa, url, aba):
        contexto = self.entrar(pessoa).get(url, {"tabela_atual": aba}).context
        return [p.pk for p in contexto["pedidos"]], [a["id"] for a in contexto["abas"]]

    def test_ficam_numa_aba_so_deles_para_o_financeiro(self):
        do_gestor = self.solicitacao(
            status=REJEITADO, status_gestor=REJEITADO, aprovado_por_gestor=self.chefe, aprovado_em_gestor=ha(1),
            motivo_rejeicao_gestor="falta nota",
        )
        do_financeiro = self.aprovada(status=REJEITADO, status_gestor_admin=REJEITADO, aprovado_por_gestor=self.chefe)
        self.solicitacao(status=RASCUNHO, status_gestor=RASCUNHO, status_gestor_admin=RASCUNHO)
        self.solicitacao()
        url = reverse("intra:ultimos_reembolsos")
        self.assertEqual(self.lista(self.financeiro, url, "rejeitados-gestor")[0], [do_gestor.pk])
        self.assertEqual(self.lista(self.financeiro, url, "rejeitados")[0], [do_financeiro.pk])
        self.assertEqual(self.lista(self.financeiro, url, "em-processo")[0], [])
        do_gestor_url = reverse("intra:ultimos_reembolsos_gestor")
        self.assertNotIn("rejeitados-gestor", self.lista(self.chefe, do_gestor_url, "rejeitados-gestor")[1])
        self.assertCountEqual(self.lista(self.chefe, do_gestor_url, "rejeitados")[0], [do_gestor.pk, do_financeiro.pk])
        self.assertEqual(self.entrar(self.dono).get(url).status_code, 403)

    def test_a_data_e_a_da_recusa(self):
        """A lista ordena e mostra quando foi recusado, e não quando foi feito."""
        def recusado(feito, recusa):
            sol = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO, aprovado_em_gestor=ha(recusa))
            S.objects.filter(pk=sol.pk).update(criado_em=ha(feito))
            return sol

        velho, novo = recusado(50, 1), recusado(10, 5)
        contexto = self.entrar(self.financeiro).get(
            reverse("intra:ultimos_reembolsos"), {"tabela_atual": "rejeitados-gestor"}).context
        velho.refresh_from_db()
        self.assertEqual([p.pk for p in contexto["pedidos"]], [velho.pk, novo.pk])
        self.assertEqual(contexto["pedidos"][0].data_da_lista, velho.aprovado_em_gestor)

    def test_cada_pedido_fica_numa_aba_so(self):
        """Pedido antigo pode ter a recusa do gestor junto com outra situação."""
        url, recusa = reverse("intra:ultimos_reembolsos"), {"status_gestor": REJEITADO}
        for campos, aba in (
            ({"status": S.STATUS_CONCLUIDO, "concluido": True}, "concluidos"),
            ({"status": REJEITADO, "status_gestor_admin": REJEITADO}, "rejeitados"),
            ({"status": S.STATUS_PAGAMENTO_AGENDADO}, "em-processo"),
        ):
            with self.subTest(aba):
                sol = self.solicitacao(**recusa, **campos)
                abas = ("em-processo", "concluidos", "rejeitados", "rejeitados-gestor")
                self.assertEqual([a for a in abas if sol.pk in self.lista(self.financeiro, url, a)[0]], [aba])

    def test_devolvido_por_gestor_nao_confirmado_fica_na_etapa_do_gestor(self):
        sol = self.solicitacao(nome_gestor="novo@example.test")
        GestorAutorizado.objects.create(email="novo@example.test")
        gestores.recusar("novo@example.test", self.financeiro)
        resposta = self.entrar(self.financeiro).get(
            reverse("intra:ultimos_reembolsos"), {"tabela_atual": "rejeitados-gestor"})
        self.assertEqual([p.pk for p in resposta.context["pedidos"]], [sol.pk])
        self.assertContains(resposta, "Rejeitados na etapa do gestor")


@override_settings(PRAZO_GUARDA_ANOS=5)
class PrazosTest(BaseReembolso):
    def vencidos(self):
        return set(privacidade.pedidos_vencidos().values_list("pk", flat=True))

    def antigo(self, dias, criar=None, **campos):
        """Um pedido em que tudo aconteceu há tantos dias."""
        sol = (criar or self.solicitacao)(**campos)
        S.objects.filter(pk=sol.pk).update(criado_em=ha(dias))
        return sol

    def limpar(self, *args):
        saida = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("limpar_dados", *args, stdout=saida)
        return saida.getvalue()

    def rejeitado(self, dias, **campos):
        return self.antigo(dias, status=REJEITADO, status_gestor=REJEITADO, aprovado_em_gestor=ha(dias), **campos)

    def test_rejeitado_nunca_pago_vence_em_um_ano(self):
        velho = self.rejeitado(370)
        self.rejeitado(360)
        self.antigo(370)  # ainda espera o gestor
        self.assertEqual(self.vencidos(), {velho.pk})
        for campo in ("aprovado_em_gestor", "aprovado_em_gestor_admin"):  # vale a decisão mais recente
            S.objects.filter(pk=velho.pk).update(**{campo: ha(10)})
            self.assertEqual(self.vencidos(), set())
            S.objects.filter(pk=velho.pk).update(**{campo: ha(370)})
        HistoricoReembolso.objects.create(solicitacao=velho, acao="Modificada")
        self.assertEqual(self.vencidos(), set())

    def test_rejeitado_que_ja_foi_pago_segue_o_prazo_da_empresa(self):
        sol = self.rejeitado(400)
        HistoricoReembolso.objects.create(solicitacao=sol, acao="PAGAMENTO_DESFEITO")
        for dias, vence in ((400, False), (365 * 5 + 10, True)):
            HistoricoReembolso.objects.update(criado_em=ha(dias))
            self.assertEqual(self.vencidos(), {sol.pk} if vence else set())

    def test_reenviado_ou_reaberto_nao_vence_como_rejeitado(self):
        for status in (PENDENTE, RASCUNHO):
            sol = self.rejeitado(400)
            self.assertIn(sol.pk, self.vencidos())
            S.objects.filter(pk=sol.pk).update(status=status, status_gestor=status)
            self.assertNotIn(sol.pk, self.vencidos())

    def test_comando_mostra_o_rejeitado_antes_de_apagar(self):
        sol = self.rejeitado(400)
        self.assertIn(f"Rejeitados nunca pagos, há mais de 1 ano: #{sol.pk}\n", self.limpar())
        self.assertTrue(S.objects.exists())
        self.limpar("--confirmar")
        self.assertFalse(S.objects.exists())

    def pago(self, dias, **campos):
        return self.antigo(3000, self.aprovada, **{
            "pago": True, "status": S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, "pago_em": dias and ha(dias), **campos})

    def test_pago_sem_assinatura_conta_do_pagamento(self):
        velho = self.pago(365 * 5 + 10)
        self.pago(365 * 5 - 10)
        self.assertEqual(self.vencidos(), {velho.pk})
        velho.historico.create(acao="Modificada pelo gestor administrativo")  # mudar depois não recomeça o prazo
        self.assertEqual(self.vencidos(), {velho.pk})
        self.assertIn(f"Já pagos, há mais de 5 anos: #{velho.pk}\n", self.limpar())

    def test_desfazer_o_pagamento_tira_o_prazo_e_pagar_de_novo_recomeca(self):
        sol = self.pago(3000)
        self.entrar(self.financeiro)
        for alvo in ("aguardando_pagamento", "pago_aguardando_assinaturas"):
            situacao._aplicar_status_admin(sol, alvo, self.financeiro)
            sol.save()
            self.assertEqual(self.vencidos(), set())

    def test_pagar_de_novo_grava_a_data_de_agora(self):
        """O pedido antigo ainda pode trazer a data do pagamento que foi desfeito."""
        antiga = ha(3000)
        sol = self.aprovada(pago_em=antiga)
        situacao._aplicar_status_admin(sol, "pago_aguardando_assinaturas", self.financeiro)
        self.assertGreater(sol.pago_em, ha(1))
        sol.pago_em = antiga
        situacao._aplicar_status_admin(sol, "concluido", self.financeiro)  # continua pago: a data é a mesma
        self.assertEqual(sol.pago_em, antiga)

    def migrar(self):
        guarda = import_module("intra.migrations.0047_guarda_dos_antigos")
        guarda.registrar_pagamentos(apps, SimpleNamespace(connection=connection))
        guarda.datar_rascunhos(apps, SimpleNamespace(connection=connection))

    def test_pagamento_antigo_ganha_registro_e_segue_o_prazo_da_empresa(self):
        rascunho = {"status": RASCUNHO, "aviso_apagar_em": ha(40)}
        com_data = [self.rejeitado(400, pago_em=ha(500)), self.rejeitado(400, concluido_em=ha(500)),
                    self.antigo(400, pago_em=ha(500), **rascunho)]
        pelo_historico = []
        for acao, descricao in (
            ("Concluída", ""),
            (situacao.MODIFICADA, "Status: 'Aguarda assinatura' → 'Rejeitado pelo financeiro'"),
            (situacao.MODIFICADA, "Alterações: Status: 'Aprovado - Aguardando pagamento' → 'Pago - Aguardando assinaturas'"),
        ):
            sol = self.rejeitado(400)
            HistoricoReembolso.objects.create(solicitacao=sol, acao=acao, descricao=descricao)
            pelo_historico.append(sol)
        nunca = self.rejeitado(400)
        HistoricoReembolso.objects.create(
            solicitacao=nunca, acao=situacao.MODIFICADA, descricao="Status: 'Aguarda gestor' → 'Rejeitado pelo gestor'")
        ja_registrado = self.rejeitado(400, pago_em=ha(500))
        HistoricoReembolso.objects.create(solicitacao=ja_registrado, acao="PAGAMENTO_DESFEITO")
        pago = self.pago(400)
        HistoricoReembolso.objects.update(criado_em=ha(500))
        for _ in range(2):  # depois de voltar a versão, a segunda ida não repete o registro
            self.migrar()
        S.objects.filter(status=RASCUNHO).update(rascunho_em=ha(400))
        self.assertEqual(self.vencidos(), {nunca.pk})
        registros = HistoricoReembolso.objects.filter(acao="PAGAMENTO_REALIZADO")
        self.assertCountEqual(
            registros.values_list("solicitacao_id", flat=True), [s.pk for s in com_data + pelo_historico])
        self.assertFalse(registros.filter(criado_em__gt=ha(499)).exists())
        self.assertFalse(S.objects.filter(pago=False, pago_em__isnull=False).exists())
        self.assertEqual(S.objects.get(pk=pago.pk).pago_em, pago.pago_em)
        # Corrigido e reenviado, ou excluído à mão: o registro continua valendo.
        for sol in com_data + pelo_historico:
            sol.refresh_from_db()
            reembolso._reabrir(sol, False)
            sol.save()
            self.assertTrue(privacidade.ja_foi_pago(S.objects.get(pk=sol.pk)))
        self.assertEqual(privacidade.resumo(self.dono)["guarda"], 8)

    def test_prazo_do_rascunho_antigo_conta_da_atualizacao(self):
        antigo, datado = self.antigo(400, status=RASCUNHO), self.antigo(400, status=RASCUNHO, rascunho_em=ha(390))
        enviado = self.antigo(400)
        self.migrar()
        for sol in (antigo, enviado):
            sol.refresh_from_db()
        self.assertGreater(antigo.rascunho_em, ha(1))
        self.assertIsNone(enviado.rascunho_em)
        self.assertEqual(list(privacidade.rascunhos_parados(privacidade.UM_ANO - privacidade.AVISO_ANTES)), [datado])

    def test_agendado_nao_vence(self):
        self.antigo(3000, self.aprovada, data_pagamento_programada=ha(-5).date())
        self.assertEqual(self.vencidos(), set())

    def test_pago_antigo_sem_data_fica_e_aparece_a_parte(self):
        pago = self.pago(None)
        concluido = self.pago(3000, concluido=True, status=S.STATUS_CONCLUIDO)
        S.objects.filter(pk=concluido.pk).update(concluido_em=None)
        for args in ((), ("--confirmar",)):
            self.assertIn(f"não têm a data do pagamento ou da conclusão: #{pago.pk}, #{concluido.pk}\n", self.limpar(*args))
        self.assertEqual(S.objects.count(), 2)

    def test_envelope_aberto_e_cancelado_e_a_falha_e_avisada(self):
        for estado, cancela, chamadas in (("sent", True, 1), ("sent", False, 1), ("completed", False, 0)):
            with self.subTest(estado, cancela=cancela):
                sol = self.pago(3000, envelope_id_docusign="env-9", status_docusign=estado)
                with patch.object(assinaturas, "cancelar_envelope", return_value=cancela) as cancelar:
                    self.limpar()
                    cancelar.assert_not_called()
                    erro = StringIO()
                    with self.captureOnCommitCallbacks(execute=True) as depois:
                        # A gravação de cada pedido é confirmada antes de o comando terminar.
                        with patch.object(privacidade.transaction, "on_commit", side_effect=lambda f: f()):
                            with self.assertRaises(CommandError) if chamadas and not cancela else nullcontext():
                                call_command("limpar_dados", "--confirmar", stdout=StringIO(), stderr=erro)
                    self.assertEqual((cancelar.call_count, len(depois)), (chamadas, 0))
                self.assertFalse(S.objects.filter(pk=sol.pk).exists())
                self.assertEqual("env-9" in erro.getvalue(), bool(chamadas) and not cancela)

    def test_envelope_aberto_e_dito_mesmo_se_a_limpeza_parar(self):
        self.pago(3000, envelope_id_docusign="env-9", status_docusign="sent")
        erro = StringIO()
        with patch.object(assinaturas, "cancelar_envelope", return_value=False), \
                patch.object(privacidade.transaction, "on_commit", side_effect=lambda f: f()), \
                patch.object(privacidade, "arquivos_sem_dono", side_effect=OSError("fora")), \
                self.assertRaises(OSError):
            call_command("limpar_dados", "--confirmar", stdout=StringIO(), stderr=erro)
        self.assertIn("env-9", erro.getvalue())

    def test_rascunho_ja_pago_ou_com_registro_recente_nao_vence_em_um_ano(self):
        sol = self.antigo(500, status=RASCUNHO, rascunho_em=ha(500), aviso_apagar_em=ha(60))
        self.assertEqual(list(privacidade.rascunhos_parados(privacidade.UM_ANO)), [sol])
        registro = sol.historico.create(acao="PAGAMENTO_DESFEITO")
        sol.historico.filter(pk=registro.pk).update(criado_em=ha(500))
        self.assertEqual(list(privacidade.rascunhos_parados(privacidade.UM_ANO)), [])  # segue o prazo da empresa
        sol.historico.filter(pk=registro.pk).update(acao="Modificada")
        self.assertEqual(list(privacidade.rascunhos_parados(privacidade.UM_ANO)), [sol])
        sol.historico.filter(pk=registro.pk).update(criado_em=ha(10))
        self.assertEqual(list(privacidade.rascunhos_parados(privacidade.UM_ANO)), [])

    def test_rascunho_parado_so_vence_30_dias_depois_do_aviso(self):
        sol = self.antigo(500, status=RASCUNHO)
        self.assertEqual(self.vencidos(), set())
        S.objects.update(aviso_apagar_em=ha(29))
        self.assertEqual(self.vencidos(), set())
        S.objects.update(aviso_apagar_em=ha(31))
        self.assertEqual(self.vencidos(), {sol.pk})
        S.objects.update(rascunho_em=ha(360))  # avisado antes de completar um ano
        self.assertEqual(self.vencidos(), set())
        S.objects.update(rascunho_em=ha(370))
        self.assertIn(f"avisados: #{sol.pk}\n", self.limpar())
        self.assertTrue(S.objects.exists())
        self.assertIn(f"avisados: #{sol.pk}\n", self.limpar("--confirmar"))
        self.assertFalse(S.objects.exists())
        self.assertFalse(ExclusaoPedido.objects.exists())  # saiu pelo prazo, não por alguém

    def test_comprovante_do_rascunho_sai_junto(self):
        sol = self.antigo(500, status=RASCUNHO, aviso_apagar_em=ha(31))
        item = sol.itens.get()
        item.anexo.save("nota.pdf", SimpleUploadedFile("nota.pdf", PDF))
        self.assertTrue(item.anexo.storage.exists(item.anexo.name))
        self.limpar("--confirmar")
        self.assertFalse(item.anexo.storage.exists(item.anexo.name))

    def test_salvar_ou_enviar_o_rascunho_desfaz_o_aviso(self):
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao):
                sol = self.antigo(500, status=RASCUNHO, aviso_apagar_em=ha(31))
                self.entrar(self.dono).post(reverse("intra:reembolso"), {
                    "acao": acao, "editar_id": sol.pk, "versao": situacao.versao(sol.pk), "centro_custo": "Área",
                    "nome_gestor": self.chefe.email, "tipo_despesa_0": "PASSAGENS_ONIBUS", "cod_despesa_0": "1",
                    "data_despesa_0": "2026-01-10", "descricao_0": "ida", "valor_0": "5,00",
                    "anexo_0": SimpleUploadedFile("a.pdf", PDF, "application/pdf"),
                    "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B", "pix_cpf": "52998224725",
                })
                sol.refresh_from_db()
                self.assertEqual(sol.status, RASCUNHO if acao == "rascunho" else PENDENTE)
                self.assertIsNone(sol.aviso_apagar_em)
                self.assertEqual(bool(sol.rascunho_em), acao == "rascunho")
                self.assertEqual(self.vencidos(), set())


class LembretesTest(BaseReembolso):
    def abrir_inicio(self, pessoa=None):
        cache.clear()
        mail.outbox.clear()
        self.assertEqual(self.entrar(pessoa or self.colega).get(reverse("intra:home")).status_code, 200)
        return sorted((m.to[0], m.subject.split(" - ")[-1]) for m in mail.outbox)

    def test_rascunho_parado_avisa_uma_vez_e_aparece_na_lista(self):
        sol = self.solicitacao(status=RASCUNHO, rascunho_em=ha(330))
        self.assertEqual(self.abrir_inicio(), [])
        S.objects.update(rascunho_em=ha(340))
        self.assertEqual(self.abrir_inicio(), [(self.dono.email, f"Seu rascunho #{sol.pk} será apagado")])
        sol.refresh_from_db()
        data = timezone.localtime(sol.aviso_apagar_em + timedelta(days=30)).strftime("%d/%m/%Y")
        self.assertIn(data, mail.outbox[0].body)
        self.assertIn(f"?editar={sol.pk}", mail.outbox[0].body)
        self.assertEqual(self.abrir_inicio(), [])
        self.assertContains(self.entrar(self.dono).get(reverse("intra:meus_reembolsos")), f"apagado a partir de {data}")

    def test_rascunho_avisado_nao_e_avisado_de_novo_em_dias_seguintes(self):
        self.solicitacao(status=RASCUNHO, rascunho_em=ha(400))
        self.assertEqual(len(self.abrir_inicio()), 1)
        S.objects.update(aviso_tentado_em=ha(5))
        self.assertEqual(self.abrir_inicio(), [])

    def test_quem_ja_saiu_da_fila_nao_recebe(self):
        """Entre montar a fila e chegar a vez, outro servidor pode ter mandado."""
        rascunho, pago = self.solicitacao(status=RASCUNHO, rascunho_em=ha(400)), self.paga(20)
        S.objects.filter(pk=rascunho.pk).update(aviso_tentado_em=timezone.now())
        S.objects.filter(pk=pago.pk).update(assinatura_pedida_em=timezone.now())
        mail.outbox.clear()
        lembretes._avisar_rascunho(rascunho.pk, RequestFactory().get("/"))
        lembretes._lembrar_assinatura(pago.pk, RequestFactory().get("/"))
        self.assertEqual(mail.outbox, [])

    def test_cada_vez_manda_poucos(self):
        with patch.object(lembretes, "POR_VEZ", 2):
            for _ in range(3):
                self.solicitacao(status=RASCUNHO, rascunho_em=ha(400))
            self.assertEqual([len(self.abrir_inicio()) for _ in range(3)], [2, 1, 0])

    def test_aviso_que_nao_saiu_nao_faz_o_prazo_correr(self):
        self.solicitacao(status=RASCUNHO, rascunho_em=ha(400))
        with patch("intra.emails.send_mail", side_effect=OSError("sem rede")), self.assertLogs("intra", "ERROR"):
            self.abrir_inicio()
        self.assertIsNone(S.objects.get().aviso_apagar_em)
        self.assertEqual(self.abrir_inicio(), [])  # tenta de novo no dia seguinte
        S.objects.update(aviso_tentado_em=ha(2))
        self.assertEqual(len(self.abrir_inicio()), 1)
        self.assertIsNotNone(S.objects.get().aviso_apagar_em)

    def test_enquanto_o_aviso_nao_saiu_o_prazo_nao_comeca(self):
        sol = self.solicitacao(status=RASCUNHO, rascunho_em=ha(400))

        def enviar(*args, **opcoes):
            self.assertIsNone(S.objects.get().aviso_apagar_em)
            S.objects.filter(pk=sol.pk).update(rascunho_em=timezone.now())  # a pessoa salva enquanto o e-mail sai
            return True

        with patch.object(lembretes, "avisar_rascunho_parado", side_effect=enviar) as avisar:
            self.abrir_inicio()
        avisar.assert_called_once()
        self.assertIsNone(S.objects.get().aviso_apagar_em)

    def test_avisos_que_falham_nao_tiram_a_vez_dos_outros(self):
        for _ in range(lembretes.POR_VEZ):
            self.solicitacao(status=RASCUNHO, rascunho_em=ha(500))
        bom = self.solicitacao(user=self.pessoa("outra"), status=RASCUNHO, rascunho_em=ha(400))
        with patch.object(lembretes, "avisar_rascunho_parado", side_effect=lambda s, *_: s.pk == bom.pk):
            self.abrir_inicio()
            S.objects.filter(aviso_tentado_em__isnull=False).update(aviso_tentado_em=ha(2))  # já podem tentar de novo
            self.abrir_inicio()
        bom.refresh_from_db()
        self.assertIsNotNone(bom.aviso_apagar_em)

    def test_sem_a_quem_avisar_o_rascunho_fica(self):
        for campos in ({"is_active": False}, {"email": ""}):
            with self.subTest(campos):
                pessoa = self.pessoa(f"p{'email' in campos}")
                sol = self.solicitacao(user=pessoa, status=RASCUNHO, rascunho_em=ha(400))
                User.objects.filter(pk=pessoa.pk).update(**campos)
                with patch.object(lembretes, "avisar_rascunho_parado") as avisar:
                    self.abrir_inicio()
                avisar.assert_not_called()
                sol.refresh_from_db()
                self.assertIsNone(sol.aviso_apagar_em)

    def paga(self, dias):
        return self.aprovada(
            pago=True, pago_em=ha(dias), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.chefe,
        )

    def test_quem_nao_assinou_e_lembrado_a_cada_sete_dias(self):
        sol = self.paga(6)
        self.assertEqual(self.abrir_inicio(), [])
        S.objects.update(pago_em=ha(8))
        assunto = f"Lembrete: assine a solicitação #{sol.pk}"
        self.assertEqual(self.abrir_inicio(), [(self.chefe.email, assunto), (self.dono.email, assunto)])
        self.assertIn(f"/reembolso/{sol.pk}/assinar/", mail.outbox[0].body)
        self.assertEqual(self.abrir_inicio(), [])  # acabou de sair
        doc = assinaturas.preparar(sol)
        assinaturas.assinar(sol, self.dono, doc.sha256, "1.1.1.1", "teste")
        S.objects.update(assinatura_pedida_em=ha(8))
        self.assertEqual(self.abrir_inicio(), [(self.chefe.email, assunto)])

    def test_lembrete_que_nao_saiu_volta_no_dia_seguinte(self):
        self.paga(8)
        with patch("intra.assinaturas.send_mail", side_effect=OSError("sem rede")), self.assertLogs("intra", "ERROR"):
            self.abrir_inicio()
        self.assertEqual(self.abrir_inicio(), [])
        S.objects.update(assinatura_pedida_em=F("assinatura_pedida_em") - timedelta(days=1))
        self.assertEqual(len(self.abrir_inicio()), 2)

    def test_para_depois_de_60_dias_e_quando_nao_falta_ninguem(self):
        self.paga(61)
        concluido = self.paga(20)
        S.objects.filter(pk=concluido.pk).update(concluido=True)
        desfeito = self.paga(20)
        S.objects.filter(pk=desfeito.pk).update(pago=False)
        no_docusign = self.paga(20)
        S.objects.filter(pk=no_docusign.pk).update(envelope_id_docusign="abc")
        self.assertEqual(self.abrir_inicio(), [])

    def test_conta_desativada_nao_recebe_lembrete(self):
        sol = self.paga(8)
        for conta in (self.dono, self.chefe):
            User.objects.filter(pk=conta.pk).update(is_active=False)
        self.assertEqual(self.abrir_inicio(), [])
        sol = S.objects.get(pk=sol.pk)
        self.assertCountEqual(
            assinaturas.avisar(sol, RequestFactory().get("/")), [privacidade.nome_de(self.dono), privacidade.nome_de(self.chefe)])

    def test_docusign_e_demonstracao_nao_mandam(self):
        self.paga(20)
        for ajuste in ({"ASSINATURA_PROVEDOR": "docusign"}, {"DEMO": True}):
            with self.subTest(ajuste), override_settings(**ajuste):
                self.assertEqual(self.abrir_inicio(), [])
        self.assertEqual(len(self.abrir_inicio()), 2)

    def test_pedir_de_novo_conta_como_o_ultimo_email(self):
        sol = self.paga(20)
        self.entrar(self.financeiro).post(reverse("intra:reembolso_enviar_docusign", args=[sol.pk]))
        self.assertEqual(self.abrir_inicio(), [])

    def test_confere_no_maximo_uma_vez_por_hora(self):
        self.abrir_inicio()
        self.paga(20)
        self.client.get(reverse("intra:home"))
        self.assertEqual(mail.outbox, [])

    def test_um_lembrete_com_erro_nao_impede_os_outros(self):
        self.paga(20), self.paga(21)
        certo, chamadas = assinaturas.avisar, []

        def falha_no_primeiro(sol, *args, **kwargs):
            chamadas.append(sol.pk)
            if len(chamadas) == 1:
                raise RuntimeError("falha")
            return certo(sol, *args, **kwargs)

        with patch.object(lembretes.assinaturas, "avisar", falha_no_primeiro), self.assertLogs("intra", "ERROR"):
            self.assertEqual(len(self.abrir_inicio()), 2)


@skipUnlessDBFeature("has_select_for_update")
class DoisServidoresTest(TransactionTestCase):
    pessoa, solicitacao = BaseReembolso.pessoa, BaseReembolso.solicitacao

    def test_mandam_um_aviso_so(self):
        cache.clear()
        self.dono, self.chefe = self.pessoa("dono"), self.pessoa("chefe")
        sol = self.solicitacao(status=RASCUNHO, rascunho_em=ha(400))
        pedido, parados, vezes, linhas = RequestFactory().get("/"), lembretes._parados, [], []

        def outro():
            try:
                lembretes._avisar_rascunho(sol.pk, pedido)
            finally:
                connections.close_all()

        def no_meio():
            vezes.append(1)
            fila = parados()
            if len(vezes) == 1:  # o primeiro já conferiu e ainda não marcou: chega o segundo
                linhas.append(threading.Thread(target=outro))
                linhas[0].start()
                linhas[0].join(1)
                self.assertTrue(linhas[0].is_alive(), "O segundo não esperou.")
            return fila

        with patch.object(lembretes, "_parados", no_meio), \
                patch.object(lembretes, "avisar_rascunho_parado", return_value=True) as avisar:
            lembretes._avisar_rascunho(sol.pk, pedido)
            linhas[0].join(20)
        self.assertEqual((avisar.call_count, len(vezes)), (1, 2))
