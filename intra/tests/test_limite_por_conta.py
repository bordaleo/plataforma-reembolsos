"""O limite de tentativas é um só por conta, seja qual for o jeito de escrever o acesso."""
import re
from itertools import product
from unittest import mock

from django.contrib.auth import authenticate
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

    def test_a_tentativa_conta_antes_de_a_senha_ser_conferida(self):
        """Dez que chegam juntas: enquanto a senha de uma é conferida, as outras já a veem contada."""
        vistas, original = [], User.check_password

        def conferir(conta, senha):
            vistas.append(TentativaAcesso.objects.filter(
                tipo=tentativas.SENHA, chave=tentativas._chave_da_conta(self.raiz)).count())
            return original(conta, senha)

        self.client.force_login(self.raiz)
        with mock.patch.object(User, "check_password", conferir):
            self.login_novo(EMAIL)
            self.painel_novo("raizadm")
            tentativas.erro_na_senha(self.raiz, "errada")
        self.assertEqual(sorted(set(vistas)), [1, 2, 3])
        self.assertEqual(TentativaAcesso.objects.filter(chave=tentativas._chave_da_conta(self.raiz)).count(), 3)

    def login_novo(self, email, senha="errada"):
        return self.client_class().post("/login/", {"email": email, "password": senha})

    def painel_novo(self, nome, senha="errada"):
        return self.client_class().post("/admin/login/", {"username": nome, "password": senha})

    def test_a_que_passa_do_limite_e_recusada_sem_conferir_a_senha(self):
        """Todas viram nove antes de gravar a sua: o que vale é a conta depois de gravar."""
        for tipo in (tentativas.SENHA, tentativas.LINK):
            TentativaAcesso.objects.bulk_create(
                TentativaAcesso(tipo=tipo, chave=tentativas._chave(EMAIL)) for _ in range(tentativas.LIMITES[tipo])
            )
        cheio = tentativas._algum_cheio
        with mock.patch.object(tentativas, "_algum_cheio", lambda t, c, sobra=0: bool(sobra) and cheio(t, c, sobra)):
            with mock.patch.object(User, "check_password") as conferir:
                self.login(EMAIL, SENHA)
                self.painel(EMAIL, SENHA)
            conferir.assert_not_called()
            self.client.post("/esqueceu-acesso/", {"email": EMAIL})
        self.assertFalse(self.entrou())
        self.assertEqual(mail.outbox, [])
        self.assertEqual(
            TentativaAcesso.objects.exclude(tipo=tentativas.REPETIDA).count(),
            tentativas.LIMITES[tentativas.SENHA] + tentativas.LIMITES[tentativas.LINK],
        )

    def test_senha_certa_na_porta_errada_nao_conta(self):
        for _ in range(12):
            self.painel(self.dono.email, SENHA)  # não é do painel
            self.painel(self.dono.username, SENHA)
        self.assertEqual(self.login(self.dono.email, SENHA).status_code, 302)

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
        def respostas(tentar, ordem):
            telas = []
            for n, texto in enumerate(ordem):
                corpo = re.sub(r"csrfmiddlewaretoken.*?>", "", tentar(texto, f"errada-{n}").content.decode())
                for parte in set(ordem):
                    corpo = corpo.replace(parte, "")
                telas.append(corpo)
            return telas

        User.objects.filter(pk=self.dono.pk).update(email="ana@straße.test")
        pares = (
            (self.login, (EMAIL, "sıs@example.test"), ("sip@example.test", "sıp@example.test")),
            (self.login, ("ana@straße.test", "ana@strasse.test"), ("bia@straße.test", "bia@strasse.test")),
            (self.painel, ("raizadm", "RAIZADM"), ("raizabc", "RAIZABC")),
            (self.painel, ("ana@straẞe.test", "ana@straße.test"), ("bia@straẞe.test", "bia@straße.test")),
        )
        for tentar, existe, inexistente in pares:
            for vezes in ((10, 2), (5, 7)):
                with self.subTest(existe, vezes=vezes):
                    com, sem = (
                        respostas(tentar, [par[0]] * vezes[0] + [par[1]] * vezes[1]) for par in (existe, inexistente)
                    )
                    self.assertEqual(com, sem)
                    self.assertNotEqual(com[8], com[-1])
                    TentativaAcesso.objects.all().delete()

    def test_mesmo_numero_de_consultas_com_e_sem_conta(self):
        for email in (EMAIL, "ninguem@example.test"):
            for por_nome in (False, True):
                with self.subTest(email, por_nome=por_nome), self.assertNumQueries(2):
                    tentativas.bloqueado(tentativas.SENHA, email, por_nome)

    def test_texto_digitado_nao_vira_a_chave_de_outra_conta(self):
        for _ in range(10):
            self.painel(f"CONTA:{self.raiz.pk}")
        self.assertEqual(self.painel("raizadm", SENHA).status_code, 302)

    def test_nome_de_usuario_igual_ao_email_de_outra_conta(self):
        """No painel o texto alcança as duas contas. No login, só a do e-mail."""
        User.objects.filter(pk=self.raiz.pk).update(username=self.dono.email)
        for _ in range(10):
            self.login(self.dono.email)
        self.assertContains(self.login(self.dono.email, SENHA), "Muitas tentativas")
        self.assertEqual(self.login(EMAIL, SENHA).status_code, 302)
        self.client.logout()
        TentativaAcesso.objects.all().delete()
        for n in range(12):
            self.login(EMAIL)
            self.login(self.dono.email)
            self.assertEqual(self.login(self.dono.email, SENHA).status_code, 302)
            self.client.logout()
        TentativaAcesso.objects.all().delete()
        for _ in range(10):
            self.painel(self.dono.email)
        self.assertContains(self.login(EMAIL, SENHA), "Muitas tentativas")
        self.assertContains(self.login(self.dono.email, SENHA), "Muitas tentativas")

    def test_email_com_eszett_soma_com_o_nome_de_usuario(self):
        User.objects.filter(pk=self.raiz.pk).update(email="ana@straße.test")
        for n in range(5):
            self.login("ana@straße.test", f"errada-{n}")
            self.painel("raizadm", f"outra-{n}")
        self.assertContains(self.painel("raizadm", SENHA), "Muitas tentativas")

    def test_email_maior_que_a_coluna(self):
        """Com 269 letras: o PostgreSQL recusaria a gravação inteira."""
        longo = "a" * 60 + "@" + ".".join(["b" * 50] * 4) + ".test"
        longo = longo.replace("@", "a" * (269 - len(longo)) + "@")
        for tentar in (self.login, self.painel):
            self.assertEqual(tentar(longo).status_code, 200)
        tentativas.registrar(tentativas.SENHA, longo)
        self.assertEqual({len(c) for c in TentativaAcesso.objects.filter(
            tipo=tentativas.SENHA).values_list("chave", flat=True)}, {254})

    def test_acerto_dentro_da_plataforma_zera(self):
        for _ in range(2):
            for _ in range(9):
                self.assertEqual(tentativas.erro_na_senha(self.raiz, "errada"), "Senha incorreta.")
            self.assertEqual(tentativas.erro_na_senha(self.raiz, SENHA), "")

    def test_entrada_recusada_sem_dizer_a_conta(self):
        """Outro jeito de entrar pode falhar sem e-mail nem nome de usuário."""
        self.assertIsNone(authenticate(None, password="errada"))
        self.assertFalse(TentativaAcesso.objects.exists())

    def test_conta_sem_email_tambem_tem_limite(self):
        User.objects.filter(pk=self.raiz.pk).update(email="")
        self.raiz.refresh_from_db()
        for _ in range(10):
            self.assertEqual(tentativas.erro_na_senha(self.raiz, "errada"), "Senha incorreta.")
        self.assertEqual(tentativas.erro_na_senha(self.raiz, SENHA), tentativas.AVISO)

    def test_limite_dentro_da_plataforma_vale_para_envios_ao_mesmo_tempo(self):
        """Vários pedidos passam pela primeira conferência juntos: quem conta é a gravação."""
        with mock.patch.object(tentativas, "bloqueado", return_value=False):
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
