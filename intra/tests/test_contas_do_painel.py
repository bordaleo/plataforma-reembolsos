"""Senha e e-mail de administradores e do financeiro só mudam no painel."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from intra.models import RegraUsuario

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
                self.assertContains(tela, "a senha só muda no painel de administração")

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

    def test_solicitante_gestor_e_a_propria_conta_seguem_na_tela(self):
        for pessoa in (self.dono, self.chefe, self.financeiro):
            with self.subTest(pessoa.email):
                self.entrar(self.financeiro)
                self.assertEqual(self.dados_de_acesso(pessoa, email=f"novo-{pessoa.pk}@example.test").status_code, 302)
                self.trocar_senha(pessoa)
                conta = User.objects.get(pk=pessoa.pk)
                self.assertEqual(conta.email, f"novo-{pessoa.pk}@example.test")
                self.assertTrue(conta.check_password(NOVA))
                self.financeiro.refresh_from_db()

    def test_quem_vira_do_financeiro_passa_a_ser_protegido(self):
        RegraUsuario.objects.create(user=self.chefe, role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.trocar_senha(self.chefe)
        self.assertTrue(User.objects.get(pk=self.chefe.pk).check_password(SENHA))
