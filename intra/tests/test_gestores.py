"""Entrada de gestores: lista prévia e indicação confirmada pelo financeiro."""
from unittest import mock

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import override_settings
from django.urls import reverse

from intra import correio, situacao
from intra.models import GestorAutorizado, RegraUsuario

from .base import BaseReembolso, PDF, S, User

NOVO = "novo.gestor@example.test"


class BaseGestores(BaseReembolso):
    def adicionar(self, texto):
        self.entrar(self.financeiro)
        return self.client.post(reverse("intra:gestores_adicionar"), {"emails": texto})

    def decidir(self, email, acao):
        self.entrar(self.financeiro)
        return self.client.post(
            reverse("intra:gestores_decidir"), {"email": email, "acao": acao}
        )

    def eh_gestor(self, email):
        return RegraUsuario.objects.filter(
            user__email=email, role=RegraUsuario.ROLE_GESTOR
        ).exists()

    def pedir(self, gestor):
        self.entrar(self.dono)
        mail.outbox.clear()
        resposta = self.client.post(
            reverse("intra:reembolso"),
            {
                "centro_custo": "Área",
                "tipo_despesa_0": "REFEICAO",
                "cod_despesa_0": "1",
                "data_despesa_0": "2026-01-10",
                "descricao_0": "almoço",
                "valor_0": "10,00",
                "anexo_0": SimpleUploadedFile("r.pdf", PDF),
                "nome_gestor": gestor,
                "forma_pagamento": "PIX",
                "pix_chave": "chave",
                "pix_banco": "Banco",
                "pix_cpf": "52998224725",
            },
            follow=True,
        )
        return resposta, S.objects.order_by("-pk").first()

    def destinos(self):
        return sorted(d for m in mail.outbox for d in m.to)


class CadastroTest(BaseGestores):
    def cadastrar(self, email):
        self.client.logout()
        self.client.post("/esqueceu-acesso/", {"email": email})
        user = User.objects.get(email=email)
        self.entrar(user)
        self.client.post(
            "/completar-cadastro/",
            {
                "nome_solicitante": "Pessoa",
                "tipo_pessoa": "PF",
                "forma_pagamento": "PIX",
                "chave_pix": "a@example.test",
                "banco_pix_select": "Nubank",
                "banco_pix": "Nubank",
                "cpf_pix": "529.982.247-25",
            },
        )
        user.perfil_solicitante.refresh_from_db()
        self.assertTrue(user.perfil_solicitante.dados_completos)
        return user

    def test_cadastro_comum_comeca_como_solicitante(self):
        user = self.cadastrar("comum@example.test")
        self.assertEqual(user.regras_usuario.count(), 0)
        self.assertEqual(self.client.get("/aprovar-reembolsos/").status_code, 403)

    def test_quem_esta_na_lista_ja_entra_como_gestor(self):
        self.adicionar(NOVO.upper())
        self.cadastrar(NOVO)
        self.assertTrue(self.eh_gestor(NOVO))

    def test_gestor_da_lista_aprova_sem_preencher_dados_bancarios(self):
        self.adicionar(NOVO)
        self.client.logout()
        self.client.post("/esqueceu-acesso/", {"email": NOVO})
        self.entrar(User.objects.get(email=NOVO))
        self.assertEqual(self.client.get("/aprovar-reembolsos/").status_code, 200)

    def test_quem_ja_era_gestor_continua(self):
        self.assertTrue(self.eh_gestor(self.chefe.email))
        self.entrar(self.financeiro)
        pagina = self.client.get(reverse("intra:gestores"))
        self.assertIn(
            self.chefe.email, [r.email for r in pagina.context["autorizados"]]
        )


class ListaTest(BaseGestores):
    def test_cola_varios_e_aponta_os_invalidos(self):
        self.adicionar(f"{NOVO}, b@example.test;c@example.test\n{NOVO} errado")
        self.assertEqual(
            list(GestorAutorizado.objects.values_list("email", flat=True).order_by("email")),
            ["b@example.test", "c@example.test", NOVO],
        )

    def test_o_que_nao_aparece_na_tela_sai_do_email_colado(self):
        for invisivel in ("\u200b", "\ufeff", "\u2060", "\u200e", "\u00ad"):
            with self.subTest(ascii(invisivel)):
                GestorAutorizado.objects.all().delete()
                self.adicionar(f"{NOVO}{invisivel}, <b@example.test>{invisivel}\n{invisivel}")
                self.assertEqual(
                    list(GestorAutorizado.objects.values_list("email", flat=True).order_by("email")), ["b@example.test", NOVO],
                )

    def test_autorizar_quem_ja_tem_conta_vale_na_hora(self):
        self.adicionar(self.colega.email)
        self.assertTrue(self.eh_gestor(self.colega.email))

    def test_nao_transforma_financeiro_em_gestor(self):
        self.adicionar(self.financeiro.email)
        self.assertFalse(self.eh_gestor(self.financeiro.email))
        self.assertEqual(GestorAutorizado.objects.count(), 0)

    def test_so_o_financeiro_mexe(self):
        for user in (self.dono, self.chefe):
            self.entrar(user)
            self.assertEqual(self.client.get(reverse("intra:gestores")).status_code, 403)
            for rota in ("gestores_adicionar", "gestores_decidir"):
                resposta = self.client.post(
                    reverse(f"intra:{rota}"),
                    {"emails": NOVO, "email": self.colega.email, "acao": "autorizar"},
                )
                self.assertEqual(resposta.status_code, 403)
        self.assertEqual(GestorAutorizado.objects.count(), 0)

    def test_abrir_o_endereco_nao_decide(self):
        self.entrar(self.financeiro)
        for rota in ("gestores_adicionar", "gestores_decidir"):
            self.assertEqual(self.client.get(reverse(f"intra:{rota}")).status_code, 405)


class IndicacaoTest(BaseGestores):
    def test_gestor_conhecido_recebe_direto(self):
        _, sol = self.pedir(self.chefe.email)
        self.assertEqual(sol.nome_gestor, self.chefe.email)
        self.assertEqual(self.destinos(), [self.chefe.email])
        self.assertFalse(GestorAutorizado.objects.exclude(situacao=GestorAutorizado.AUTORIZADO).exists())

    def test_gestor_colado_com_o_que_nao_aparece_e_o_mesmo(self):
        _, sol = self.pedir(f" {self.chefe.email}\u200b")
        self.assertEqual((sol.nome_gestor, sol.gestor), (self.chefe.email, self.chefe))

    def test_indicado_novo_espera_o_financeiro(self):
        resposta, sol = self.pedir(NOVO)
        self.assertEqual(sol.nome_gestor, NOVO)
        self.assertEqual(self.destinos(), [self.financeiro.email])
        [mensagem] = resposta.context["messages"]
        self.assertEqual(mensagem.level_tag, "success")  # a janela só mostra sucesso
        self.assertIn("assim que o financeiro confirmar", str(mensagem))
        registro = GestorAutorizado.objects.get()
        self.assertEqual(registro.situacao, GestorAutorizado.PENDENTE)
        self.assertEqual(registro.indicado_por, self.dono)

    def test_segundo_pedido_nao_repete_o_aviso(self):
        self.pedir(NOVO)
        self.pedir(NOVO)
        self.assertEqual(self.destinos(), [])

    def test_segundo_email_nao_aprova_antes_da_confirmacao(self):
        _, sol = self.pedir(self.colega.email)
        self.entrar(self.colega)
        self.client.post(f"/reembolso/{sol.pk}/decidir/", {"acao": "aprovar", "versoes": self.versoes(sol)})
        sol.refresh_from_db()
        self.assertEqual(sol.status_gestor, S.STATUS_PENDENTE)

    def test_confirmar_libera_e_avisa_o_gestor(self):
        _, sol = self.pedir(self.colega.email)
        mail.outbox.clear()
        self.decidir(self.colega.email, "autorizar")
        self.assertEqual(self.destinos(), [self.colega.email])
        self.entrar(self.colega)
        self.client.post(f"/reembolso/{sol.pk}/decidir/", {"acao": "aprovar", "versoes": self.versoes(sol)})
        sol.refresh_from_db()
        self.assertEqual(sol.status_gestor, S.STATUS_APROVADO)

    def test_recusar_devolve_para_editar(self):
        _, sol = self.pedir(NOVO)
        mail.outbox.clear()
        self.decidir(NOVO, "recusar")
        sol.refresh_from_db()
        self.assertEqual(sol.status_gestor, S.STATUS_REJEITADO)
        self.assertEqual(sol.historico.first().usuario, self.financeiro)
        self.assertEqual(self.destinos(), [self.dono.email])
        self.entrar(self.dono)
        self.assertEqual(self.client.get(f"/reembolso/?editar={sol.pk}").status_code, 200)
        resposta, _ = self.pedir(NOVO)
        self.assertIn("não autorizou", " ".join(map(str, resposta.context["messages"])))
        self.assertEqual(S.objects.count(), 1)

    def test_recusado_pode_ser_autorizado_depois(self):
        self.pedir(NOVO)
        self.decidir(NOVO, "recusar")
        self.decidir(NOVO, "autorizar")
        self.pedir(NOVO)
        self.assertEqual(self.destinos(), [NOVO])

    def test_remover_gestor_tira_o_papel_e_devolve_o_que_esperava(self):
        pendente = self.solicitacao()
        decidida = self.aprovada()
        rascunho = self.solicitacao(status=S.STATUS_RASCUNHO)
        self.decidir(self.chefe.email, "recusar")
        self.assertFalse(self.eh_gestor(self.chefe.email))
        for sol, esperado in (
            (pendente, S.STATUS_REJEITADO),
            (decidida, S.STATUS_APROVADO),
            (rascunho, S.STATUS_PENDENTE),
        ):
            sol.refresh_from_db()
            self.assertEqual(sol.status_gestor, esperado)

    def test_nao_aceita_financeiro_como_primeiro_aprovador(self):
        resposta, _ = self.pedir(self.financeiro.email)
        self.assertIn("segunda aprovação", " ".join(map(str, resposta.context["messages"])))
        self.assertEqual(S.objects.count(), 0)

    def test_email_fora_da_lista_nao_e_decidido(self):
        self.decidir(self.colega.email, "autorizar")
        self.assertFalse(self.eh_gestor(self.colega.email))

    def test_financeiro_troca_por_gestor_novo_e_falta_confirmar(self):
        sol = self.solicitacao()
        self.entrar(self.financeiro)
        resposta = self.client.post(
            reverse("intra:reembolso_admin_editar", args=[sol.pk]),
            {
                "versao": situacao.versao(sol.pk),
                "centro_custo": "Área",
                "tipo_despesa_0": "PASSAGENS",
                "cod_despesa_0": "1",
                "data_despesa_0": "2026-01-10",
                "descricao_0": "ônibus",
                "valor_0": "10,00",
                "nome_gestor": NOVO,
                "forma_pagamento": "PIX",
                "pix_chave": "chave",
                "pix_banco": "Banco",
                "pix_cpf": "52998224725",
            },
            follow=True,
        )
        self.assertIn("Falta confirmar", " ".join(map(str, resposta.context["messages"])))
        sol.refresh_from_db()
        self.assertEqual(sol.nome_gestor, NOVO)
        self.assertEqual(
            GestorAutorizado.objects.get(email=NOVO).situacao, GestorAutorizado.PENDENTE
        )


class MuitosPedidosTest(BaseGestores):
    """Um gestor com muitos pedidos: os primeiros avisos saem antes da resposta, e os outros depois dela."""

    def esperando(self, quantos, email=NOVO):
        for _ in range(quantos):
            self.solicitacao(nome_gestor=email)
        GestorAutorizado.objects.get_or_create(email=email)

    def conferir(self, acao, quantos, para):
        mail.outbox.clear()
        with mock.patch("intra.segundo_plano.depois") as depois:
            resposta = acao()
            tela = self.client.get(resposta.url)
        self.assertEqual([m.to for m in mail.outbox if para in m.to], [[para]] * correio.NA_TELA)
        self.assertContains(tela, f"Avisos por e-mail que ainda estão saindo: {quantos - correio.NA_TELA}.")
        for chamada in depois.call_args_list:
            chamada.args[0](*chamada.args[1:])
        self.assertEqual(len([m for m in mail.outbox if para in m.to]), quantos)

    def test_autorizar(self):
        self.esperando(7)
        self.conferir(lambda: self.decidir(NOVO, "autorizar"), 7, NOVO)

    def test_recusar(self):
        self.esperando(7)
        self.conferir(lambda: self.decidir(NOVO, "recusar"), 7, self.dono.email)

    def test_varios_emails_somam_na_mesma_resposta(self):
        outro = "mais.um@example.test"
        self.esperando(4)
        self.esperando(4, outro)
        with mock.patch("intra.segundo_plano.depois") as depois:
            self.adicionar(f"{NOVO} {outro}")
        self.assertEqual(self.destinos(), [outro] + [NOVO] * 4)
        depois.assert_called_once()

    def test_trocar_o_email_em_gestao_de_cadastros(self):
        self.esperando(7)
        GestorAutorizado.objects.update(situacao=GestorAutorizado.AUTORIZADO)
        self.entrar(self.financeiro)
        self.conferir(lambda: self.client.post(reverse("intra:gestao_cadastro_editar", args=[self.colega.pk]), {
            "editar_acesso": "1", "email": NOVO, "nome_solicitante": "Colega", "tipo_pessoa": "PF",
        }), 7, NOVO)

    def test_trocar_o_email_no_painel(self):
        self.esperando(7)
        GestorAutorizado.objects.update(situacao=GestorAutorizado.AUTORIZADO)
        self.client.force_login(User.objects.create_superuser("adm", "adm@example.test"))
        with mock.patch.object(transaction, "on_commit", lambda avisar: avisar()):  # no teste, a transação nunca termina
            self.conferir(lambda: self.client.post(f"/admin/auth/user/{self.colega.pk}/change/", {
                "username": self.colega.username, "email": NOVO, "is_active": "on",
                "date_joined_0": "01/01/2026", "date_joined_1": "00:00:00",
                "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
            }), 7, NOVO)

    def test_na_demonstracao_a_tela_nao_fala_dos_que_ainda_saem(self):
        self.esperando(7)
        with override_settings(DEMO=True), mock.patch("intra.segundo_plano.depois") as depois:
            tela = self.client.get(self.decidir(NOVO, "autorizar").url)
        depois.assert_called_once()
        self.assertContains(tela, "agora é gestor")
        self.assertNotContains(tela, "ainda estão saindo")

    def test_poucos_saem_todos_antes_da_resposta(self):
        self.esperando(correio.NA_TELA)
        with mock.patch("intra.segundo_plano.depois") as depois:
            resposta = self.decidir(NOVO, "autorizar")
        depois.assert_not_called()
        self.assertEqual(self.destinos(), [NOVO] * correio.NA_TELA)
        self.assertNotContains(self.client.get(resposta.url), "ainda estão saindo")
