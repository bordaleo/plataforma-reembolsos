"""A conta ou a sessão acaba enquanto a pessoa salva: volta ao login com um aviso, sem erro do sistema."""
from unittest.mock import patch

from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.urls import reverse

from .base import BaseReembolso, User


class ContaSomeNoMeioTest(BaseReembolso):
    def abrir(self, no_meio, erro=None):
        def tela(*args, **kwargs):
            no_meio()
            if erro:
                raise erro
            return []

        self.entrar(self.colega)
        with patch("intra.assinaturas.pendentes_de", tela):
            return self.client.get(reverse("intra:home"), follow=True)

    def test_erro_de_quem_perdeu_a_conta_vira_aviso_no_login(self):
        apagar = User.objects.filter(pk=self.colega.pk)
        for erro in (IntegrityError("FK"), User.DoesNotExist(), PermissionDenied()):
            for sair in (lambda: apagar.update(is_active=False), lambda: apagar.delete()):
                with self.subTest(type(erro).__name__):
                    resposta = self.abrir(sair, erro)
                    self.assertEqual(resposta.redirect_chain, [("/login/", 302)])
                    self.assertContains(resposta, "não está mais ativa")
                    self.assertNotIn("_auth_user_id", self.client.session)
                    apagar.update(is_active=True)
                    if not apagar.exists():
                        self.colega = self.pessoa("colega")
                        apagar = User.objects.filter(pk=self.colega.pk)

    def test_erro_de_quem_continua_ativo_nao_e_escondido(self):
        with self.assertRaises(IntegrityError):
            self.abrir(lambda: None, IntegrityError("outro defeito"))

    def test_sessao_encerrada_noutra_aba_durante_o_salvamento(self):
        from django.contrib import messages
        from django.shortcuts import redirect

        from intra.views import acesso

        desenhar = acesso.render

        def salvar(request, pagina, *args):
            if pagina != "intra/home.html":
                return desenhar(request, pagina, *args)
            request.session["algo"] = 1
            Session.objects.all().delete()
            messages.success(request, "Gravado.")
            return redirect("intra:home")

        self.entrar(self.colega)
        with patch("intra.views.acesso.render", salvar):
            resposta = self.client.get(reverse("intra:home"), follow=True)
        self.assertEqual(resposta.redirect_chain, [("/login/", 302)])
        self.assertContains(resposta, "Sua sessão terminou enquanto a tela salvava")
