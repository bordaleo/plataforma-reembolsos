"""A mesma senha testada em muitas contas para de entrar em qualquer uma."""
import re
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from intra import tentativas
from intra.models import TentativaAcesso

from .base import SENHA, BaseReembolso, User

BLOQUEADA = "esta senha foi bloqueada"
NOVA = "outra-senha-forte-7"


class SenhaRepetidaTest(BaseReembolso):
    def login(self, senha, email):
        return self.client.post("/login/", {"email": email, "password": senha})

    def espalhar(self, senha=SENHA, vezes=10, inicio=0):
        for n in range(inicio, inicio + vezes):
            self.login(senha, f"alvo{n}@example.test")

    def repetidas(self):
        return TentativaAcesso.objects.filter(tipo=tentativas.REPETIDA)

    def envelhecer(self, **tempo):
        self.repetidas().update(criada_em=timezone.now() - timedelta(**tempo))

    def test_nove_contas_nao_bloqueiam_e_dez_bloqueiam(self):
        self.espalhar(vezes=9)
        self.assertEqual(self.login(SENHA, self.dono.email).status_code, 302)
        self.client.logout()
        self.espalhar(vezes=1, inicio=9)
        self.assertContains(self.login(SENHA, self.dono.email), BLOQUEADA)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_contas_que_existem_tambem_contam(self):
        pessoas = [self.dono, self.chefe, self.outro_gestor, self.colega, self.financeiro]
        for pessoa in pessoas:
            self.login(NOVA, pessoa.email)
        self.espalhar(NOVA, vezes=5)
        self.assertTrue(tentativas.senha_bloqueada(NOVA))

    def test_mesma_conta_soma_uma_vez(self):
        for email in ("a@example.test", "A@Example.test") * 4:
            self.login(SENHA, email)
            self.client.post("/admin/login/", {"username": email, "password": SENHA})
        self.assertEqual(self.repetidas().count(), 1)

    def test_pedidos_ao_mesmo_tempo_nao_passam_do_limite(self):
        # Quem passou pela conferência antes do bloqueio chega aqui com a senha já bloqueada.
        for n in range(11):
            tentativas._registrar_repetida(tentativas.marca_do_par(SENHA, f"alvo{n}@example.test"))
        self.assertEqual(self.repetidas().count(), 10)

    def test_linhas_iguais_gravadas_juntas_contam_uma_conta(self):
        par = tentativas.marca_do_par(SENHA, "a@example.test")
        for _ in range(12):
            TentativaAcesso.objects.create(tipo=tentativas.REPETIDA, chave=par)
        self.assertFalse(tentativas.senha_bloqueada(SENHA))

    def test_outra_senha_continua_entrando(self):
        self.espalhar("senha-qualquer-1")
        self.assertEqual(self.login(SENHA, self.dono.email).status_code, 302)

    def test_resposta_igual_com_senha_certa_errada_ou_conta_inexistente(self):
        self.colega.set_password(NOVA)
        self.colega.save()
        self.espalhar()
        telas = set()
        with mock.patch.object(User, "check_password") as conferir:
            for email in (self.dono.email, self.colega.email, self.financeiro.email, "x@example.test"):
                corpo = self.login(SENHA, email).content.decode()
                corpo = re.sub(r"csrfmiddlewaretoken.*?>", "", corpo)
                telas.add(corpo.replace(email, ""))
        self.assertEqual(len(telas), 1)
        self.assertIn("fale com o administrador", telas.pop())
        conferir.assert_not_called()

    def test_vale_no_painel_admin(self):
        User.objects.filter(pk=self.dono.pk).update(is_staff=True, is_superuser=True)
        for n in range(10):
            self.client.post("/admin/login/", {"username": f"alvo{n}", "password": SENHA})
        for nome in (self.dono.email, self.dono.username):
            r = self.client.post("/admin/login/", {"username": nome, "password": SENHA})
            self.assertContains(r, BLOQUEADA)
        self.assertContains(self.login(SENHA, self.colega.email), BLOQUEADA)

    def test_admin_avisa_da_espera_e_do_erro_comum(self):
        for n in range(11):
            r = self.client.post("/admin/login/", {"username": "alvo", "password": f"errada-{n}"})
            self.assertEqual(tentativas.AVISO in r.content.decode(), n >= 9)

    def test_troca_no_servidor_devolve_o_acesso(self):
        """A saída descrita no README para o administrador que ficou de fora."""
        User.objects.filter(pk=self.dono.pk).update(is_staff=True, is_superuser=True)
        self.espalhar()
        with mock.patch("getpass.getpass", return_value=NOVA):
            call_command("changepassword", self.dono.username, stdout=StringIO())
        r = self.client.post("/admin/login/", {"username": self.dono.username, "password": NOVA})
        self.assertEqual(r.status_code, 302)

    def test_entrar_no_admin_pelo_nome_de_usuario_nao_conta_como_erro(self):
        User.objects.filter(pk=self.dono.pk).update(is_staff=True, is_superuser=True)
        r = self.client.post(
            "/admin/login/", {"username": self.dono.username, "password": SENHA}
        )
        self.assertEqual(r.status_code, 302)
        self.assertEqual(TentativaAcesso.objects.count(), 0)

    def test_bloqueio_acaba_em_24_horas_mesmo_sob_ataque(self):
        self.espalhar(vezes=15)
        self.assertEqual(self.repetidas().count(), 10)
        self.envelhecer(hours=23, minutes=59)
        self.assertContains(self.login(SENHA, self.dono.email), BLOQUEADA)
        self.envelhecer(hours=24, minutes=1)
        self.assertEqual(self.login(SENHA, self.dono.email).status_code, 302)

    def test_login_certo_nao_apaga_a_contagem(self):
        self.espalhar(vezes=9)
        self.login(SENHA, self.dono.email)
        self.assertEqual(self.repetidas().count(), 9)

    def test_limpeza_respeita_a_janela_de_cada_tipo(self):
        agora = timezone.now()
        for tipo, idade in (
            (tentativas.SENHA, timedelta(minutes=16)),
            (tentativas.LINK, timedelta(minutes=16)),
            (tentativas.LINK, timedelta(minutes=14)),
            (tentativas.REPETIDA, timedelta(hours=23)),
            (tentativas.REPETIDA, timedelta(hours=25)),
        ):
            TentativaAcesso.objects.create(tipo=tipo, chave="velha", criada_em=agora - idade)
        tentativas.registrar(tentativas.SENHA, "novo@example.test")
        self.assertCountEqual(
            TentativaAcesso.objects.filter(chave="velha").values_list("tipo", flat=True),
            [tentativas.LINK, tentativas.REPETIDA],
        )

    def test_nao_guarda_a_senha_nem_o_email(self):
        self.login(SENHA, "alvo@example.test")
        chave = self.repetidas().get().chave
        self.assertRegex(chave, r"^[0-9a-f]{64}$")
        with self.settings(SECRET_KEY="outra-chave-de-teste"):
            self.assertNotEqual(chave, tentativas.marca_do_par(SENHA, "alvo@example.test"))

    def test_conferir_custa_uma_consulta(self):
        with self.assertNumQueries(1):
            tentativas.senha_bloqueada(SENHA)

    def test_link_do_email_recusa_a_senha_bloqueada(self):
        self.espalhar(NOVA)
        uid = urlsafe_base64_encode(force_bytes(self.dono.pk))
        token = default_token_generator.make_token(self.dono)
        pagina = self.client.get(f"/redefinir-senha/{uid}/{token}/", follow=True)
        caminho = pagina.request["PATH_INFO"]
        r = self.client.post(caminho, {"new_password1": NOVA, "new_password2": NOVA})
        self.assertContains(r, "Esta senha está bloqueada por segurança")
        self.client.post(caminho, {"new_password1": "mais-uma-boa-5", "new_password2": "mais-uma-boa-5"})
        self.assertEqual(self.login("mais-uma-boa-5", self.dono.email).status_code, 302)

    def test_quem_ja_entrou_troca_a_senha_bloqueada_no_perfil(self):
        self.espalhar()
        self.espalhar("proibida-tambem-3")
        self.entrar(self.financeiro)
        dados = {"trocar_senha": "1", "senha_atual": SENHA}
        r = self.client.post(
            "/meu-perfil/",
            {**dados, "nova_senha": "proibida-tambem-3", "confirmar_senha": "proibida-tambem-3"},
        )
        self.assertContains(r, "Esta senha está bloqueada por segurança")
        self.client.post("/meu-perfil/", {**dados, "nova_senha": NOVA, "confirmar_senha": NOVA})
        self.financeiro.refresh_from_db()
        self.assertTrue(self.financeiro.check_password(NOVA))

    def test_validador_aceita_senha_livre(self):
        validate_password(NOVA, self.dono)
        self.espalhar(NOVA)
        with self.assertRaises(ValidationError):
            validate_password(NOVA, self.dono)
