"""Comprovantes só com permissão, limite de tentativas e modo de demonstração."""
import os
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from intra import tentativas
from intra.models import PerfilSolicitante, TentativaAcesso

from .base import SENHA, S, BaseReembolso, User


class ComprovanteTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.sol = self.solicitacao()
        self.item = self.sol.itens.get()
        self.item.anexo.save("recibo.pdf", ContentFile(b"%PDF-1.4 teste"))
        self.url = reverse("intra:item_anexo", args=[self.item.pk])

    def test_so_abre_para_quem_pode_ver_o_pedido(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        for user, codigo in (
            (self.dono, 200),
            (self.chefe, 200),
            (self.financeiro, 200),
            (self.outro_gestor, 403),
            (self.colega, 403),
        ):
            with self.subTest(user.email):
                self.assertEqual(self.entrar(user).get(self.url).status_code, codigo)

    def test_telas_nao_mostram_o_endereco_do_arquivo(self):
        for user, rota in (
            (self.dono, "reembolso_detalhe_json"),
            (self.chefe, "reembolso_detalhe_gestor_json"),
            (self.chefe, "reembolso_anexos_json"),
        ):
            with self.subTest(rota):
                r = self.entrar(user).get(reverse(f"intra:{rota}", args=[self.sol.pk]))
                self.assertContains(r, self.url)
                self.assertNotContains(r, self.item.anexo.url)

    def test_arquivo_que_pode_ter_codigo_so_baixa(self):
        self.item.anexo.save("pagina.html", ContentFile(b"<script>1</script>"))
        r = self.entrar(self.dono).get(self.url)
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertEqual(r["Content-Type"], "application/octet-stream")

    def test_o_tipo_sai_do_conteudo_e_nao_do_nome(self):
        webp = b"RIFF\x0a\x00\x00\x00WEBPVP8 "  # o tamanho pode ter o byte da quebra de linha
        for nome, conteudo, tipo in (
            ("recibo.pdf", b"\x89PNG\r\n\x1a\nfoto", "image/png"), ("recibo.jpg", b"\n%PDF-1.4 x", "application/pdf"),
            ("sem_extensao", b"\xff\xd8\xff\xe0foto", "image/jpeg"), ("a.png", b"GIF89afoto", "image/gif"),
            ("a.html", webp, "image/webp"), ("a.pdf", b"<script>1</script>", ""), ("a.png", b"<svg/>", ""),
            ("b.webp", b"RIFF\x04\x00\x00\x00WAVE", ""), ("a.jpg", b"BM foto", ""), ("vazio.pdf", b"", ""),
        ):
            with self.subTest(nome, tipo=tipo):
                self.item.anexo.save(nome, ContentFile(conteudo))
                r = self.entrar(self.chefe).get(self.url)
                self.assertEqual(r["Content-Type"], tipo or "application/octet-stream")
                self.assertEqual(r["Content-Disposition"].split(";")[0], "inline" if tipo else "attachment")
                self.assertEqual(r["X-Content-Type-Options"], "nosniff")
                self.assertEqual(b"".join(r.streaming_content), conteudo)

    def test_arquivo_que_sumiu_da_404(self):
        self.item.anexo.storage.delete(self.item.anexo.name)
        self.assertEqual(self.entrar(self.dono).get(self.url).status_code, 404)


class TentativasTest(BaseReembolso):
    def login(self, senha, email=None):
        return self.client.post(
            "/login/", {"email": email or self.dono.email, "password": senha}
        )

    def errar(self, vezes=10):
        for _ in range(vezes):
            self.login("errada")

    def test_bloqueia_mesmo_com_a_senha_certa_e_so_aquela_conta(self):
        self.errar()
        self.assertContains(self.login(SENHA), "Muitas tentativas")
        self.assertEqual(self.login(SENHA, self.colega.email).status_code, 302)

    def test_maiusculas_nao_escapam_do_limite(self):
        self.errar()
        self.assertEqual(self.login(SENHA, self.dono.email.upper()).status_code, 200)

    def test_admin_tambem_bloqueia(self):
        User.objects.filter(pk=self.dono.pk).update(is_staff=True, is_superuser=True)
        dados = {"username": self.dono.email, "password": "errada"}
        for _ in range(10):
            self.client.post("/admin/login/", dados)
        r = self.client.post("/admin/login/", {**dados, "password": SENHA})
        self.assertEqual(r.status_code, 200)

    def test_nove_erros_nao_bloqueiam_e_o_acerto_zera(self):
        self.errar(9)
        self.assertEqual(self.login(SENHA).status_code, 302)
        self.assertEqual(TentativaAcesso.objects.filter(tipo=tentativas.SENHA).count(), 0)

    def test_o_bloqueio_acaba_mesmo_se_o_ataque_continua(self):
        self.errar(15)
        self.assertEqual(TentativaAcesso.objects.filter(tipo=tentativas.SENHA, chave=self.dono.email).count(), 10)
        TentativaAcesso.objects.update(criada_em=timezone.now() - timedelta(minutes=16))
        self.assertEqual(self.login(SENHA).status_code, 302)

    def test_vale_para_trocar_a_senha_no_perfil(self):
        self.entrar(self.dono)
        dados = {
            "trocar_senha": "1",
            "senha_atual": "errada",
            "nova_senha": "outra-senha-boa-77",
            "confirmar_senha": "outra-senha-boa-77",
        }
        for _ in range(10):
            self.client.post("/meu-perfil/", dados)
        self.client.post("/meu-perfil/", {**dados, "senha_atual": SENHA})
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))

    def test_vale_para_a_assinatura(self):
        sol = self.aprovada(pago=True, aprovado_por_gestor=self.chefe)
        self.entrar(self.dono)
        url = reverse("intra:reembolso_assinar", args=[sol.pk])
        for _ in range(10):
            self.client.post(url, {"aceite": "on", "senha": "errada"})
        r = self.client.post(url, {"aceite": "on", "senha": SENHA})
        self.assertContains(r, "Muitas tentativas")

    def test_link_de_senha_tem_limite_sem_revelar(self):
        respostas = [
            self.client.post("/esqueceu-acesso/", {"email": self.dono.email}) for _ in range(7)
        ]
        self.assertEqual(len(mail.outbox), tentativas.LIMITES[tentativas.LINK])
        self.assertEqual({r.context["pedido"] for r in respostas}, {True})


class DemonstracaoTest(TestCase):
    def semear(self):
        with patch.dict(os.environ, {"DEMO_SENHA": SENHA}):
            call_command("semear_demo", stdout=StringIO())

    def test_nao_roda_fora_da_demonstracao(self):
        with self.assertRaises(CommandError):
            self.semear()

    @override_settings(DEMO=True)
    def test_cria_uma_vez_e_todos_entram(self):
        self.semear()
        self.semear()
        self.assertEqual((User.objects.count(), S.objects.count()), (4, 10))
        self.assertEqual(S.objects.filter(concluido=True).count(), 4)
        self.assertFalse(User.objects.filter(is_staff=True).exists())
        for nome, tela in (
            ("ana", "meus-reembolsos"),
            ("bruno", "aprovar-reembolsos"),
            ("carla", "dashboard"),
        ):
            with self.subTest(nome):
                r = self.client.post(
                    "/login/", {"email": f"{nome}@empresa.example", "password": SENHA}
                )
                self.assertEqual(r.status_code, 302)
                self.assertContains(self.client.get(f"/{tela}/"), "dados fictícios")
                self.client.post("/logout/")

    @override_settings(DEMO=True)
    def test_demonstracao_antiga_recebe_cpf_que_o_formulario_aceita(self):
        self.semear()
        PerfilSolicitante.objects.update(cpf_pix="000.000.000-00")
        S.objects.update(pix_cpf="000.000.000-00")
        self.semear()
        self.assertEqual({p.cpf_pix for p in PerfilSolicitante.objects.all()}, {"123.456.789-09"})
        self.assertEqual({p.pix_cpf for p in S.objects.filter(pago=False)}, {"123.456.789-09"})
        self.assertEqual({p.pix_cpf for p in S.objects.filter(pago=True)}, {"000.000.000-00"})

    @override_settings(DEMO=True)
    def test_visitante_nao_tranca_a_demonstracao(self):
        """Todas as contas têm a mesma senha: dez e-mails errados não podem bloqueá-la."""
        self.semear()
        for n in range(12):
            self.client.post("/login/", {"email": f"visitante{n}@example.test", "password": SENHA})
        r = self.client.post("/login/", {"email": "ana@empresa.example", "password": SENHA})
        self.assertEqual(r.status_code, 302)

    @override_settings(DEMO=True)
    def test_nao_aceita_cadastro(self):
        self.client.post("/esqueceu-acesso/", {"email": "novo@example.test"})
        self.assertEqual(User.objects.count(), 0)
        self.assertContains(self.client.get("/login/"), "dados fictícios")
