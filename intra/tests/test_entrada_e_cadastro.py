"""Entrar, criar conta, gravar o cadastro e o que o painel permite."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from django.contrib.admin.sites import site
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.hashers import MD5PasswordHasher
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.http import UnreadablePostError
from django.test import Client, RequestFactory, SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from django.utils.http import urlsafe_base64_encode

from intra import cadastro, documentos, pessoas, privacidade, segundo_plano, tentativas
from intra.middleware import SemNuloMiddleware
from intra.models import (
    GestorAutorizado, HistoricoReembolso, MudancaAcesso, PedidoExclusao, PerfilSolicitante, RegraUsuario, TentativaAcesso,
)
from intra.textos import nome_visivel
from intra.views import acesso

from .base import SENHA, BaseReembolso, S, User

NOVA = "outra-senha-longa-7"
PIX = {
    "editar_pagamento": "1", "forma_pagamento": "PIX", "chave_pix": "nova-chave", "banco_pix_select": "Nubank",
    "banco_pix": "Nubank", "cpf_pix": "529.982.247-25",
}
ACESSO = {"editar_acesso": "1", "tipo_pessoa": "PF", "nome_solicitante": "Dono"}
COMPLETAR = {**PIX, "nome_solicitante": "Dono", "tipo_pessoa": "PF"}


class DocumentoTest(SimpleTestCase):
    def test_digitos_verificadores(self):
        casos = {
            "529.982.247-25": True, "11144477735": True, "11.222.333/0001-81": True, "12.ABC.345/01DE-35": True,
            "12abc34501de35": True, "000.000.000-00": False, "00.000.000/0000-00": False, "529.982.247-24": False,
            "529.982.247-15": False, "52998224733": False, "11222333000190": False,  # nos dois, só o primeiro dígito está errado
            "11.222.333/0001-80": False, "11.222.333/0001-71": False, "zz11122233344": False,
            "²²²²²²²²²²²": False, "": False, "5299822472": False, "12.ABC.345/01DE-3A": False,
        }
        for texto, certo in casos.items():
            with self.subTest(texto):
                self.assertEqual(documentos.valido(texto), certo)

    def test_cpf_nao_serve_de_cnpj(self):
        self.assertFalse(documentos.cnpj_valido("52998224725"))


class NomeTest(BaseReembolso):
    def test_uma_linha_com_letra_ou_numero(self):
        casos = {
            " Ana \r\n Lima ": "Ana Lima", "Ana\u202e Lima\u200b": "Ana Lima", "\u200b": "", "\u3164": "", "\u2800": "",
            "...": "", "7 Mares": "7 Mares", "李": "李",
        }
        for texto, certo in casos.items():
            with self.subTest(repr(texto)):
                self.assertEqual(nome_visivel(texto), certo)

    def test_nome_ja_gravado_sai_numa_linha(self):
        self.dono.perfil_solicitante.nome_solicitante = "Dono\nAcesse http://x.example"
        self.assertEqual(pessoas.nome_de(self.dono), "Dono Acesse http://x.example")
        self.dono.perfil_solicitante.nome_solicitante = "\u200b"
        self.assertEqual(pessoas.nome_de(self.dono), self.dono.email)

    def test_formularios_recusam_nome_invisivel(self):
        self.entrar(self.dono)
        for url, dados in (("/meu-perfil/", ACESSO), ("/completar-cadastro/", COMPLETAR)):
            with self.subTest(url):
                self.assertEqual(self.client.post(url, {**dados, "nome_solicitante": "\u3164"}).status_code, 200)
                self.client.post(url, {**dados, "nome_solicitante": "Dona\r\nNova"})
                self.dono.perfil_solicitante.refresh_from_db()
                self.assertEqual(self.dono.perfil_solicitante.nome_solicitante, "Dona Nova")
                PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Dono")


class SenhaComEspacoTest(BaseReembolso):
    def entra(self, senha):
        self.client.logout()
        TentativaAcesso.objects.all().delete()
        return self.client.post("/login/", {"email": self.dono.email, "password": senha}).status_code == 302

    def test_senha_guardada_com_espaco_entra_igual_foi_criada(self):
        self.dono.set_password(f" {NOVA} ")
        self.dono.save()
        self.assertTrue(self.entra(f" {NOVA} "))
        self.assertFalse(self.entra(NOVA))

    def test_espaco_do_teclado_nao_impede_a_entrada(self):
        self.assertTrue(self.entra(f"{SENHA} "))
        self.assertTrue(self.entra(SENHA))
        self.assertFalse(self.entra("errada "))

    def test_erro_com_espaco_conta_uma_tentativa(self):
        self.client.post("/login/", {"email": self.dono.email, "password": "errada "})
        self.assertEqual(TentativaAcesso.objects.filter(tipo="senha", chave=self.dono.email).count(), 1)

    def test_link_e_meu_perfil_guardam_sem_espaco(self):
        self.client.post("/esqueceu-acesso/", {"email": self.dono.email})
        link = mail.outbox[0].body.split("neste link:\n")[1].split()[0]
        tela = self.client.get("/redefinir-senha/" + link.split("/redefinir-senha/")[1], follow=True)
        com_espaco = f"{NOVA} "
        self.client.post(tela.request["PATH_INFO"], {"new_password1": com_espaco, "new_password2": com_espaco})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(NOVA))
        self.entrar(self.dono)
        self.client.post("/meu-perfil/", {
            "trocar_senha": "1", "senha_atual": com_espaco, "nova_senha": f"{SENHA} ", "confirmar_senha": f"{SENHA} ",
        })
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))

    def test_espaco_nao_foge_do_bloqueio_da_senha_repetida(self):
        for n in range(10):
            self.client.post("/login/", {"email": f"x{n}@example.test", "password": SENHA + " " * (n % 2)})
        self.assertFalse(self.client.post("/login/", {"email": self.dono.email, "password": f" {SENHA}"}).status_code == 302)


class ContasDaSenhaTest(BaseReembolso):
    """Quantas senhas são conferidas não pode dizer se o e-mail tem conta."""

    def conferidas(self, email, senha, url="/login/", campo="email"):
        TentativaAcesso.objects.all().delete()
        with mock.patch.object(MD5PasswordHasher, "encode", autospec=True, side_effect=MD5PasswordHasher.encode) as conta:
            self.client.post(url, {campo: email, "password": senha})
        self.assertNotIn("_auth_user_id", self.client.session)
        return conta.call_count

    def iguais(self, **tela):
        User.objects.create_user("sem-senha", "sem-senha@example.test")
        for senha, esperado in (("errada", 1), ("errada ", 2), ("   ", 2)):
            if senha.isspace() and tela:
                continue
            with self.subTest(senha):
                quantas = {self.conferidas(e, senha, **tela) for e in (
                    self.dono.email, self.dono.email.upper(), "ninguem@example.test", "sem-senha@example.test",
                )}
                self.assertEqual(len(quantas), 1, quantas)
                if not tela:
                    self.assertEqual(quantas, {esperado})

    def test_com_conta_e_sem_conta(self):
        self.iguais()

    def test_no_painel_tambem(self):
        self.iguais(url="/admin/login/", campo="username")

    def test_com_o_email_repetido_todos_conferem_o_mesmo(self):
        User.objects.create_user("copia", self.dono.email.upper(), NOVA)
        for senha, esperado in (("errada", 2), ("errada ", 4)):
            for email in (self.dono.email, self.colega.email, "ninguem@example.test"):
                with self.subTest(email, senha=senha):
                    self.assertEqual(self.conferidas(email, senha), esperado)

    def test_senha_certa_de_conta_desativada_confere_o_mesmo(self):
        self.dono.set_password(f"{SENHA} ")
        self.dono.is_active = False
        self.dono.save()
        self.assertEqual(self.conferidas(self.dono.email, f"{SENHA} "), 2)


class LoginTest(BaseReembolso):
    def test_quem_ja_entrou_nao_sai_do_site(self):
        self.entrar(self.dono)
        for fora in ("https://site-falso.example/", "//site-falso.example/"):
            self.assertEqual(self.client.get("/login/", {"next": fora})["Location"], "/")

    def test_so_o_envio_perdido_diz_que_a_sessao_terminou(self):
        """Sair duas vezes também manda ao login, e nada se perdeu."""
        self.assertNotContains(self.client.post("/logout/", follow=True), "Sua sessão terminou")

    def test_formulario_leva_a_pagina_pedida(self):
        tela = self.client.get("/login/?next=/meus-reembolsos/%3Fpage%3D2%26q%3Da")
        acao = tela.content.decode().split('<form method="post" action="')[1].split('"')[0]
        resposta = self.client.post(acao, {"email": self.dono.email, "password": SENHA})
        self.assertEqual(resposta["Location"], "/meus-reembolsos/?page=2&q=a")
        self.assertEqual(self.client.get("/login/?next=/meu-perfil/")["Location"], "/meu-perfil/")

    def test_envio_com_a_sessao_terminada_avisa_e_volta_ao_login(self):
        for url in ("/reembolso/", "/gestores/decidir/", "/privacidade/excluir/"):
            with self.subTest(url):
                self.client.logout()
                resposta = self.client.post(url, {"x": "1"}, follow=True)
                self.assertEqual(resposta.redirect_chain, [("/login/", 302)])
                self.assertContains(resposta, "Sua sessão terminou, e o que você enviou não foi gravado.")
        self.assertRedirects(self.client.get("/meus-reembolsos/"), "/login/?next=/meus-reembolsos/")

    def test_duas_contas_com_o_mesmo_email(self):
        outra = User.objects.create_user("outra-do-dono", self.dono.email, NOVA)
        for senha, conta in ((SENHA, self.dono), (NOVA, outra)):
            self.client.logout()
            self.client.post("/login/", {"email": self.dono.email, "password": senha})
            self.assertEqual(self.client.session["_auth_user_id"], str(conta.pk))
        self.client.logout()
        self.assertEqual(self.client.post("/login/", {"email": self.dono.email, "password": "errada"}).status_code, 200)

    def test_caractere_nulo_sai_de_busca_e_de_campo(self):
        self.entrar(self.financeiro)
        self.assertEqual(self.client.get("/gestao-cadastros/?q=do%00no").context["q"], "dono")
        for url in ("/aprovar-reembolsos/?busca=a%00", "/ultimos-reembolsos/?centro_custo=a%00"):
            self.assertEqual(self.client.get(url).status_code, 200)
        sol = self.solicitacao(gestor=self.chefe)
        self.entrar(self.chefe)
        self.client.post(f"/reembolso/{sol.pk}/decidir/", {
            "acao": "rejeitar", "motivo_rejeicao": "fal\x00ta nota", "versoes": self.versoes(sol),
        })
        sol.refresh_from_db()
        self.assertEqual(sol.motivo_rejeicao_gestor, "falta nota")

    def test_caractere_nulo_na_senha_e_recusado_e_ela_nao_muda(self):
        nula = "Outra-se\x00nha-77"
        self.assertEqual(self.client.post("/login/", {
            "email": self.dono.email, "password": SENHA[:3] + "\x00" + SENHA[3:]}).status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.entrar(self.financeiro).post(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {
            "alterar_senha": "1", "nova_senha": nula, "confirmar_senha": nula})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))
        link = reverse("intra:redefinir_senha", args=[
            urlsafe_base64_encode(str(self.dono.pk).encode()), default_token_generator.make_token(self.dono)])
        self.client.logout()
        resposta = self.client.get(link, follow=True)
        self.client.post(resposta.request["PATH_INFO"], {"new_password1": nula, "new_password2": nula})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))
        self.client.post(resposta.request["PATH_INFO"], {"new_password1": NOVA, "new_password2": NOVA})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(NOVA))

    def test_caractere_nulo_no_arquivo_continua_nele(self):
        conteudo = b"%PDF-1.4\x00\x01"
        pedido = RequestFactory().post("/", {"campo": "a\x00b", "anexo": SimpleUploadedFile("a.pdf", conteudo)})
        SemNuloMiddleware(lambda request: None)(pedido)
        with self.assertRaises(AttributeError):  # o que chegou continua sem poder ser mudado por engano
            pedido.POST["campo"] = "x"
        self.assertEqual((pedido.POST["campo"], pedido.FILES["anexo"].read()), ("ab", conteudo))


    def test_envio_interrompido_e_recusado_sem_erro(self):
        cliente = Client(enforce_csrf_checks=True)
        with mock.patch("django.core.handlers.wsgi.WSGIRequest._load_post_and_files", side_effect=UnreadablePostError):
            self.assertEqual(cliente.post("/login/", {"email": "a@example.test"}).status_code, 403)


class PrimeiroAcessoTest(BaseReembolso):
    url = "/esqueceu-acesso/"

    def pedir(self, email):
        return self.client.post(self.url, {"email": email})

    @override_settings(CADASTROS_POR_HORA=3)
    def test_teto_vale_so_para_conta_nova(self):
        for n in range(3):
            self.pedir(f"nova{n}@example.test")
        self.assertEqual(len(mail.outbox), 3)
        with self.assertLogs("intra.views.acesso", "WARNING"):
            resposta = self.pedir("nova3@example.test")
        self.assertTrue(resposta.context["pedido"])
        self.assertFalse(User.objects.filter(email="nova3@example.test").exists())
        for email in (self.dono.email, "nova0@example.test"):
            self.pedir(email)
        self.assertEqual(len(mail.outbox), 5)
        # Quem cria a senha abre lugar, e conta antiga não ocupa.
        nova = User.objects.get(email="nova0@example.test")
        nova.set_password(NOVA)
        nova.save()
        self.pedir("nova3@example.test")
        self.assertEqual(len(mail.outbox), 6)
        User.objects.filter(email__startswith="nova").update(date_joined=timezone.now() - timezone.timedelta(minutes=61))
        self.pedir("nova4@example.test")
        self.assertEqual(len(mail.outbox), 7)

    @override_settings(CADASTROS_POR_HORA=1)
    def test_gestor_autorizado_nao_espera_o_teto(self):
        GestorAutorizado.objects.create(email="gestora@example.test", situacao=GestorAutorizado.AUTORIZADO)
        GestorAutorizado.objects.create(email="pendente@example.test")
        self.pedir("nova@example.test")
        for email in ("pendente@example.test", "Gestora@example.test"):
            self.pedir(email)
        self.assertEqual([m.to for m in mail.outbox], [["nova@example.test"], ["gestora@example.test"]])

    def test_a_resposta_sai_antes_de_procurar_a_conta(self):
        """Nada do que depende da conta pode mudar a demora."""
        respostas = set()
        with mock.patch.object(segundo_plano, "depois") as fila:
            for email in (self.dono.email, "nova@example.test"):
                with self.subTest(email):
                    respostas.add(self.pedir(email).content.split(b"<main")[-1])
                    self.assertEqual(fila.call_args.args[2], email)
        self.assertEqual((len(respostas), mail.outbox), (1, []))
        self.assertFalse(User.objects.filter(email="nova@example.test").exists())

    @override_settings(CADASTROS_POR_HORA=1)
    def test_so_o_financeiro_ve_que_o_teto_encheu(self):
        aviso = "Contas novas no limite"
        ver = lambda quem, url="/": self.entrar(quem).get(url)  # noqa: E731
        self.pedir("nova@example.test")
        self.assertNotContains(ver(self.financeiro), aviso)
        self.client.logout()
        for n in range(2):
            self.pedir(f"barrada{n}@example.test")
        self.assertEqual(TentativaAcesso.objects.filter(tipo=tentativas.TETO).count(), 1)
        for url in ("/", "/gestao-cadastros/"):
            self.assertContains(ver(self.financeiro, url), aviso)
        for quem in (self.dono, self.chefe):
            self.assertNotContains(ver(quem), aviso)
        TentativaAcesso.objects.filter(tipo=tentativas.TETO).update(criada_em=timezone.now() - timezone.timedelta(hours=25))
        self.assertNotContains(ver(self.financeiro), aviso)

    def test_entre_contas_iguais_vale_a_ativa_e_depois_a_mais_antiga(self):
        User.objects.filter(pk=self.dono.pk).update(is_active=False)
        ativa = User.objects.create_user("copia", self.dono.email, SENHA)
        User.objects.create_user("copia2", self.dono.email, SENHA)
        self.pedir(self.dono.email)
        self.assertIn(urlsafe_base64_encode(str(ativa.pk).encode()), mail.outbox[0].body)
        self.client.post("/login/", {"email": self.dono.email, "password": SENHA})
        self.assertEqual(self.client.session["_auth_user_id"], str(ativa.pk))

    def test_falha_do_correio_nao_gasta_as_tentativas(self):
        with mock.patch("intra.views.acesso.send_mail", side_effect=OSError("fora")), self.assertLogs("intra.views.acesso"):
            for _ in range(7):
                self.pedir(self.dono.email)
        self.pedir(self.dono.email)
        self.assertEqual(len(mail.outbox), 1)
        for _ in range(6):
            self.pedir(self.dono.email)
        self.assertEqual(len(mail.outbox), 5)

    def test_email_igual_ao_nome_de_usuario_de_outra_conta(self):
        User.objects.create_user("Raiz@example.test", "", SENHA)
        with self.assertLogs("intra.views.acesso", "WARNING"):
            self.assertTrue(self.pedir("raiz@example.test").context["pedido"])
        self.assertEqual((mail.outbox, User.objects.filter(email="raiz@example.test").count()), ([], 0))

    def test_email_maior_que_a_coluna(self):
        resposta = self.pedir("a" * 60 + "@" + ".".join(["b" * 60] * 4) + ".test")
        self.assertContains(resposta, "O e-mail é longo demais.")


class PagamentoDoCadastroTest(BaseReembolso):
    """O financeiro corrige o PIX de alguém: fica registrado, e a pessoa fica sabendo."""

    def mandar(self, pessoa, quem=None, **dados):
        self.entrar(quem or self.financeiro)
        return self.client.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), {**PIX, **dados}, follow=True)

    def test_registro_e_aviso_sem_a_chave(self):
        tela = self.mandar(self.dono)
        troca = MudancaAcesso.objects.get()
        self.assertEqual((troca.pessoa, troca.quem, troca.o_que), (self.dono, self.financeiro, "PAGAMENTO"))
        self.assertEqual([m.to for m in mail.outbox], [[self.dono.email]])
        self.assertIn("trocou o PIX ou a conta do seu cadastro", mail.outbox[0].body)
        self.assertNotIn("nova-chave", mail.outbox[0].body + mail.outbox[0].subject)
        self.assertContains(tela, ": Dados de pagamento, por")
        self.assertContains(tela, "A pessoa foi avisada por e-mail.")
        self.dono.perfil_solicitante.refresh_from_db()
        self.assertEqual(self.dono.perfil_solicitante.chave_pix, "nova-chave")

    def test_salvar_igual_ou_no_proprio_cadastro_nao_avisa(self):
        self.mandar(self.dono)
        mail.outbox.clear()
        self.mandar(self.dono)
        self.mandar(self.financeiro)
        self.mandar(self.dono, cpf_pix="000.000.000-00")
        self.assertEqual((MudancaAcesso.objects.count(), mail.outbox), (1, []))

    def test_documento_sem_numero_nenhum_e_recusado(self):
        """O cadastro não tinha documento: um traço não pode passar por igual ao que estava lá."""
        perfil = self.dono.perfil_solicitante
        PerfilSolicitante.objects.filter(pk=perfil.pk).update(cpf_pix="")
        for texto in ("---", "é"):
            with self.subTest(texto):
                self.assertContains(self.mandar(self.dono, cpf_pix=texto), documentos.ERRO)
                perfil.refresh_from_db()
                self.assertEqual(perfil.cpf_pix, "")

    def test_documento_antigo_da_conta_tambem_nao_impede(self):
        perfil = self.dono.perfil_solicitante
        PerfilSolicitante.objects.filter(pk=perfil.pk).update(forma_pagamento="TRANSFERENCIA", cpf_transferencia="000")
        conta = {
            "forma_pagamento": "TRANSFERENCIA", "banco_transf_select": "Nubank", "banco": "Nubank", "agencia": "0001",
            "conta_tipo": "CORRENTE", "conta_numero": "77",
        }
        self.mandar(self.dono, **conta, cpf_transferencia="0-0-0")
        perfil.refresh_from_db()
        self.assertEqual(perfil.conta_numero, "77")
        self.assertContains(self.mandar(self.dono, **conta, cpf_transferencia="111"), documentos.ERRO)

    def test_documento_antigo_invalido_nao_impede_de_corrigir_o_resto(self):
        """O cadastro do teste tem o CPF "000", de antes da conferência."""
        self.mandar(self.dono, cpf_pix="0-0-0")
        perfil = self.dono.perfil_solicitante
        perfil.refresh_from_db()
        self.assertEqual(perfil.chave_pix, "nova-chave")
        self.assertContains(self.mandar(self.dono, cpf_pix="111", chave_pix="z"), documentos.ERRO)
        PerfilSolicitante.objects.filter(pk=perfil.pk).update(tipo_pessoa="PJ", cnpj="12", nome_solicitante="Velha")
        self.entrar(self.financeiro)
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        acesso = {**ACESSO, "tipo_pessoa": "PJ", "email": "novo@example.test"}
        self.assertContains(self.client.post(url, {**acesso, "cnpj": "13"}), "CNPJ inválido.")
        self.client.post(url, {**acesso, "cnpj": "12"})
        self.dono.refresh_from_db()
        self.assertEqual(self.dono.email, "novo@example.test")
        # No primeiro cadastro, o documento é sempre conferido.
        self.assertContains(self.entrar(self.dono).post("/completar-cadastro/", {**COMPLETAR, "cpf_pix": "000"}), documentos.ERRO)

    def test_quem_perdeu_o_papel_esperando_nao_grava(self):
        travar = cadastro.travar

        def no_meio(*pks):
            RegraUsuario.objects.filter(user=self.financeiro).delete()
            return travar(*pks)

        with mock.patch.object(cadastro, "travar", no_meio):
            self.mandar(self.dono)
        self.dono.perfil_solicitante.refresh_from_db()
        self.assertEqual(self.dono.perfil_solicitante.chave_pix, "chave")

    def test_senha_atual_com_espaco_confirma_a_troca_do_proprio_email(self):
        self.financeiro.set_password(f" {SENHA}")
        self.financeiro.save()
        self.entrar(self.financeiro).post(reverse("intra:gestao_cadastro_editar", args=[self.financeiro.pk]), {
            **ACESSO, "email": "fin2@example.test", "senha_atual": f" {SENHA}"})
        self.financeiro.refresh_from_db()
        self.assertEqual(self.financeiro.email, "fin2@example.test")
        self.entrar(self.financeiro).post("/meu-perfil/", {
            "trocar_senha": "1", "senha_atual": f" {SENHA}", "nova_senha": NOVA, "confirmar_senha": NOVA})
        self.financeiro.refresh_from_db()
        self.assertTrue(self.financeiro.check_password(NOVA))

    def test_so_o_financeiro_muda_o_de_outra_pessoa(self):
        for quem in (self.colega, self.chefe):
            self.mandar(self.dono, quem=quem)
        self.dono.perfil_solicitante.refresh_from_db()
        self.assertEqual((self.dono.perfil_solicitante.chave_pix, MudancaAcesso.objects.count()), ("chave", 0))

    def test_cnpj_da_empresa_e_cpf_do_pix_sao_conferidos(self):
        self.entrar(self.dono)
        for url in ("/meu-perfil/", "/completar-cadastro/"):
            r = self.client.post(url, {**COMPLETAR, "cpf_pix": "123.456.789-00"})
            self.assertContains(r, documentos.ERRO)
        r = self.client.post("/meu-perfil/", {**ACESSO, "tipo_pessoa": "PJ", "cnpj": "529.982.247-25"})
        self.assertContains(r, "CNPJ inválido.")

    def test_conta_excluida_com_a_tela_aberta(self):
        """A exclusão terminou entre a leitura e a gravação."""
        travar = cadastro.travar
        for url, dados in (("/meu-perfil/", PIX), ("/meu-perfil/", ACESSO), ("/completar-cadastro/", COMPLETAR)):
            for paga in (True, False):  # com pedido pago, a conta fica fechada; sem, some
                pessoa = self.pessoa(f"sai{User.objects.count()}")
                if paga:
                    self.aprovada(user=pessoa, pago=True, concluido=True, concluido_em=timezone.now())
                self.entrar(pessoa)

                def no_meio(*pks):
                    privacidade.excluir(User.objects.get(pk=pks[0]), self.financeiro)
                    return travar(*pks)

                with self.subTest(url, paga=paga), mock.patch.object(cadastro, "travar", no_meio):
                    r = self.client.post(url, dados, follow=True)
                    self.assertContains(r, "Esta conta foi excluída.")
                    self.assertFalse(any(p.chave_pix for p in PerfilSolicitante.objects.filter(user_id=pessoa.pk)))
        with mock.patch.object(cadastro, "travar", no_meio):
            self.assertContains(self.mandar(self.dono), "Os dados desta pessoa foram excluídos.")


class PedidoComDocumentoAntigoTest(BaseReembolso):
    def test_financeiro_corrige_sem_trocar_o_documento_que_ja_estava(self):
        from django.http import QueryDict
        from intra.formulario import _erros_do_pedido

        sol = self.solicitacao(pix_cpf="000.000.000-00")
        dados = {"forma_pagamento": "PIX", "nome_gestor": "", "pix_chave": "chave", "pix_banco": "Banco", "transf_banco": ""}
        casos = (
            (self.financeiro, "000.000.000-00", sol, False), (self.financeiro, "111.111.111-11", sol, True),
            (self.dono, "000.000.000-00", sol, True), (self.dono, "000.000.000-00", None, True),
            (self.dono, "529.982.247-25", sol, False),
        )
        for quem, cpf, pedido, recusa in casos:
            with self.subTest(quem=quem.email, cpf=cpf):
                pede = mock.Mock(user=quem, POST=QueryDict(), FILES={})
                erros = _erros_do_pedido(pede, "Área", [], {**dados, "pix_cpf": cpf}, self.dono, sol=pedido)
                self.assertEqual(documentos.ERRO in erros, recusa)

    def test_a_tela_recebe_o_documento_que_so_o_financeiro_pode_manter(self):
        invalidos = {"pix_cpf": "000.000.000-00", "transf_cpf": "111.111.111-11"}
        for forma, dono, certo in (
            ("PIX", self.dono, {"PIX": "000.000.000-00"}), ("TRANSFERENCIA", self.dono, {"TRANSFERENCIA": "111.111.111-11"}),
            ("", self.dono, {}), ("PIX", self.financeiro, {}),
        ):
            with self.subTest(forma, dono=dono.email):
                sol = self.solicitacao(user=dono, forma_pagamento=forma, **invalidos)
                tela = self.entrar(self.financeiro).get(f"/reembolso/{sol.pk}/editar-admin/").context["tela"]
                self.assertEqual(tela["documentoAntigo"], certo)
        sol = self.solicitacao(status=S.STATUS_RASCUNHO, **invalidos)
        for url in ("/reembolso/", f"/reembolso/?editar={sol.pk}"):
            self.assertEqual(self.entrar(self.dono).get(url).context["tela"]["documentoAntigo"], {})


class ContaDesativadaTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.entrar(self.financeiro)

    def test_telas_dizem_que_esta_desativada(self):
        User.objects.filter(pk=self.dono.pk).update(is_active=False)
        self.assertContains(self.client.get("/gestao-cadastros/"), "Desativada", count=1)
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        self.assertContains(self.client.get(url), "Conta desativada")
        r = self.client.post(url, {"alterar_senha": "1", "nova_senha": NOVA, "confirmar_senha": NOVA}, follow=True)
        self.assertContains(r, "só entra depois que o administrador reativar")
        self.assertNotContains(self.client.get(url.replace(str(self.dono.pk), str(self.colega.pk))), "Conta desativada")

    def test_email_que_comeca_como_conta_excluida(self):
        ana = User.objects.create_user("excluido-ana@example.test", "excluido-ana@example.test", SENHA, is_active=False)
        fechada = User.objects.create_user("x", "", is_active=False)
        User.objects.filter(pk=fechada.pk).update(username=f"excluido-{fechada.pk}")
        self.assertContains(self.client.get("/gestao-cadastros/"), ana.email)
        self.assertNotIn(fechada, self.client.get("/gestao-cadastros/").context["page_obj"].object_list)
        self.assertEqual(self.client.get(reverse("intra:gestao_cadastro_editar", args=[ana.pk])).status_code, 200)
        self.assertEqual(privacidade.contas_sem_registro(), [fechada])

    def test_pedido_de_exclusao_de_conta_apagada_no_painel(self):
        PedidoExclusao.objects.create(user=self.colega)
        self.colega.delete()
        self.assertEqual(self.client.get("/gestao-cadastros/").status_code, 200)


class PainelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(self.raiz)

    def formset(self, *papeis):
        dados = {"regras_usuario-TOTAL_FORMS": len(papeis), "regras_usuario-INITIAL_FORMS": 0}
        return {**dados, **{f"regras_usuario-{n}-role": papel for n, papel in enumerate(papeis)}}

    def salvar_conta(self, conta, *papeis, **campos):
        return self.client.post(reverse("admin:auth_user_change", args=[conta.pk]), {
            "username": conta.username, "email": conta.email, "is_active": "on", "date_joined_0": "2026-01-01",
            "date_joined_1": "10:00:00", **self.formset(*papeis), **campos,
        })

    def papeis(self, conta):
        return sorted(conta.regras_usuario.values_list("role", flat=True))

    def test_papel_de_gestor_nao_sai_pelo_painel(self):
        regra = self.chefe.regras_usuario.get()
        for nome in ("delete", "change"):
            r = self.client.post(reverse(f"admin:intra_regrausuario_{nome}", args=[regra.pk]), {
                "post": "yes", "user": self.chefe.pk, "role": RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
            })
            self.assertEqual(r.status_code, 403)
        self.client.post(reverse("admin:intra_regrausuario_changelist"), {
            "action": "delete_selected", "_selected_action": [regra.pk], "post": "yes",
        })
        tela = self.client.get(reverse("admin:auth_user_change", args=[self.chefe.pk]))
        self.assertContains(tela, "é tirado na plataforma, em Gestores")
        self.assertContains(tela, 'name="regras_usuario-INITIAL_FORMS" value="0"')
        self.assertEqual(self.salvar_conta(self.chefe).status_code, 302)
        self.assertEqual(self.papeis(self.chefe), ["gestor"])

    def test_papel_do_financeiro_entra_e_sai_e_o_de_gestor_entra(self):
        self.salvar_conta(self.colega, "gestor", "gestor_administrativo")
        self.assertEqual(self.papeis(self.colega), ["gestor", "gestor_administrativo"])
        regra = self.colega.regras_usuario.get(role="gestor_administrativo")
        self.client.post(reverse("admin:intra_regrausuario_delete", args=[regra.pk]), {"post": "yes"})
        self.assertEqual(self.papeis(self.colega), ["gestor"])
        self.assertEqual(self.salvar_conta(self.colega, "gestor").status_code, 200)  # já tem: avisa, sem erro

    def test_gestor_sem_pedido_ainda_e_apagado_com_a_conta(self):
        self.client.post(reverse("admin:auth_user_delete", args=[self.chefe.pk]), {"post": "yes"})
        self.assertFalse(User.objects.filter(pk=self.chefe.pk).exists())

    def test_conta_com_pedido_pago_nao_sai(self):
        sol = self.aprovada(pago=True)
        HistoricoReembolso.objects.create(solicitacao=sol, acao="PAGAMENTO_REALIZADO")
        self.client.post(reverse("admin:auth_user_delete", args=[self.dono.pk]), {"post": "yes"})
        self.client.post(reverse("admin:auth_user_changelist"), {
            "action": "delete_selected", "_selected_action": [self.dono.pk], "post": "yes",
        })
        self.assertTrue(S.objects.filter(pk=sol.pk, user=self.dono).exists())

    def test_conta_nova_pede_email_que_nao_se_repete(self):
        def criar(email):
            return self.client.post(reverse("admin:auth_user_add"), {
                "username": "nova", "email": email, "usable_password": "true", "password1": NOVA, "password2": NOVA,
                **self.formset(),
            })

        self.assertContains(criar(""), "Informe o e-mail")
        self.assertContains(criar(self.dono.email.upper()), "Já existe um usuário com este e-mail.")
        self.assertEqual(criar("Nova@example.test").status_code, 302)
        self.assertEqual(User.objects.get(username="nova").email, "nova@example.test")

    def test_conta_que_ja_existe(self):
        self.assertContains(self.salvar_conta(self.dono, email=self.colega.email), "Já existe um usuário com este e-mail.")
        self.assertContains(self.salvar_conta(self.dono, email=""), "Informe o e-mail")
        User.objects.filter(pk=self.colega.pk).update(email="COLEGA@example.test")
        self.assertContains(self.salvar_conta(self.dono, email="colega@example.test"), "Já existe um usuário")
        self.assertEqual(self.salvar_conta(self.dono, first_name="Novo").status_code, 302)
        # O administrador entra pelo painel, com o nome de usuário.
        self.assertEqual(self.salvar_conta(self.raiz, email="", is_staff="on", is_superuser="on").status_code, 302)

    def test_acesso_se_corta_mesmo_com_o_email_errado(self):
        User.objects.filter(pk=self.dono.pk).update(email="")
        User.objects.filter(pk=self.colega.pk).update(email="CHEFE@example.test", is_staff=True, is_superuser=True)
        for conta in (self.dono, self.colega):
            conta.refresh_from_db()
            self.assertEqual(self.salvar_conta(conta, is_active="").status_code, 302)
            antes = conta.email
            conta.refresh_from_db()
            self.assertEqual((conta.is_active, conta.is_superuser, conta.email), (False, False, antes))
        self.assertContains(self.salvar_conta(self.dono, email=self.chefe.email.upper()), "Já existe um usuário")

    def test_senha_atual_errada_no_painel_tem_limite(self):
        url = reverse("admin:password_change")
        dados = {"new_password1": NOVA, "new_password2": NOVA}
        for _ in range(10):
            self.assertContains(self.client.post(url, {**dados, "old_password": "errada"}), "Senha incorreta.")
        self.assertContains(self.client.post(url, {**dados, "old_password": SENHA}), "Muitas tentativas")
        TentativaAcesso.objects.all().delete()
        self.assertRedirects(self.client.post(url, {**dados, "old_password": SENHA}), reverse("admin:password_change_done"))
        self.assertTrue(User.objects.get(pk=self.raiz.pk).check_password(NOVA))
        self.assertIn(RegraUsuario, site._registry)

    def test_lista_de_gestores_nao_abre_para_todos(self):
        self.entrar(self.colega)
        self.assertEqual(self.client.get("/buscar-gestores/").status_code, 404)


@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(TransactionTestCase):
    """Duas conexões de verdade."""

    pessoa = BaseReembolso.pessoa

    def juntos(self, *tarefas):
        respostas = []

        def rodar(tarefa):
            try:
                respostas.append(tarefa().status_code)
            finally:
                connections.close_all()

        linhas = [threading.Thread(target=rodar, args=(t,)) for t in tarefas]
        for linha in linhas:
            linha.start()
        for linha in linhas:
            linha.join(20)
        return respostas

    def test_clique_duplo_no_primeiro_acesso(self):
        from intra.views import acesso

        porta, criar = threading.Barrier(2, timeout=10), acesso.transaction.atomic

        def as_duas_antes_de_gravar(*args, **kwargs):
            if not args and not kwargs and not porta.broken and threading.current_thread() is not threading.main_thread():
                porta.wait()
            return criar(*args, **kwargs)

        with mock.patch.object(acesso, "transaction", mock.Mock(atomic=as_duas_antes_de_gravar)):
            respostas = self.juntos(*[
                lambda: Client(raise_request_exception=False).post("/esqueceu-acesso/", {"email": "dupla@example.test"})
            ] * 2)
        self.assertEqual(respostas, [200, 200])
        self.assertEqual((User.objects.filter(email="dupla@example.test").count(), len(mail.outbox)), (1, 2))

    def test_duas_pessoas_do_financeiro_mudam_o_cadastro_uma_da_outra(self):
        duas = [self.pessoa(nome, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO) for nome in ("fin", "fin2")]
        porta, travar = threading.Barrier(2, timeout=10), cadastro.travar

        def ao_mesmo_tempo(*pks):
            porta.wait()
            achadas = travar(*pks)
            time.sleep(0.5)  # com as contas seguras, a outra já chegou
            return achadas

        def mudar(quem, pessoa):
            cliente = Client(raise_request_exception=False)
            cliente.force_login(quem)
            return lambda: cliente.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), PIX)

        with mock.patch.object(cadastro, "travar", ao_mesmo_tempo):
            respostas = self.juntos(mudar(*duas), mudar(*duas[::-1]))
        self.assertEqual((respostas, MudancaAcesso.objects.count()), ([302, 302], 2))

    @override_settings(TAREFAS_NA_HORA=False)
    def test_o_link_sai_em_segundo_plano(self):
        onde, mandar = [], acesso._mandar_acesso

        def anotar(*args):
            onde.append(threading.current_thread().name)
            mandar(*args)

        with (
            mock.patch.object(segundo_plano, "_fila", ThreadPoolExecutor(1, thread_name_prefix="segundo-plano")) as fila,
            mock.patch.object(acesso, "_mandar_acesso", anotar),
        ):
            self.assertEqual(Client().post("/esqueceu-acesso/", {"email": "nova@example.test"}).status_code, 200)
            fila.shutdown(wait=True)
        self.assertEqual([m.to for m in mail.outbox], [["nova@example.test"]])
        self.assertEqual([nome.startswith("segundo-plano") for nome in onde], [True])  # e não em quem atende a tela

    def test_papel_novo_espera_a_troca_de_senha(self):
        """O financeiro troca a senha da pessoa enquanto o administrador a promove."""
        from intra.views import cadastros

        dono = self.pessoa("dono")
        financeiro = self.pessoa("fin", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        painel, tela, ainda = Client(), Client(), cadastros._ainda_financeiro
        painel.force_login(raiz)
        tela.force_login(financeiro)
        ordem = []

        def promover():
            try:
                painel.post(reverse("admin:intra_regrausuario_add"), {"user": dono.pk, "role": "gestor_administrativo"})
                ordem.append("papel")
            finally:
                connections.close_all()

        linha = threading.Thread(target=promover)

        def no_meio(request):
            linha.start()
            linha.join(1)
            ordem.append("senha")
            return ainda(request)

        with mock.patch.object(cadastros, "_ainda_financeiro", no_meio):
            tela.post(reverse("intra:gestao_cadastro_editar", args=[dono.pk]),
                      {"alterar_senha": "1", "nova_senha": NOVA, "confirmar_senha": NOVA})
        linha.join(20)
        self.assertEqual(ordem, ["senha", "papel"])
        self.assertTrue(RegraUsuario.objects.filter(user=dono, role="gestor_administrativo").exists())
        self.assertFalse(GestorAutorizado.objects.exists())
