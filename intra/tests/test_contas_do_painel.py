"""Quem troca senha e e-mail de quem, o registro da troca e o aviso à dona da conta."""
import re
import threading
import time
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.admin import site
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.db import IntegrityError, OperationalError, connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from intra import admin, privacidade
from intra.models import MudancaAcesso, MudancaRegra, PerfilSolicitante, RegraUsuario, SolicitacaoReembolso

from .base import SENHA, BaseReembolso

User = get_user_model()
NOVA = "outra-senha-longa-7"


class ContasDoPainelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = self.pessoa("raiz")
        User.objects.filter(pk=self.raiz.pk).update(is_superuser=True, username="raiz")
        self.equipe = self.pessoa("equipe")
        User.objects.filter(pk=self.equipe.pk).update(is_staff=True)
        self.outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.entrar(self.financeiro)

    def mandar(self, pessoa, **dados):
        return self.client.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), dados)

    def trocar_senha(self, pessoa):
        return self.mandar(pessoa, alterar_senha="1", nova_senha=NOVA, confirmar_senha=NOVA)

    def dados_de_acesso(self, pessoa, **dados):
        return self.mandar(pessoa, editar_acesso="1", tipo_pessoa="PF", nome_solicitante="Nome Novo", **dados)

    def entrada(self, pessoa):
        conta = User.objects.get(pk=pessoa.pk)
        return conta.username, conta.email, conta.check_password(SENHA)

    def test_conta_do_painel_mantem_senha_e_email(self):
        for pessoa in (self.raiz, self.equipe, self.outra):
            with self.subTest(pessoa.email):
                antes = self.entrada(pessoa)
                self.trocar_senha(pessoa)
                self.dados_de_acesso(pessoa, email="novo@example.test")
                self.assertEqual(self.entrada(pessoa), antes)
                self.assertTrue(antes[2])
                pessoa.perfil_solicitante.refresh_from_db()
                self.assertNotEqual(pessoa.perfil_solicitante.nome_solicitante, "Nome Novo")
                tela = self.client.get(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]))
                self.assertNotContains(tela, 'name="alterar_senha"')
                self.assertContains(tela, "a senha não pode ser trocada por aqui")

    def test_nome_da_conta_do_painel_ainda_muda(self):
        """O campo de e-mail fica desligado na tela, e o navegador não o envia."""
        User.objects.filter(pk=self.equipe.pk).update(email="")
        for pessoa in (self.raiz, self.equipe, self.outra):
            with self.subTest(pessoa.username):
                antes = self.entrada(pessoa)
                self.assertEqual(self.dados_de_acesso(pessoa).status_code, 302)
                pessoa.perfil_solicitante.refresh_from_db()
                self.assertEqual(pessoa.perfil_solicitante.nome_solicitante, "Nome Novo")
                self.assertEqual(self.entrada(pessoa), antes)

    def test_solicitante_e_gestor_seguem_na_tela(self):
        for pessoa in (self.dono, self.chefe):
            with self.subTest(pessoa.email):
                self.entrar(self.financeiro)
                self.assertEqual(self.dados_de_acesso(pessoa, email=f"novo-{pessoa.pk}@example.test").status_code, 302)
                self.trocar_senha(pessoa)
                conta = User.objects.get(pk=pessoa.pk)
                self.assertEqual(conta.email, f"novo-{pessoa.pk}@example.test")
                self.assertTrue(conta.check_password(NOVA))

    def test_a_propria_conta_pede_a_senha_atual(self):
        """Quem achar a sessão aberta não leva a conta."""
        url = reverse("intra:gestao_cadastro_editar", args=[self.financeiro.pk])
        tela = self.client.get(url)
        self.assertNotContains(tela, 'name="alterar_senha"')
        self.assertContains(tela, 'name="senha_atual"')
        self.assertNotContains(self.client.get(url.replace(str(self.financeiro.pk), str(self.dono.pk))), 'name="senha_atual"')
        self.trocar_senha(self.financeiro)
        for senha in ("", "errada"):
            self.assertContains(self.dados_de_acesso(self.financeiro, email="novo@example.test", senha_atual=senha), "Senha incorreta.")
        self.assertEqual(self.entrada(self.financeiro), (self.financeiro.username, self.financeiro.email, True))
        # Nome e tipo não dão acesso a ninguém: seguem sem senha.
        self.assertEqual(self.dados_de_acesso(self.financeiro, email=self.financeiro.email.upper()).status_code, 302)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(self.dados_de_acesso(self.financeiro, email="novo@example.test", senha_atual=SENHA).status_code, 302)
        self.assertEqual(self.entrada(self.financeiro)[1], "novo@example.test")
        self.assertEqual((MudancaAcesso.objects.get().o_que, mail.outbox[0].to), (MudancaAcesso.EMAIL, [self.financeiro.email]))

    def test_erros_na_senha_atual_param_no_limite_do_login(self):
        for _ in range(10):
            self.dados_de_acesso(self.financeiro, email="novo@example.test", senha_atual="errada")
        resposta = self.dados_de_acesso(self.financeiro, email="novo@example.test", senha_atual=SENHA)
        self.assertContains(resposta, "Muitas tentativas")
        self.assertEqual(self.entrada(self.financeiro)[1], self.financeiro.email)

    def test_quem_vira_do_financeiro_passa_a_ser_protegido(self):
        RegraUsuario.objects.create(user=self.chefe, role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.trocar_senha(self.chefe)
        self.assertTrue(User.objects.get(pk=self.chefe.pk).check_password(SENHA))

    def test_troca_fica_registrada_sem_a_senha_e_a_pessoa_e_avisada(self):
        for pessoa in (self.dono, self.chefe):
            with self.subTest(pessoa.email):
                mail.outbox.clear()
                self.trocar_senha(pessoa)
                troca = MudancaAcesso.objects.get(pessoa=pessoa)
                self.assertEqual((troca.quem, troca.o_que), (self.financeiro, MudancaAcesso.SENHA))
                self.assertLess(timezone.now() - troca.criado_em, timedelta(minutes=1))
                self.assertEqual([m.to for m in mail.outbox], [[pessoa.email]])
                self.assertIn("trocou a senha da sua conta", mail.outbox[0].body)
                self.assertNotIn(NOVA, mail.outbox[0].subject + mail.outbox[0].body)
                tela = self.client.get(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]))
                self.assertContains(tela, "Trocas nesta conta")
                self.assertNotContains(tela, NOVA)

    def test_troca_de_email_avisa_o_endereco_antigo(self):
        antigo = self.dono.email
        self.dados_de_acesso(self.dono, email="novo@example.test")
        self.assertEqual(MudancaAcesso.objects.get().o_que, MudancaAcesso.EMAIL)
        self.assertEqual(mail.outbox[0].to, [antigo])
        self.assertIn("novo@example.test", mail.outbox[0].body)

    def test_sem_troca_nao_ha_registro_nem_aviso(self):
        self.dados_de_acesso(self.dono, email=self.dono.email.upper())
        self.mandar(self.dono, alterar_senha="1", nova_senha=NOVA, confirmar_senha="diferente")
        self.trocar_senha(self.outra)
        self.trocar_senha(self.financeiro)
        self.assertFalse(MudancaAcesso.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_email_que_falha_nao_desfaz_a_troca(self):
        with patch("intra.emails.send_mail", side_effect=OSError("sem rede")), self.assertLogs("intra.emails", "ERROR"):
            resposta = self.client.post(
                reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]),
                {"alterar_senha": "1", "nova_senha": NOVA, "confirmar_senha": NOVA}, follow=True,
            )
        self.assertContains(resposta, "O aviso por e-mail não saiu")
        self.assertTrue(User.objects.get(pk=self.dono.pk).check_password(NOVA))
        self.assertTrue(MudancaAcesso.objects.filter(pessoa=self.dono).exists())

    def test_senha_trocada_encerra_as_sessoes_da_pessoa(self):
        dela = Client()
        dela.force_login(self.dono)
        self.assertEqual(dela.get(reverse("intra:meu_perfil")).status_code, 200)
        self.trocar_senha(self.dono)
        self.assertRedirects(
            dela.get(reverse("intra:meu_perfil")), f"{reverse('intra:login')}?next={reverse('intra:meu_perfil')}"
        )
        self.assertEqual(self.client.get(reverse("intra:gestao_cadastros")).status_code, 200)

    def test_troca_vale_para_a_conta_como_esta_na_hora_de_gravar(self):
        """O painel pode ter mudado a conta depois que a tela foi lida."""
        from intra import cadastro

        travar = cadastro.travar
        casos = ({"is_staff": True, "is_superuser": True}, {"is_active": False})
        for mudanca in casos:
            with self.subTest(mudanca):
                def no_meio(*pks, mudanca=mudanca):
                    User.objects.filter(pk=pks[0]).update(**mudanca)
                    return travar(*pks)

                with patch.object(cadastro, "travar", no_meio):
                    self.trocar_senha(self.dono)
                    self.dados_de_acesso(self.dono, email="novo@example.test")
                conta = User.objects.get(pk=self.dono.pk)
                for campo, valor in mudanca.items():
                    self.assertEqual(getattr(conta, campo), valor)
                self.assertEqual(conta.check_password(SENHA), "is_staff" in mudanca)
                User.objects.filter(pk=self.dono.pk).update(is_staff=False, is_superuser=False)

    def test_conta_e_travada_antes_da_conferencia(self):
        if not connection.features.has_select_for_update:
            self.skipTest("O SQLite não trava linhas.")
        with CaptureQueriesContext(connection) as consultas:
            self.trocar_senha(self.dono)
        self.assertTrue(any("FOR NO KEY UPDATE" in c["sql"] and "auth_user" in c["sql"] for c in consultas))

    def test_email_igual_ao_usuario_de_outra_conta_e_recusado(self):
        User.objects.filter(pk=self.raiz.pk).update(username="raiz@example.org", email="")
        resposta = self.dados_de_acesso(self.dono, email="raiz@example.org")
        self.assertContains(resposta, "Já existe um usuário com este e-mail.")

    def test_registro_sai_no_prazo_ou_com_a_conta(self):
        def limpar(*args):
            saida = StringIO()
            call_command("limpar_dados", *args, stdout=saida)
            return saida.getvalue()

        velha = MudancaAcesso.objects.create(pessoa=self.dono, quem=self.financeiro, o_que="SENHA")
        MudancaAcesso.objects.filter(pk=velha.pk).update(criado_em=timezone.now() - timedelta(days=4000))
        fechada = self.pessoa("fechada")
        User.objects.filter(pk=fechada.pk).update(is_active=False, username=f"excluido-{fechada.pk}")
        MudancaAcesso.objects.create(pessoa=fechada, quem=self.financeiro, o_que="SENHA")
        nova = MudancaAcesso.objects.create(pessoa=self.dono, quem=self.financeiro, o_que="EMAIL")
        for args in ((), ("--confirmar",)):
            self.assertIn(" 2 registro(s)", limpar(*args))
        self.assertEqual(list(MudancaAcesso.objects.all()), [nova])

    def test_todas_as_listas_do_painel_abrem(self):
        MudancaRegra.objects.create(quem=self.financeiro, quem_nome="Financeiro", descricao="km: de 1 para 2")
        User.objects.filter(pk=self.raiz.pk).update(is_staff=True)
        self.client.force_login(User.objects.get(pk=self.raiz.pk))
        for modelo in site._registry:
            with self.subTest(modelo._meta.label):
                lista = reverse(f"admin:{modelo._meta.app_label}_{modelo._meta.model_name}_changelist")
                self.assertEqual(self.client.get(lista, {"q": "a"}).status_code, 200)
                self.assertEqual(self.client.get(lista).status_code, 200)

    def test_painel_so_consulta_o_registro(self):
        User.objects.filter(pk=self.raiz.pk).update(is_staff=True)
        troca = MudancaAcesso.objects.create(pessoa=self.dono, quem=self.financeiro, o_que="SENHA")
        self.client.force_login(User.objects.get(pk=self.raiz.pk))
        self.assertContains(self.client.get(reverse("admin:intra_mudancaacesso_changelist")), "Senha")
        self.assertEqual(self.client.get(reverse("admin:intra_mudancaacesso_add")).status_code, 403)
        self.client.post(reverse("admin:intra_mudancaacesso_delete", args=[troca.pk]), {"post": "yes"})
        self.assertTrue(MudancaAcesso.objects.filter(pk=troca.pk).exists())

    def test_editar_o_nome_nao_mexe_nos_dados_de_pagamento(self):
        """A chave muda depois que a tela foi lida e antes de o nome ser gravado."""
        from intra.forms import EditarDadosAcessoForm

        limpar = EditarDadosAcessoForm.clean_nome_solicitante

        def no_meio(form):
            outro = PerfilSolicitante.objects.get(pk=form.instance.pk)
            outro.chave_pix = "chave-nova"
            outro.save()
            return limpar(form)

        def pela_propria_pessoa():
            self.entrar(self.dono)
            self.client.post(
                reverse("intra:meu_perfil"),
                {"editar_acesso": "1", "tipo_pessoa": "PF", "nome_solicitante": "Nome Novo"},
            )

        for editar in (lambda: self.dados_de_acesso(self.dono, email=self.dono.email), pela_propria_pessoa):
            PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Antes", chave_pix="velha")
            with patch.object(EditarDadosAcessoForm, "clean_nome_solicitante", no_meio):
                editar()
            perfil = PerfilSolicitante.objects.get(user=self.dono)
            self.assertEqual((perfil.nome_solicitante, perfil.chave_pix), ("Nome Novo", "chave-nova"))

    def test_trocar_a_propria_senha_nao_regrava_o_resto_da_conta(self):
        from intra.forms import TrocarSenhaForm

        validar = TrocarSenhaForm.is_valid

        def no_meio(form):
            User.objects.filter(pk=self.dono.pk).update(email="novo@example.test")
            return validar(form)

        self.entrar(self.dono)
        with patch.object(TrocarSenhaForm, "is_valid", no_meio):
            self.client.post(
                reverse("intra:meu_perfil"),
                {"trocar_senha": "1", "senha_atual": SENHA, "nova_senha": NOVA, "confirmar_senha": NOVA},
            )
        conta = User.objects.get(pk=self.dono.pk)
        self.assertEqual((conta.email, conta.check_password(NOVA)), ("novo@example.test", True))

    def test_recusa_mostra_o_que_esta_gravado_e_repete_o_digitado(self):
        resposta = self.dados_de_acesso(self.dono, email=self.chefe.email)
        nome = PerfilSolicitante.objects.get(user=self.dono).nome_solicitante
        self.assertContains(resposta, f'<h1 class="page-title">{nome}</h1>', html=True)
        self.assertContains(resposta, 'value="Nome Novo"')
        longo = "@".join(("a" * 60, ".".join(["b" * 60] * 4) + ".test"))
        self.assertContains(self.dados_de_acesso(self.dono, email=longo), "O e-mail é longo demais.")

    def test_aviso_diz_de_quem_veio_numa_linha_so(self):
        PerfilSolicitante.objects.filter(user=self.financeiro).update(nome_solicitante="Suporte\n\nClique aqui")
        self.trocar_senha(self.dono)
        self.assertIn(f"Suporte Clique aqui ({self.financeiro.email}), do financeiro", mail.outbox[0].body)
        User.objects.filter(pk=self.financeiro.pk).update(email="")
        self.trocar_senha(self.chefe)
        self.assertIn(f"({self.financeiro.username}), do financeiro", mail.outbox[1].body)

    @override_settings(DEMO=True)
    def test_demonstracao_nao_diz_que_avisou(self):
        resposta = self.client.post(
            reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]),
            {"editar_pagamento": "1", "forma_pagamento": "PIX", "chave_pix": "nova@example.test",
             "banco_pix_select": "Nubank", "banco_pix": "Nubank", "cpf_pix": "529.982.247-25"}, follow=True,
        )
        self.assertContains(resposta, "o aviso por e-mail não é enviado")
        self.assertEqual(MudancaAcesso.objects.get().o_que, MudancaAcesso.PAGAMENTO)

    @override_settings(DEMO=True)
    def test_na_demonstracao_senha_e_email_nao_mudam(self):
        for pessoa in (self.dono, self.chefe, self.financeiro):
            with self.subTest(pessoa.username):
                antes, url = self.entrada(pessoa), reverse("intra:gestao_cadastro_editar", args=[pessoa.pk])
                self.trocar_senha(pessoa)
                self.dados_de_acesso(pessoa, email="novo@example.test", senha_atual=SENHA)
                self.assertEqual(self.entrada(pessoa), antes)
                self.assertEqual(self.dados_de_acesso(pessoa).status_code, 302)  # o nome continua mudando
                pessoa.perfil_solicitante.refresh_from_db()
                self.assertEqual(pessoa.perfil_solicitante.nome_solicitante, "Nome Novo")
                tela = self.client.get(url)
                self.assertContains(tela, "Na demonstração, o e-mail não muda")
                self.assertContains(tela, "Na demonstração, a senha não muda")
                for campo in ("alterar_senha", "senha_atual"):
                    self.assertNotContains(tela, f'name="{campo}"')
        self.assertFalse(MudancaAcesso.objects.exists())

    def test_senha_em_meu_perfil_so_nao_muda_na_demonstracao(self):
        url = reverse("intra:meu_perfil")
        dados = {"trocar_senha": "1", "senha_atual": SENHA, "nova_senha": NOVA, "confirmar_senha": NOVA}
        self.entrar(self.dono)
        with override_settings(DEMO=True):
            self.assertNotContains(self.client.get(url), 'name="trocar_senha"')
            self.assertContains(self.client.post(url, dados, follow=True), "Na demonstração, a senha não muda")
            self.assertTrue(self.entrada(self.dono)[2])
        self.assertContains(self.client.get(url), 'name="trocar_senha"')
        self.client.post(url, dados)
        self.assertFalse(self.entrada(self.dono)[2])

    def test_lista_de_trocas_diz_quando_ha_mais(self):
        MudancaAcesso.objects.bulk_create(
            MudancaAcesso(pessoa=self.dono, quem=self.financeiro, o_que="SENHA") for _ in range(23)
        )
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        self.assertContains(self.client.get(url), "Ver todas (23)")
        todas = self.client.get(url + "?trocas=todas")
        self.assertNotContains(todas, "Ver todas (23)")
        self.assertContains(todas, ": Senha, por", count=23)

    def test_quem_deixou_de_ser_do_financeiro_nao_conclui_a_troca(self):
        """O papel sai enquanto o pedido espera a trava da conta."""
        from intra import cadastro

        travar = cadastro.travar

        def sem_papel():
            self.financeiro.regras_usuario.all().delete()

        def desativado():
            User.objects.filter(pk=self.financeiro.pk).update(is_active=False)

        for sair in (sem_papel, desativado):
            def no_meio(*pks, sair=sair):
                sair()
                return travar(*pks)

            for trocar in (self.trocar_senha, lambda p: self.dados_de_acesso(p, email="novo@example.test")):
                with self.subTest(sair.__name__), patch.object(cadastro, "travar", no_meio):
                    trocar(self.dono)
                    self.assertEqual(self.entrada(self.dono), (self.dono.username, self.dono.email, True))
                    self.assertFalse(MudancaAcesso.objects.exists())
                User.objects.filter(pk=self.financeiro.pk).update(is_active=True)
                self.financeiro.regras_usuario.get_or_create(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
                self.entrar(self.financeiro)

    def test_pessoa_excluida_durante_a_troca_vira_aviso(self):
        from intra.views import cadastros

        for n, trocar in enumerate((self.trocar_senha, lambda p: self.dados_de_acesso(p, email="novo@example.test"))):
            with self.subTest(n):
                pessoa = self.pessoa(f"some{n}")
                self.solicitacao(user=pessoa, pago=True, concluido=True, status="CONCLUIDO")  # a conta fica, sem os dados
                conferir, feitas = cadastros.pode_mudar_entrada, []

                def no_meio(quem, conta):
                    if not feitas:  # noqa: B023
                        feitas.append(privacidade.excluir(pessoa, self.outra))  # noqa: B023
                    return conferir(quem, conta)  # noqa: B023

                with patch.object(cadastros, "pode_mudar_entrada", no_meio):
                    self.assertEqual(trocar(pessoa).status_code, 302)
                conta = User.objects.get(pk=pessoa.pk)
                self.assertEqual((conta.email, conta.has_usable_password()), ("", False))
                self.assertFalse(MudancaAcesso.objects.filter(pessoa=pessoa).exists())

    def test_mesmo_email_para_duas_contas_ao_mesmo_tempo(self):
        with patch("intra.views.cadastros._editar_acesso", side_effect=IntegrityError):
            resposta = self.client.post(
                reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {"editar_acesso": "1"}, follow=True
            )
        self.assertContains(resposta, "Já existe um usuário com este e-mail.")

    def test_senha_pelo_link_nao_reativa_a_conta(self):
        from intra.views.acesso import RedefinirSenhaConfirmView

        self.client.logout()
        self.client.post(reverse("intra:esqueceu_acesso"), {"email": self.dono.email})
        link = re.search(r"https?://[^/]+(/\S+)", mail.outbox[0].body)[1]
        formulario = self.client.get(link, follow=True).request["PATH_INFO"]
        ler = RedefinirSenhaConfirmView.get_user

        def desativada_em_seguida(tela, uid):
            pessoa = ler(tela, uid)
            User.objects.filter(pk=self.dono.pk).update(is_active=False)
            return pessoa

        with patch.object(RedefinirSenhaConfirmView, "get_user", desativada_em_seguida):
            self.client.post(formulario, {"new_password1": NOVA, "new_password2": NOVA})
        conta = User.objects.get(pk=self.dono.pk)
        self.assertEqual((conta.is_active, conta.check_password(NOVA)), (False, True))


@skipUnlessDBFeature("has_select_for_update")
class PainelAoMesmoTempoTest(TransactionTestCase):
    """Duas conexões: o painel espera a troca do financeiro e não a desfaz."""

    pessoa = BaseReembolso.pessoa

    def setUp(self):
        self.dono = self.pessoa("dono")
        self.financeiro = self.pessoa("fin", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)

    def durante_a_troca(self, url, dados):
        """Manda o pedido ao painel com a conta travada pela troca, e só depois a conclui."""
        from intra.views import cadastros

        ainda, respostas = cadastros._ainda_financeiro, []
        painel = Client()
        painel.force_login(self.raiz)

        def mandar():
            try:
                respostas.append(painel.post(url, dados).status_code)
            finally:
                connections.close_all()

        linha = threading.Thread(target=mandar)

        def no_meio(request):
            linha.start()
            linha.join(1)
            self.assertTrue(linha.is_alive(), "O painel não esperou.")
            return ainda(request)

        financeiro = Client()
        financeiro.force_login(self.financeiro)
        with patch.object(cadastros, "_ainda_financeiro", no_meio):
            financeiro.post(
                reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]),
                {"alterar_senha": "1", "nova_senha": NOVA, "confirmar_senha": NOVA},
            )
        linha.join(20)
        self.assertEqual(respostas, [302])

    def test_dois_administradores_salvam_a_conta_um_do_outro(self):
        from intra.admin import UserAdminComRegras

        outra = User.objects.create_superuser("raiz2", "raiz2@example.test", SENHA)
        ler, juntos, respostas = UserAdminComRegras.get_object, threading.Barrier(2, timeout=10), []

        def ao_mesmo_tempo(*args, **kwargs):
            juntos.wait()
            conta = ler(*args, **kwargs)
            time.sleep(0.5)  # com as contas seguras, o outro já chegou
            return conta

        def entrar(quem):
            # Antes das duas linhas: a entrada grava na conta, que a outra pode já ter travado.
            cliente = Client(raise_request_exception=False)
            cliente.force_login(quem)
            return cliente

        def salvar(cliente, conta):
            try:
                respostas.append(cliente.post(reverse("admin:auth_user_change", args=[conta.pk]), {
                    "username": conta.username, "email": conta.email, "first_name": "Salva", "is_active": "on",
                    "is_staff": "on", "is_superuser": "on", "date_joined_0": "2026-01-01", "date_joined_1": "10:00:00",
                    "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
                }).status_code)
            finally:
                connections.close_all()

        with patch.object(UserAdminComRegras, "get_object", ao_mesmo_tempo):
            pares = ((entrar(self.raiz), outra), (entrar(outra), self.raiz))
            linhas = [threading.Thread(target=salvar, args=par) for par in pares]
            for linha in linhas:
                linha.start()
            for linha in linhas:
                linha.join(20)
        self.assertEqual(respostas, [302, 302])
        self.assertEqual(User.objects.filter(first_name="Salva").count(), 2)

    def test_dois_administradores_apagam_a_conta_um_do_outro(self):
        """Uma das duas sai, e quem perdeu a conta não vê erro do sistema."""
        for em_lote in (False, True):
            with self.subTest(em_lote=em_lote):
                User.objects.filter(is_superuser=True).delete()
                um, dois = (User.objects.create_superuser(f"adm{n}", f"adm{n}@example.test", SENHA) for n in (1, 2))
                juntos, respostas = threading.Barrier(2, timeout=10), []

                def apagar(cliente, conta):
                    try:
                        juntos.wait()
                        if em_lote:
                            resposta = cliente.post(reverse("admin:auth_user_changelist"), {
                                "action": "delete_selected", "_selected_action": [conta.pk], "post": "yes"})
                        else:
                            resposta = cliente.post(reverse("admin:auth_user_delete", args=[conta.pk]), {"post": "yes"})
                        respostas.append(resposta.status_code)
                    finally:
                        connections.close_all()

                linhas = []
                for quem, conta in ((um, dois), (dois, um)):
                    cliente = Client(raise_request_exception=False)
                    cliente.force_login(quem)
                    linhas.append(threading.Thread(target=apagar, args=(cliente, conta)))
                certo = admin._segurar_para_apagar

                def demorado(quem, pks):
                    contas = certo(quem, pks)
                    time.sleep(0.5)  # com a conta segura, o outro já chegou
                    return contas

                with patch.object(admin, "_segurar_para_apagar", demorado):
                    for linha in linhas:
                        linha.start()
                    for linha in linhas:
                        linha.join(20)
                self.assertEqual(respostas, [302, 302])
                self.assertEqual(User.objects.filter(is_superuser=True).count(), 1)
                perdeu = um if dois.pk in User.objects.values_list("pk", flat=True) else dois
                with self.assertRaises(PermissionDenied), transaction.atomic():
                    certo(perdeu, [um.pk, dois.pk])

    def test_salvar_a_conta_de_quem_apaga_a_minha(self):
        """Quem salva a conta do outro e quem apaga a de quem salva não ficam se esperando."""
        from intra import cadastro, pessoas

        certo = pessoas.travar_contas
        for tela in ("painel", "regra", "plataforma"):
            with self.subTest(tela):
                um, dois = (User.objects.create_superuser(f"{tela}{n}", f"{tela}{n}@example.test", SENHA) for n in (1, 2))
                apagadas, salvo = [um.pk], dois
                if tela == "plataforma":
                    um, salvo = self.pessoa("fin3", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO), self.pessoa("alvo")
                    apagadas = [um.pk, salvo.pk]
                segura, respostas = threading.Event(), {}

                def salvar(cliente):
                    try:
                        respostas["salva"] = cliente.post(*{
                            "painel": (reverse("admin:auth_user_change", args=[salvo.pk]), {
                                "username": salvo.username, "email": salvo.email, "is_active": "on", "is_staff": "on",
                                "is_superuser": "on", "date_joined_0": "2026-01-01", "date_joined_1": "10:00:00",
                                "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0"}),
                            "regra": (reverse("admin:intra_regrausuario_add"), {
                                "user": salvo.pk, "role": RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO}),
                            "plataforma": (reverse("intra:gestao_cadastro_editar", args=[salvo.pk]), {
                                "alterar_senha": "1", "nova_senha": NOVA, "confirmar_senha": NOVA}),
                        }[tela]).status_code
                    finally:
                        connections.close_all()

                def travar_devagar(*pks, **opcoes):
                    contas = certo(*pks, **opcoes)
                    if opcoes.get("no_key", True):
                        segura.set()
                        time.sleep(1)
                    return contas

                def apagar():
                    try:
                        segura.wait(10)
                        with transaction.atomic():
                            admin._segurar_para_apagar(dois, apagadas)
                        respostas["apaga"] = "ok"
                    except Exception as erro:
                        respostas["apaga"] = repr(erro)
                    finally:
                        connections.close_all()

                cliente = Client(raise_request_exception=False)
                cliente.force_login(um)
                with patch.object(admin, "travar_contas", travar_devagar), patch.object(cadastro, "travar_contas", travar_devagar):
                    linhas = [threading.Thread(target=salvar, args=(cliente,)), threading.Thread(target=apagar)]
                    for linha in linhas:
                        linha.start()
                    for linha in linhas:
                        linha.join(20)
                self.assertEqual(respostas, {"salva": 302, "apaga": "ok"})

    def test_salvar_no_painel_mantem_a_senha_nova(self):
        self.durante_a_troca(reverse("admin:auth_user_change", args=[self.dono.pk]), {
            "username": self.dono.username, "email": self.dono.email, "is_active": "on", "is_staff": "on",
            "date_joined_0": "2026-01-01", "date_joined_1": "10:00:00",
            "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
        })
        conta = User.objects.get(pk=self.dono.pk)
        self.assertEqual((conta.is_staff, conta.check_password(NOVA)), (True, True))

    def test_apagar_no_painel_leva_o_registro_junto(self):
        self.durante_a_troca(reverse("admin:auth_user_delete", args=[self.dono.pk]), {"post": "yes"})
        self.assertFalse(User.objects.filter(pk=self.dono.pk).exists())
        self.assertFalse(MudancaAcesso.objects.exists())

    def test_pedido_que_chega_antes_da_trava_da_conta_tambem_fica_preso(self):
        """Ninguém registra nada no pedido enquanto ele é apagado."""
        def em_outra_conexao(fazer):
            def rodar():
                try:
                    fazer()
                finally:
                    connections.close_all()

            linha = threading.Thread(target=rodar)
            linha.start()
            linha.join(20)

        travar, apagar = admin.travar_contas, privacidade.apagar_pedido
        for lote in (False, True):
            with self.subTest(lote=lote):
                pessoa, presos = self.pessoa(f"sai{lote}"), []

                def chega_um_pedido(*pks, **opcoes):
                    em_outra_conexao(lambda: SolicitacaoReembolso.objects.create(
                        user_id=pessoa.pk, cod_despesa="1", valor_total=10  # noqa: B023
                    ))
                    return travar(*pks, **opcoes)

                def conferir(sol, **opcoes):
                    def mexer():
                        try:
                            with transaction.atomic():
                                SolicitacaoReembolso.objects.select_for_update(nowait=True).get(pk=sol.pk)
                            presos.append(False)  # noqa: B023
                        except OperationalError:
                            presos.append(True)  # noqa: B023

                    em_outra_conexao(mexer)
                    return apagar(sol, **opcoes)

                painel = Client()
                painel.force_login(self.raiz)
                url, dados = reverse("admin:auth_user_delete", args=[pessoa.pk]), {"post": "yes"}
                if lote:
                    url = reverse("admin:auth_user_changelist")
                    dados.update(action="delete_selected", _selected_action=[pessoa.pk])
                with patch.object(admin, "travar_contas", chega_um_pedido), patch.object(privacidade, "apagar_pedido", conferir):
                    self.assertEqual(painel.post(url, dados).status_code, 302)
                self.assertEqual(presos, [True])
                self.assertFalse(User.objects.filter(pk=pessoa.pk).exists())

    def test_apagar_em_lote_no_painel_tambem(self):
        self.durante_a_troca(reverse("admin:auth_user_changelist"), {
            "action": "delete_selected", "_selected_action": [self.dono.pk], "post": "yes",
        })
        self.assertFalse(User.objects.filter(pk=self.dono.pk).exists())
        self.assertFalse(MudancaAcesso.objects.exists())
