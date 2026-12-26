"""O que precisa valer para pagar, e o que a edição do financeiro guarda, mostra e registra."""
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from intra import decisoes, privacidade, situacao
from intra.models import Configuracao

from .base import BaseReembolso, S, SENHA, User
from .test_edicao_do_financeiro import APROVADO, PENDENTE, REJEITADO, ComFinanceiro


class ComExcluida(ComFinanceiro):
    def excluir_a_chefe(self):
        privacidade.excluir(self.chefe, self.financeiro)
        self.chefe.refresh_from_db()

    def pedido(self):
        request = RequestFactory().get("/")
        request.user = self.financeiro
        return request


class QuemAprovouTest(ComExcluida):
    def paga(self, **campos):
        return self.aprovada(**{
            "aprovado_por_gestor": self.chefe, "pago": True, "pago_em": timezone.now(), "concluido": True,
            "concluido_em": timezone.now(), "status": S.STATUS_CONCLUIDO, **campos,
        })

    def test_desfazer_o_pagamento_pede_outra_aprovacao(self):
        for alvo in ("aguardando_gestor_admin", "aguardando_pagamento", "rejeitado_gestor_admin"):
            with self.subTest(alvo):
                sol = self.paga()
                if self.chefe.is_active:
                    self.excluir_a_chefe()
                aviso = self.salvar(
                    sol, nome_gestor=self.outro_gestor.email, status_admin=alvo, motivo_rejeicao="confira"
                )
                self.assertIn("modificada com sucesso", aviso)
                self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), (alvo, self.financeiro))

    def test_no_proprio_pedido_nao_aprova_no_lugar_do_gestor(self):
        sol = self.paga(user=self.financeiro)
        self.excluir_a_chefe()
        aviso = self.salvar(sol, nome_gestor=self.outro_gestor.email, status_admin="aguardando_pagamento")
        self.assertIn("Você não pode aprovar o próprio pedido", aviso)
        self.assertTrue(sol.pago)

    def test_pedido_que_continua_pago_guarda_quem_aprovou(self):
        sol = self.paga()
        self.excluir_a_chefe()
        self.salvar(sol, nome_gestor=self.outro_gestor.email, status_admin="pago_aguardando_assinaturas")
        self.assertEqual((sol.pago, sol.aprovado_por_gestor), (True, self.chefe))

    def test_nao_paga_nem_agenda_sem_quem_assine(self):
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        # A exclusão recusa quem tem pedido em andamento: este ficou assim por um pagamento desfeito.
        User.objects.filter(pk=self.chefe.pk).update(is_active=False, username=f"excluido-{self.chefe.pk}")
        amanha = timezone.localdate() + timedelta(days=1)
        for agir in (
            lambda: decisoes.marcar_paga(sol.pk, self.financeiro, self.pedido()),
            lambda: decisoes.pagar_ou_agendar(sol.pk, self.financeiro, self.pedido(), amanha),
        ):
            with self.assertRaisesMessage(decisoes.NaoPermitido, "indique outro gestor"):
                agir()
        sol.refresh_from_db()
        self.assertEqual((sol.pago, sol.data_pagamento_programada), (False, None))


class PagarTest(ComExcluida):
    def test_so_paga_com_as_duas_aprovacoes(self):
        for gestor in (PENDENTE, REJEITADO):
            for agir in ("marcar_paga", "pagar_ou_agendar"):
                with self.subTest(gestor=gestor, agir=agir):
                    sol = self.aprovada(status_gestor=gestor)
                    with self.assertRaisesMessage(decisoes.NaoPermitido, "não pode ser marcada como paga"):
                        getattr(decisoes, agir)(sol.pk, self.financeiro, self.pedido())
                    sol.refresh_from_db()
                    self.assertFalse(sol.pago)

    def test_pagamento_programado_nao_perde_a_vez(self):
        ontem = timezone.localdate() - timedelta(days=1)

        def agendada(**campos):
            return self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=ontem, **campos)

        saiu = self.pessoa("saiu")
        User.objects.filter(pk=saiu.pk).update(is_active=False, username=f"excluido-{saiu.pk}")
        for _ in range(10):
            agendada(status_gestor=PENDENTE)
            agendada(aprovado_por_gestor=saiu)
        certo = agendada(aprovado_por_gestor=self.chefe)
        sem_quem = agendada()  # antigo, sem o registro de quem aprovou
        cache.clear()
        decisoes.processar_pagamentos_programados(self.pedido())
        self.assertEqual(list(S.objects.filter(pago=True).order_by("pk")), [certo, sem_quem])


class VersaoTest(ComFinanceiro):
    def test_situacao_que_muda_no_docusign_envelhece_a_tela(self):
        for depois in ({"envelope_id_docusign": "env"}, {"envelope_id_docusign": "e", "status_docusign": "completed"}):
            with self.subTest(depois):
                sol = self.aprovada(pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
                antiga = self.tela(sol, descricao_0="outra", status_admin="aguardando_gestor_admin")
                S.objects.filter(pk=sol.pk).update(**depois)
                self.assertIn("mudou enquanto esta tela estava aberta", self.salvar(sol, antiga))
                self.assertTrue(sol.pago)
                self.assertFalse(sol.historico.exists())

    def test_so_a_entrega_do_envelope_nao_envelhece(self):
        sol = self.aprovada(pago=True, envelope_id_docusign="env", status_docusign="sent")
        antes = situacao.versao(sol.pk)
        S.objects.filter(pk=sol.pk).update(status_docusign="delivered")
        self.assertEqual(situacao.versao(sol.pk), antes)
        S.objects.filter(pk=sol.pk).update(status_docusign="completed")
        self.assertNotEqual(situacao.versao(sol.pk), antes)

    def test_motivos_contam(self):
        for campo in ("motivo_rejeicao_gestor", "motivo_rejeicao_gestor_admin"):
            sol = self.solicitacao()
            antes = situacao.versao(sol.pk)
            S.objects.filter(pk=sol.pk).update(**{campo: "outro"})
            self.assertNotEqual(situacao.versao(sol.pk), antes)

    def test_a_tela_leva_a_versao_no_formulario(self):
        sol = self.aprovada()
        self.assertContains(
            self.client.get(self.url(sol)), f'<input type="hidden" name="versao" value="{situacao.versao(sol.pk)}">'
        )

    def test_aviso_lista_tambem_situacao_data_e_motivo(self):
        for campos, textos in (
            ({"status_admin": "pagamento_agendado", "data_pagamento": "2099-01-02"},
             ("Situação: Pagamento agendado", "Data do pagamento: 02/01/2099")),
            ({"status_admin": "rejeitado_gestor_admin", "motivo_rejeicao": "sem nota"},
             ("Situação: Rejeitado pelo financeiro", "Motivo da rejeição: sem nota")),
            ({"pix_chave": "outra", "descricao_0": "táxi"}, ("Destino do pagamento mudou (chave PIX", "táxi")),
        ):
            sol = self.aprovada()
            antiga = self.tela(sol, **campos)
            S.objects.filter(pk=sol.pk).update(pago_em=timezone.now())
            aviso = self.salvar(sol, antiga)
            for texto in textos:
                self.assertIn(texto, aviso)


class EdicaoTest(ComFinanceiro):
    def test_recusa_devolve_valor_e_chave_digitados(self):
        sol = self.aprovada()
        resposta = self.client.post(self.url(sol), self.tela(
            sol, valor_0="7,00", pix_chave="chave-digitada", status_admin="pagamento_agendado",
            data_pagamento=timezone.localdate().isoformat(),
        ))
        dados = resposta.context["tela"]["solicitacao"]
        self.assertEqual((dados["pix_chave"], dados["itens"][0]["valor"]), ("chave-digitada", 7))
        self.assertContains(resposta, "a partir de amanhã")
        sol.refresh_from_db()
        self.assertEqual((sol.valor_total, sol.pix_chave), (10, "PIX-SECRETA"))

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_limite_barra_o_aumento_e_deixa_salvar_igual_ou_menor(self):
        Configuracao.objects.update_or_create(pk=1, defaults={"limite_por_pedido": 5})
        cache.clear()
        sol = self.aprovada()
        self.assertIn("passa do limite", self.erros(sol, valor_0="11,00"))
        for valor in ("10,00", "9,00"):
            self.assertIn("modificada com sucesso", self.salvar(sol, valor_0=valor))

    def erros(self, sol, **campos):
        return self.client.post(self.url(sol), self.tela(sol, **campos)).content.decode()

    def test_concluir_guarda_a_data_do_pagamento(self):
        quando = timezone.now() - timedelta(days=3)
        sol = self.aprovada(pago=True, pago_em=quando, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.salvar(sol, status_admin="concluido")
        self.assertEqual((sol.concluido, sol.pago_em), (True, quando))

    def test_concluido_antigo_sem_marca_de_pago(self):
        def antigo():
            return self.aprovada(concluido=True, status=S.STATUS_CONCLUIDO, concluido_em=timezone.now())

        sol = antigo()
        self.salvar(sol, status_admin="pago_aguardando_assinaturas")
        self.assertIn("PAGAMENTO_REALIZADO", self.acoes(sol))
        sol = antigo()
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertNotIn("PAGAMENTO_DESFEITO", self.acoes(sol))
        self.assertIn("CONCLUSAO_DESFEITA", self.acoes(sol))
        self.assertTrue(privacidade.ja_foi_pago(sol))
        self.assertTrue(S.objects.filter(privacidade.PAGO, pk=sol.pk).exists())

    def test_motivo_grande_cabe(self):
        sol = self.aprovada()
        self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="m" * 700)
        self.assertEqual(sol.motivo_rejeicao_gestor_admin, "m" * 500)

    def test_falha_ao_pedir_assinatura_aparece(self):
        sol = self.aprovada()
        with patch("intra.views.reembolso._pedir_assinaturas", return_value=("error", "sem resposta")):
            aviso = self.salvar(sol, status_admin="pago_aguardando_assinaturas")
        self.assertIn("o pedido de assinatura falhou: sem resposta.", aviso)

    def test_motivo_mostrado_e_de_quem_rejeitou_por_ultimo(self):
        textos = {"motivo_rejeicao_gestor": "do gestor", "motivo_rejeicao_gestor_admin": "do financeiro"}
        do_gestor = self.solicitacao(status_gestor=REJEITADO, status=REJEITADO, **textos)
        do_financeiro = self.solicitacao(
            status_gestor=APROVADO, status_gestor_admin=REJEITADO, status=REJEITADO, **textos
        )
        self.assertEqual(do_gestor.motivo_da_rejeicao, "do gestor")
        self.assertEqual(do_financeiro.motivo_da_rejeicao, "do financeiro")

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_modificar_so_aparece_para_quem_pode(self):
        proprio, de_outro = self.solicitacao(user=self.financeiro), self.solicitacao()

        def pode(sol, quem=self.financeiro):
            url = reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])
            return self.entrar(quem).get(url).json()["pode_modificar"]

        self.assertEqual((pode(proprio), pode(de_outro), pode(de_outro, self.chefe)), (True, True, False))
        Configuracao.objects.update_or_create(pk=1, defaults={"financeiro_aprova_proprio": False})
        cache.clear()
        self.assertEqual((pode(proprio), pode(de_outro)), (False, True))


class PainelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(self.raiz)

    def test_concluido_sem_marca_de_pago_nao_sai_por_nenhuma_tela(self):
        sol = self.aprovada(concluido=True, status=S.STATUS_CONCLUIDO)
        self.client.post(reverse("admin:intra_solicitacaoreembolso_delete", args=[sol.pk]), {"post": "yes"})
        self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_excluir", args=[sol.pk]))
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_painel_salva_com_o_pedido_travado(self):
        sol = self.solicitacao()
        url = reverse("admin:intra_solicitacaoreembolso_change", args=[sol.pk])
        with CaptureQueriesContext(connection) as consultas:
            self.client.post(url, {})
        self.assertTrue([c for c in consultas if "FOR UPDATE" in c["sql"] and "solicitacaoreembolso" in c["sql"]])
