"""O limite de tentativas é um só por conta, seja qual for o jeito de escrever o acesso."""
import re
from itertools import product
from unittest import mock

from django.core import mail

from intra import privacidade, tentativas
from intra.models import TentativaAcesso

from .base import SENHA, BaseReembolso, User

EMAIL = "sis@example.test"
GRAFIAS = ["".join(letras) + "@example.test" for letras in product("sſ", "iı", "sſ")]


class LimitePorContaTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = self.pessoa("raiz")
        User.objects.filter(pk=self.raiz.pk).update(
            email=EMAIL, username="raizadm", is_staff=True, is_superuser=True
        )
        self.raiz.refresh_from_db()

    def login(self, email, senha="errada"):
        return self.client.post("/login/", {"email": email, "password": senha})

    def painel(self, nome, senha="errada"):
        return self.client.post("/admin/login/", {"username": nome, "password": senha})

    def entrou(self):
        return "_auth_user_id" in self.client.session

    def test_email_e_nome_de_usuario_somam_juntos(self):
        for n in range(5):
            self.login(EMAIL, f"errada-{n}")
            self.painel("raizadm", f"outra-{n}")
        for tentar in (self.login, self.painel):
            self.assertContains(tentar(EMAIL, SENHA), "Muitas tentativas")
        self.assertContains(self.painel("raizadm", SENHA), "Muitas tentativas")
        self.assertFalse(self.entrou())

    def test_nove_erros_somados_ainda_entram_e_o_acerto_zera(self):
        for n in range(9):
            (self.painel("raizadm") if n % 2 else self.login(EMAIL))
        self.assertEqual(self.painel("raizadm", SENHA).status_code, 302)
        self.assertFalse(TentativaAcesso.objects.filter(tipo=tentativas.SENHA).exists())

    def test_todas_as_grafias_somam_dez(self):
        conferidas = []
        original = User.check_password

        def conferir(conta, senha):
            conferidas.append(conta.pk)
            return original(conta, senha)

        with mock.patch.object(User, "check_password", conferir):
            for grafia in GRAFIAS:
                for n in range(3):
                    self.login(grafia, f"errada-{n}")
        self.assertLessEqual(conferidas.count(self.raiz.pk), 10)
        for grafia in GRAFIAS:
            self.assertContains(self.login(grafia, SENHA), "Muitas tentativas")
        self.assertFalse(self.entrou())

    def test_resposta_igual_para_conta_que_existe_e_que_nao_existe(self):
        def respostas(email, grafia):
            telas = []
            for n in range(12):
                corpo = self.login(grafia if n % 3 == 2 else email, f"errada-{n}").content.decode()
                corpo = re.sub(r"csrfmiddlewaretoken.*?>", "", corpo)
                telas.append(corpo.replace(grafia, "").replace(email, ""))
            return telas

        existe = respostas(EMAIL, "sıs@example.test")
        nao_existe = respostas("sip@example.test", "sıp@example.test")
        self.assertEqual(existe, nao_existe)
        self.assertNotEqual(existe[0], existe[-1])

    def test_mesmo_numero_de_consultas_com_e_sem_conta(self):
        for email in (EMAIL, "ninguem@example.test"):
            with self.subTest(email), self.assertNumQueries(2):
                tentativas.bloqueado(tentativas.SENHA, email)

    def test_texto_digitado_nao_vira_a_chave_de_outra_conta(self):
        for _ in range(10):
            self.painel(f"CONTA:{self.raiz.pk}")
        self.assertEqual(self.painel("raizadm", SENHA).status_code, 302)

    def test_nome_de_usuario_igual_ao_email_de_outra_conta_conta_nas_duas(self):
        User.objects.filter(pk=self.raiz.pk).update(username=self.dono.email)
        for _ in range(10):
            self.painel(self.dono.email)
        self.assertContains(self.login(EMAIL, SENHA), "Muitas tentativas")
        self.assertContains(self.login(self.dono.email, SENHA), "Muitas tentativas")

    def test_conta_sem_email_tambem_tem_limite(self):
        User.objects.filter(pk=self.raiz.pk).update(email="")
        self.raiz.refresh_from_db()
        for _ in range(10):
            self.assertEqual(tentativas.erro_na_senha(self.raiz, "errada"), "Senha incorreta.")
        self.assertEqual(tentativas.erro_na_senha(self.raiz, SENHA), tentativas.AVISO)

    def test_pedidos_de_link_continuam_cinco_quando_o_primeiro_cria_a_conta(self):
        for _ in range(8):
            self.client.post("/esqueceu-acesso/", {"email": "novo@example.test"})
        self.assertEqual(len(mail.outbox), tentativas.LIMITES[tentativas.LINK])

    def test_exclusao_da_pessoa_apaga_as_tentativas_dela(self):
        self.login(self.colega.email)
        self.login("alheio@example.test")
        privacidade.excluir(self.colega, self.financeiro)
        self.assertEqual(
            list(TentativaAcesso.objects.filter(tipo=tentativas.SENHA).values_list("chave", flat=True)),
            ["alheio@example.test"],
        )
