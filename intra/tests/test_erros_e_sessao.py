"""Páginas de erro, sessão que termina no meio e volta para a página certa."""
from unittest.mock import patch

from django.core.exceptions import SuspiciousOperation
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.views.defaults import bad_request, server_error

from intra.models import RegraUsuario

from .base import SENHA, S, BaseReembolso, User


class PaginasDeErroTest(BaseReembolso):
    def conferir(self, resposta, codigo, texto):
        self.assertContains(resposta, texto, status_code=codigo, html=False)
        self.assertContains(resposta, 'lang="pt-BR"', status_code=codigo)
        self.assertContains(resposta, 'href="/"', status_code=codigo)

    def test_endereco_que_nao_existe(self):
        self.conferir(self.client.get("/nao-existe/"), 404, "Página não encontrada")
        self.conferir(self.entrar(self.dono).get("/nao-existe/"), 404, "Página não encontrada")

    def test_sem_acesso_diz_o_motivo(self):
        resposta = self.entrar(self.dono).get(reverse("intra:dashboard_gestor"))
        self.conferir(resposta, 403, "Acesso restrito a Gestores Administrativos.")

    def test_erro_do_servidor_e_endereco_desconhecido_nao_usam_o_banco(self):
        pedido = RequestFactory().get("/")
        with self.assertNumQueries(0):
            self.conferir(server_error(pedido), 500, "Algo deu errado")
            self.conferir(bad_request(pedido, SuspiciousOperation()), 400, "Este endereço não está certo")

    @override_settings(ALLOWED_HOSTS=["x.test"])
    def test_dominio_desconhecido(self):
        self.conferir(self.client.get("/login/", headers={"host": "outro.test"}), 400, "Este endereço não está certo")

    def test_formulario_aberto_antes_de_entrar_de_novo(self):
        navegador = Client(enforce_csrf_checks=True)
        navegador.get("/login/")
        self.conferir(navegador.post("/login/", {"email": "a", "password": "b"}), 403, "enquanto você saiu ou entrou de novo")

    def test_envio_recusado_por_outro_motivo_diz_qual(self):
        navegador = Client(enforce_csrf_checks=True)
        self.conferir(navegador.post("/login/", {"email": "a"}), 403, "não guardou os cookies")
        navegador.get("/login/")
        resposta = navegador.post("/login/", {"email": "a"}, headers={"origin": "https://outro.test"})
        self.conferir(resposta, 403, "endereço que a plataforma não reconhece")


class SessaoTest(BaseReembolso):
    def test_diz_quem_esta_conectado(self):
        url = reverse("intra:sessao")
        self.assertIsNone(self.client.get(url).json()["pessoa"])
        resposta = self.entrar(self.dono).get(url)
        self.assertEqual(resposta.json()["pessoa"], self.dono.pk)
        self.assertIn("no-store", resposta["Cache-Control"])

    def test_quem_ainda_nao_completou_o_cadastro_tambem_recebe_a_resposta(self):
        novo = User.objects.create_user("novo", "novo@example.test", SENHA)
        self.assertEqual(self.entrar(novo).get("/").status_code, 302)
        self.assertEqual(self.client.get(reverse("intra:sessao")).json()["pessoa"], novo.pk)

    def test_quem_entrou_de_novo_envia_com_o_codigo_novo(self):
        navegador = Client(enforce_csrf_checks=True)
        navegador.force_login(self.dono)
        antigo = navegador.get("/meu-perfil/").context["csrf_token"]
        navegador.logout()
        inicio = navegador.get("/login/").context["csrf_token"]
        navegador.post("/login/", {"email": self.dono.email, "password": SENHA, "csrfmiddlewaretoken": str(inicio)})
        novo = navegador.get(reverse("intra:sessao")).json()["csrf"]
        dados = {"acao": "rascunho"}
        for codigo, status in ((str(antigo), 403), (novo, 302)):
            resposta = navegador.post(reverse("intra:reembolso"), {**dados, "csrfmiddlewaretoken": codigo})
            self.assertEqual(resposta.status_code, status)
        self.assertEqual(S.objects.filter(status=S.STATUS_RASCUNHO).count(), 1)

    def test_formulario_do_pedido_sabe_onde_conferir_e_de_quem_e(self):
        tela = self.entrar(self.dono).get(reverse("intra:reembolso"))
        self.assertContains(tela, f'data-sessao="{reverse("intra:sessao")}"')
        self.assertContains(tela, f'data-pessoa="{self.dono.pk}"')


class VoltaParaAPaginaTest(BaseReembolso):
    def voltar(self, rota, sol, origem, **dados):
        return self.entrar(self.financeiro).post(
            reverse(f"intra:{rota}", args=[sol.pk]), dados, headers={"referer": origem} if origem else {}
        )

    def test_acao_volta_para_a_pagina_e_os_filtros_de_antes(self):
        origem = "http://testserver/ultimos-reembolsos/?page=2&centro_custo=A"
        fila = "http://testserver/aprovar-reembolsos/?page=2&busca=ana"
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        for rota, dados, de in (
            ("reembolso_programar_pagamento", {}, origem),  # sem data: recusado
            ("reembolso_programar_pagamento", {"data_pagamento": "2099-01-01"}, fila),  # sem versão: recusado
            ("reembolso_enviar_docusign", {}, origem),
            ("reembolso_reenviar_docusign", {}, origem),
            ("reembolso_marcar_pago", {}, origem),
            ("reembolso_concluir", {}, origem),
        ):
            with self.subTest(rota=rota, dados=dados):
                self.assertRedirects(self.voltar(rota, sol, de, **dados), de, fetch_redirect_response=False)

    def test_acao_aceita_tambem_volta(self):
        """Uma origem que não é a página padrão de nenhuma das ações."""
        origem = "http://testserver/meus-reembolsos/?page=3"
        paga = self.aprovada(aprovado_por_gestor=self.chefe, pago=True)
        com_envelope = self.aprovada(pago=True, envelope_id_docusign="e1", status_docusign="sent")
        encerrado = self.aprovada(pago=True, envelope_id_docusign="e2", status_docusign="completed")
        aprovada = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        for rota, sol, dados, aviso in (
            ("reembolso_programar_pagamento", aprovada, {"data_pagamento": "2099-01-01"}, "agendado para 01/01/2099"),
            ("reembolso_programar_pagamento", aprovada, {"data_pagamento": "amanhã"}, "Data de pagamento inválida"),
            ("reembolso_enviar_docusign", paga, {}, None),
            ("reembolso_reenviar_docusign", encerrado, {}, "Este envelope não permite reenvio"),
            ("reembolso_reenviar_docusign", com_envelope, {}, "Reenvio ao DocuSign acionado"),
        ):
            with self.subTest(rota=rota, aviso=aviso), patch("intra.views.pagamento.reenviar_envelope_docusign"), \
                    patch("intra.pedido_assinatura.consultar_status_envelope", return_value={"status": "sent"}):
                resposta = self.voltar(rota, sol, origem, versoes=self.versoes(sol), **dados)
                self.assertRedirects(resposta, origem, fetch_redirect_response=False)
                if aviso:
                    self.assertIn(aviso, " ".join(str(m) for m in self.client.get(origem).context["messages"]))

    def test_decidir_volta_para_a_mesma_busca_e_pagina(self):
        def decidir(quem, origem, **dados):
            sol = self.solicitacao(gestor=self.chefe)
            return self.entrar(quem).post(
                reverse("intra:reembolso_decidir_lote"),
                {"ids": sol.pk, "acao": "aprovar", "versoes": self.versoes(sol), **dados}, headers={"referer": origem},
            )["Location"]

        fila = "/aprovar-reembolsos/"
        self.assertEqual(decidir(self.chefe, f"http://testserver{fila}?busca=ana&page=2"), f"{fila}?busca=ana&page=2")
        self.assertEqual(decidir(self.chefe, "http://testserver/dashboard/?busca=ana"), fila)
        self.assertEqual(decidir(self.chefe, ""), fila)
        RegraUsuario.objects.create(user=self.financeiro, role=RegraUsuario.ROLE_GESTOR)
        self.assertEqual(
            decidir(self.financeiro, f"http://testserver{fila}?como=financeiro&page=2", como="gestor"),
            f"{fila}?como=gestor&page=2",
        )

    def test_origem_de_fora_nao_vale(self):
        sol = self.aprovada()
        for origem in ("", "https://outro.test/ultimos-reembolsos/", "javascript:alert(1)"):
            with self.subTest(origem):
                resposta = self.voltar("reembolso_enviar_docusign", sol, origem)
                self.assertRedirects(resposta, "/ultimos-reembolsos/", fetch_redirect_response=False)
                resposta = self.voltar("reembolso_programar_pagamento", sol, origem)
                self.assertRedirects(resposta, "/aprovar-reembolsos/", fetch_redirect_response=False)
