"""Quem pode abrir os dados de uma solicitação (PDF, comprovantes e detalhe)."""
from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from .base import S, BaseReembolso

ROTAS = ("reembolso_pdf", "reembolso_anexos_json", "reembolso_detalhe_gestor_json")


class AcessoASolicitacaoTest(BaseReembolso):
    def conferir(self, user, sol, esperado):
        self.entrar(user)
        for rota in ROTAS:
            with self.subTest(rota=rota, usuario=user.username):
                resposta = self.client.get(reverse(f"intra:{rota}", args=[sol.pk]))
                self.assertEqual(resposta.status_code, esperado)

    def test_solicitante_ve_a_propria(self):
        self.conferir(self.dono, self.solicitacao(), 200)

    def test_gestor_indicado_ve(self):
        self.conferir(self.chefe, self.solicitacao(), 200)

    def test_financeiro_ve_todas(self):
        self.conferir(self.financeiro, self.solicitacao(), 200)

    def test_quem_acumula_gestor_e_financeiro_ve_todas(self):
        self.financeiro.regras_usuario.create(role="gestor")
        self.conferir(self.financeiro, self.solicitacao(), 200)

    def test_quem_ja_decidiu_continua_vendo(self):
        sol = self.solicitacao(
            nome_gestor="gestora.antiga@example.test",
            status_gestor=S.STATUS_APROVADO,
            aprovado_por_gestor=self.chefe,
        )
        self.conferir(self.chefe, sol, 200)

    def test_outro_gestor_nao_ve(self):
        self.conferir(self.outro_gestor, self.solicitacao(), 403)

    def test_outro_gestor_nao_ve_solicitacao_sem_gestor(self):
        self.conferir(self.outro_gestor, self.solicitacao(nome_gestor=None), 403)
        self.conferir(self.outro_gestor, self.solicitacao(nome_gestor=""), 403)

    def test_colega_sem_papel_nao_ve(self):
        self.conferir(self.colega, self.solicitacao(), 403)

    def test_indicado_sem_papel_de_gestor_nao_ve(self):
        self.conferir(self.colega, self.solicitacao(nome_gestor=self.colega.email), 403)

    def test_visitante_vai_para_o_login(self):
        sol = self.solicitacao()
        for rota in ROTAS:
            resposta = self.client.get(reverse(f"intra:{rota}", args=[sol.pk]))
            self.assertRedirects(
                resposta,
                f"{reverse('intra:login')}?next={reverse(f'intra:{rota}', args=[sol.pk])}",
            )

    def test_so_o_financeiro_ve_a_data_programada(self):
        sol = self.aprovada(data_pagamento_programada=date(2030, 1, 15))
        url = reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])
        for user, esperado in ((self.financeiro, "15/01/2030"), (self.chefe, None)):
            dados = self.entrar(user).get(url).json()
            self.assertEqual(dados["data_pagamento_programada"], esperado)
        sol.status = S.STATUS_PAGAMENTO_AGENDADO
        sol.save()
        for user, esperado in ((self.financeiro, "para 15/01/2030"), (self.chefe, "")):
            self.assertEqual(self.entrar(user).get(url).json()["caminho"][3]["quando"], esperado)

    def test_rascunho_so_aparece_para_quem_escreveu(self):
        sol = self.solicitacao(status=S.STATUS_RASCUNHO)
        url = reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])
        self.assertEqual(self.entrar(self.chefe).get(url).status_code, 403)
        self.assertEqual(self.entrar(self.dono).get(url).status_code, 200)


class EnderecosPermitidosTest(SimpleTestCase):
    def hosts(self, **ambiente):
        return self.configuracao("*s.ALLOWED_HOSTS", **ambiente)

    def configuracao(self, valor, **ambiente):
        import os
        import subprocess
        import sys

        limpo = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("DJANGO_", "RENDER_"))
        }
        return subprocess.run(
            [sys.executable, "-c", f"from base import settings as s; print({valor})"],
            env={**limpo, "DJANGO_DEBUG": "True", **ambiente},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()

    def test_nunca_aceita_qualquer_endereco(self):
        local = ["localhost", "127.0.0.1", "[::1]"]
        self.assertEqual(self.hosts(), local)
        self.assertEqual(
            self.hosts(
                DJANGO_CSRF_TRUSTED_ORIGINS="https://a.example.test:8443, https://*.b.test",
                RENDER_EXTERNAL_HOSTNAME="app.onrender.com",
            ),
            local + ["a.example.test", ".b.test", "app.onrender.com"],
        )
        self.assertEqual(self.hosts(DJANGO_ALLOWED_HOSTS="x.test"), ["x.test"])

    def test_formulario_e_aceito_nos_enderecos_do_sistema(self):
        def origens(**ambiente):
            return self.configuracao("*s.CSRF_TRUSTED_ORIGINS", **ambiente)

        self.assertEqual(origens(), [])
        self.assertEqual(
            origens(DJANGO_ALLOWED_HOSTS="x.test, .y.test,*", RENDER_EXTERNAL_HOSTNAME="app.onrender.com"),
            ["https://x.test", "https://*.y.test", "https://app.onrender.com"],
        )
        self.assertEqual(
            origens(DJANGO_CSRF_TRUSTED_ORIGINS="https://a.test", DJANGO_ALLOWED_HOSTS="x.test"), ["https://a.test"]
        )

    def test_pasta_dos_arquivos(self):
        import os
        import subprocess

        fora = os.path.abspath(os.sep + "arquivos")
        self.assertEqual(self.configuracao("s.MEDIA_ROOT", ARQUIVOS_PASTA=f" {fora} "), [fora])
        self.assertTrue(self.configuracao("s.MEDIA_ROOT", ARQUIVOS_PASTA="")[0].endswith("media"))
        with self.assertRaises(subprocess.CalledProcessError):
            self.configuracao("s.MEDIA_ROOT", ARQUIVOS_PASTA="arquivos")

    def test_porta_do_email_vazia_usa_a_padrao(self):
        self.assertEqual(self.configuracao("s.EMAIL_PORT", EMAIL_PORT=" "), ["587"])
        self.assertEqual(self.configuracao("s.EMAIL_PORT", EMAIL_PORT="2525"), ["2525"])
