"""Recuperação de senha, primeiro acesso e destino depois do login."""
import re
from unittest import mock

from django.core import mail
from django.test import override_settings
from django.urls import reverse

from .base import SENHA, BaseReembolso, User

NOVA = "outra-senha-forte-7"


class RecuperarSenhaTest(BaseReembolso):
    url = "/esqueceu-acesso/"

    def link(self, mensagem):
        achado = re.search(r"https?://[^/\s]+(/redefinir-senha/\S+)", mensagem.body)
        self.assertIsNotNone(achado, mensagem.body)
        return achado.group(1)

    def abrir_formulario(self, caminho):
        return self.client.get(caminho, follow=True)

    def test_pedir_nao_troca_a_senha_atual(self):
        self.client.post(self.url, {"email": self.dono.email})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))

    def test_link_troca_a_senha_uma_unica_vez(self):
        self.client.post(self.url, {"email": self.dono.email.upper()})
        self.assertEqual(mail.outbox[0].to, [self.dono.email])
        caminho = self.link(mail.outbox[0])
        pagina = self.abrir_formulario(caminho)
        self.assertTrue(pagina.context["validlink"])
        resposta = self.client.post(
            pagina.request["PATH_INFO"],
            {"new_password1": NOVA, "new_password2": NOVA},
        )
        self.assertRedirects(resposta, reverse("intra:login"))
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(NOVA))
        self.client.session.flush()
        self.assertFalse(self.abrir_formulario(caminho).context["validlink"])

    def test_primeiro_acesso_define_a_senha_pelo_link(self):
        self.client.post(self.url, {"email": "nova@example.test"})
        nova = User.objects.get(email="nova@example.test")
        self.assertFalse(nova.has_usable_password())
        pagina = self.abrir_formulario(self.link(mail.outbox[0]))
        self.client.post(
            pagina.request["PATH_INFO"],
            {"new_password1": NOVA, "new_password2": NOVA},
        )
        resposta = self.client.post(
            "/login/", {"email": "nova@example.test", "password": NOVA}
        )
        self.assertEqual(resposta.status_code, 302)

    def test_financeiro_nao_recebe_link(self):
        self.client.post(self.url, {"email": self.financeiro.email})
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("/redefinir-senha/", mail.outbox[0].body)
        self.financeiro.refresh_from_db()
        self.assertTrue(self.financeiro.check_password(SENHA))

    def test_conta_desativada_nao_recebe_nada(self):
        self.dono.is_active = False
        self.dono.save()
        self.client.post(self.url, {"email": self.dono.email})
        self.assertEqual(mail.outbox, [])

    def test_tela_nao_revela_quem_tem_conta(self):
        telas = set()
        for email in (self.dono.email, self.financeiro.email, "x@example.test"):
            corpo = self.client.post(self.url, {"email": email}).content.decode()
            telas.add(re.sub(r"csrfmiddlewaretoken.*?>", "", corpo))
        self.assertEqual(len(telas), 1)

    def test_correio_parado_responde_o_mesmo_a_todos(self):
        sem_campo = lambda r: re.sub(r"csrfmiddlewaretoken.*?>", "", r.content.decode())  # noqa: E731
        normal = sem_campo(self.client.post(self.url, {"email": "ninguem@example.test"}))
        with mock.patch("intra.views.acesso.send_mail", side_effect=OSError("fora do ar")):
            for email in (self.dono.email, "outra@example.test"):
                self.assertEqual(sem_campo(self.client.post(self.url, {"email": email})), normal)
        self.assertNotIn("Enviamos", normal)

    @override_settings(ALLOWED_HOSTS=["reembolsos.example.test"])
    def test_link_nao_usa_endereco_desconhecido(self):
        resposta = self.client.post(
            self.url, {"email": self.dono.email}, HTTP_HOST="site-falso.example"
        )
        self.assertEqual(resposta.status_code, 400)
        self.assertEqual(mail.outbox, [])

    @override_settings(
        CSRF_TRUSTED_ORIGINS=["https://*.example.test", "https://reembolsos.example.test"]
    )
    def test_link_usa_https_atras_do_proxy(self):
        self.client.post(self.url, {"email": self.dono.email})
        self.assertIn(
            "https://reembolsos.example.test/redefinir-senha/", mail.outbox[0].body
        )


class DestinoDepoisDoLoginTest(BaseReembolso):
    FORA = (
        "https://site-falso.example/",
        "//site-falso.example/",
        "/\\site-falso.example/",
        "javascript:alert(1)",
        "sem-barra",
    )

    def login(self, destino):
        self.client.logout()
        return self.client.post(
            "/login/?next=" + destino, {"email": self.dono.email, "password": SENHA}
        )

    def test_ignora_destino_externo(self):
        for destino in self.FORA:
            with self.subTest(destino=destino):
                self.assertEqual(self.login(destino)["Location"], "/")

    def test_respeita_destino_interno(self):
        self.assertEqual(
            self.login("/meus-reembolsos/")["Location"], "/meus-reembolsos/"
        )

    def test_completar_cadastro_ignora_destino_externo(self):
        self.entrar(self.dono)
        dados = {
            "nome_solicitante": "Dono",
            "tipo_pessoa": "PF",
            "forma_pagamento": "PIX",
            "chave_pix": "a@example.test",
            "banco_pix_select": "Nubank",
            "banco_pix": "Nubank",
            "cpf_pix": "529.982.247-25",
            "next": "https://site-falso.example/",
        }
        resposta = self.client.post("/completar-cadastro/", dados)
        self.assertEqual(resposta["Location"], "/")
