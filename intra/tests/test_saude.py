"""Página de saúde, sinais das tarefas, erros no painel e aviso por e-mail."""
import logging
import os
import subprocess
import sys
from datetime import timedelta
from io import StringIO
from smtplib import SMTPServerDisconnected
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import Permission
from django.core import mail
from django.db import DatabaseError
from django.test import SimpleTestCase, override_settings
from django.urls import path
from django.utils import timezone

from intra import correio, registro, saude
from intra.models import ErroDoSistema, SinalDoSistema

from .base import BaseReembolso
from .test_tarefas_do_dia import SEM_COPIA, ComTarefas

AVISA = override_settings(AVISO_DE_ERRO_EMAIL=["leo@example.test"], CSRF_TRUSTED_ORIGINS=["https://acme.example.test"])


# Fora da função: o log mostra a linha do programa em que o erro aconteceu.
DADO = "CPF 111.444.777-35 de dono@example.test"


def quebra(request, pk):
    raise ValueError(DADO)


urlpatterns = [path("quebra/<int:pk>/", quebra)]


class SaudeTest(BaseReembolso):
    def ver(self):
        resposta = self.client.get("/saude/")
        return resposta.status_code, resposta.content.decode()

    def test_so_diz_ok_ou_com_problema(self):
        self.assertEqual(self.ver(), (200, "ok"))
        saude.anotar("Lembretes", True, "certo")
        saude.anotar(saude.TODAS, True)
        self.assertEqual(self.ver(), (200, "ok"))
        saude.anotar("Lembretes", False, "#12")
        self.assertEqual(self.ver(), (503, "com problema"))
        saude.anotar("Lembretes", True, "certo")
        self.assertEqual(self.ver(), (200, "ok"))
        resposta = self.client.get("/saude/")
        self.assertIn("no-store", resposta["Cache-Control"])
        self.assertEqual(resposta.cookies, {})
        self.assertEqual(self.client.post("/saude/").status_code, 405)

    def test_tarefas_atrasadas(self):
        saude.anotar(saude.TODAS, True)
        saude.anotar("Lembretes", True)
        for horas, certo in ((29, 200), (31, 503)):
            SinalDoSistema.objects.update(ok_em=timezone.now() - timedelta(hours=horas))
            self.assertEqual(self.ver()[0], certo)
        SinalDoSistema.objects.filter(nome=saude.TODAS).delete()  # só o conjunto tem hora marcada
        self.assertEqual(self.ver()[0], 200)

    def test_banco_fora(self):
        with patch.object(saude, "problemas", side_effect=DatabaseError("x")):
            self.assertEqual(self.ver(), (503, "com problema"))

    def test_o_vigia_nao_enche_o_log(self):
        saude.anotar("Lembretes", False)
        with self.assertNoLogs("django.request", "ERROR"):
            self.ver()

    def test_quem_nao_completou_o_cadastro_tambem_ve(self):
        self.client.force_login(self.pessoa("novata"))
        self.assertEqual(self.ver(), (200, "ok"))


class PainelTest(BaseReembolso):
    LISTAS = ["/admin/intra/sinaldosistema/", "/admin/intra/errodosistema/"]

    def raiz(self):
        raiz = self.pessoa("raiz")
        raiz.is_staff = raiz.is_superuser = True
        raiz.save()
        return raiz

    def test_so_o_superusuario_ve(self):
        saude.registrar_erro("ValueError", "intra/x.py, em f")
        erro = ErroDoSistema.objects.get()
        tecnico = self.pessoa("tecnico")
        tecnico.is_staff = True
        tecnico.save()
        tecnico.user_permissions.set(Permission.objects.all())
        self.client.force_login(tecnico)
        enderecos = [*self.LISTAS, f"/admin/intra/errodosistema/{erro.pk}/change/", f"/admin/intra/errodosistema/{erro.pk}/delete/"]
        for endereco in enderecos:
            self.assertEqual(self.client.get(endereco).status_code, 403, endereco)
        self.client.post(enderecos[-1], {"post": "yes"})
        self.assertTrue(ErroDoSistema.objects.exists())
        self.assertNotContains(self.client.get("/admin/"), "Erros do sistema")
        for pessoa in (self.dono, self.chefe, self.financeiro):
            self.client.force_login(pessoa)
            for endereco in enderecos:
                self.assertEqual(self.client.get(endereco).status_code, 302, endereco)
        self.client.force_login(self.raiz())
        for endereco in enderecos:
            self.assertEqual(self.client.get(endereco).status_code, 200, endereco)
        self.client.post(enderecos[-1], {"post": "yes"})
        self.assertFalse(ErroDoSistema.objects.exists())

    def test_mostra_o_que_esta_bem_e_o_que_falta(self):
        self.client.force_login(self.raiz())
        lista = self.LISTAS[0]
        self.assertContains(self.client.get(lista), "ainda não rodou aqui")
        self.assertContains(self.client.get(lista), "defina AVISO_DE_ERRO_EMAIL")
        saude.anotar(saude.TODAS, True, "Todas rodaram.")
        saude.anotar("Lembretes", False, "Algum e-mail não saiu em #7.")
        with AVISA:
            resposta = self.client.get(lista)
        for texto in ("ainda não rodou aqui", "atrasadas", "defina AVISO_DE_ERRO_EMAIL"):
            self.assertNotContains(resposta, texto)
        self.assertContains(resposta, "Algum e-mail não saiu em #7.")
        self.assertContains(resposta, "icon-no.svg", 1)
        SinalDoSistema.objects.update(ok_em=timezone.now() - timedelta(days=3))
        self.assertContains(self.client.get(lista), "atrasadas")
        self.assertEqual(self.client.get("/admin/intra/sinaldosistema/add/").status_code, 403)


@AVISA
class ErroTest(BaseReembolso):
    def errar(self, **mais):
        saude.registrar_erro(**{"tipo": "ValueError", "onde": "intra/x.py, em f", "linha": 3, "rota": "quebra/<int:pk>/", **mais})

    def passou(self, **tempo):
        ErroDoSistema.objects.update(ultimo_em=timezone.now() - timedelta(**tempo))

    def test_avisa_uma_vez_e_conta_todas(self):
        self.errar()
        self.errar(vezes=4, linha=9)
        erro = ErroDoSistema.objects.get()
        self.assertEqual((erro.vezes, erro.linha, erro.rota), (5, 9, "quebra/<int:pk>/"))
        (carta,) = mail.outbox
        self.assertEqual(carta.to, ["leo@example.test"])
        for texto in ("ValueError", "intra/x.py, em f, linha 3", "/quebra/<int:pk>/", "https://acme.example.test"):
            self.assertIn(texto, carta.body)
        self.errar(tipo="KeyError")
        self.errar(onde="intra/y.py, em f")
        self.assertEqual(len(mail.outbox), 3)

    def test_avisa_de_novo_so_depois_de_calar_uma_semana_ou_de_resolvido(self):
        self.errar()
        self.passou(days=6)
        self.errar()
        self.assertEqual(len(mail.outbox), 1)
        self.passou(days=8)
        self.errar()
        self.assertEqual(len(mail.outbox), 2)
        ErroDoSistema.objects.all().delete()
        self.errar()
        self.assertEqual(len(mail.outbox), 3)

    def test_no_maximo_dez_por_dia(self):
        for n in range(12):
            self.errar(onde=f"intra/{n}.py, em f")
        self.assertEqual((len(mail.outbox), ErroDoSistema.objects.count()), (10, 12))
        ErroDoSistema.objects.exclude(avisado_em=None).update(avisado_em=timezone.now() - timedelta(days=2))
        self.errar(onde="intra/11.py, em f")
        self.assertEqual(len(mail.outbox), 11)

    def test_aviso_que_nao_sai_tenta_na_proxima_vez_e_nao_vira_erro(self):
        with patch.object(saude, "send_mail", side_effect=OSError("leo@example.test")), \
                self.assertLogs("intra", "WARNING") as log:
            self.errar()
        self.assertNotIn("leo@", "".join(log.output))
        self.assertNotIn("ERROR", "".join(log.output))
        self.assertIsNone(ErroDoSistema.objects.get().avisado_em)
        self.errar()
        self.assertEqual(len(mail.outbox), 1)

    def test_sem_endereco_ou_na_demonstracao_so_guarda(self):
        for ajuste in ({"AVISO_DE_ERRO_EMAIL": []}, {"DEMO": True}):
            with override_settings(**ajuste):
                self.errar()
        self.assertEqual(mail.outbox, [])
        self.assertIsNone(ErroDoSistema.objects.get().avisado_em)

    def test_com_o_banco_fora_avisa_uma_vez_por_hora(self):
        with patch.dict(saude._sem_banco, ultimo=None), patch.object(saude, "_guardar", side_effect=DatabaseError("x")), \
                patch.object(saude.empresa, "atual", side_effect=DatabaseError("x")):
            self.errar()
            self.errar(tipo="KeyError")
            self.assertEqual(len(mail.outbox), 1)
            saude._sem_banco["ultimo"] -= 3601
            self.errar()
        self.assertEqual(len(mail.outbox), 2)
        self.assertIn("não aceitou guardar", mail.outbox[0].body)


@AVISA
class DoLogAoAvisoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        registro._vistos.clear()
        self.addCleanup(registro._vistos.clear)
        self.aviso, self.saida = registro.AvisaErro(), StringIO()
        tela = logging.StreamHandler(self.saida)
        tela.setFormatter(registro.SemDados("{levelname} {message}", style="{"))
        for nome in ("intra", "django.request", "django.security.DisallowedHost"):
            quem = logging.getLogger(nome)
            self.addCleanup(setattr, quem, "disabled", quem.disabled)
            quem.disabled = False
            for h in (self.aviso, tela):
                quem.addHandler(h)
                self.addCleanup(quem.removeHandler, h)

    @override_settings(ROOT_URLCONF="intra.tests.test_saude")
    def test_erro_numa_tela_avisa_sem_dado_de_ninguem(self):
        self.client.raise_request_exception = False
        self.client.get("/quebra/98765/?q=segredo")
        erro = ErroDoSistema.objects.get()
        self.assertEqual((erro.tipo, erro.onde, erro.rota), ("ValueError", "intra/tests/test_saude.py, em quebra", "quebra/<int:pk>/"))
        tudo = mail.outbox[0].subject + mail.outbox[0].body + str(ErroDoSistema.objects.values())
        for dado in ("111.444", "dono@", "segredo", "98765"):
            self.assertNotIn(dado, tudo)
        self.assertIn("ValueError", self.saida.getvalue())
        for dado in ("111.444", "dono@"):
            self.assertNotIn(dado, self.saida.getvalue())

    def test_erro_anotado_sem_excecao(self):
        logging.getLogger("intra.docusign").error("Resposta: dono@example.test")
        erro = ErroDoSistema.objects.get()
        self.assertEqual((erro.tipo, erro.onde), ("Anotado no log", "intra/tests/test_saude.py, em test_erro_anotado_sem_excecao"))
        self.assertNotIn("dono@", mail.outbox[0].body)

    def test_robo_e_pagina_de_saude_nao_avisam(self):
        for nome in ("django.security.DisallowedHost", "django.request"):
            logging.getLogger(nome).error("x")
        logging.getLogger("intra").warning("x")
        self.assertFalse(ErroDoSistema.objects.exists())

    def test_o_mesmo_erro_em_seguida_vira_uma_gravacao(self):
        def errar():
            logging.getLogger("intra").error("x")

        for _ in range(5):
            errar()
        self.assertEqual(ErroDoSistema.objects.get().vezes, 1)
        with patch.object(registro.time, "monotonic", return_value=registro.time.monotonic() + 61):
            errar()
        self.assertEqual(ErroDoSistema.objects.get().vezes, 6)

    def test_muitos_erros_diferentes_nao_enchem_a_memoria(self):
        with patch.object(registro, "MAIS_ERROS", 2):
            self.assertEqual([registro.quantas(n) for n in "abc"], [1, 1, 0])

    def test_aviso_que_falha_nao_gera_outro(self):
        with patch.object(saude, "registrar_erro", side_effect=RuntimeError("x")) as registrar:
            registrar.__name__ = "registrar_erro"
            logging.getLogger("intra").error("x")
        self.assertEqual(registrar.call_count, 1)

    def test_erro_de_fora_do_sistema_aponta_quem_chamou(self):
        try:
            os.listdir("pasta/de/maria")
        except OSError:
            logging.getLogger("intra").exception("x")
        self.assertIn("test_erro_de_fora", ErroDoSistema.objects.get().onde)
        self.assertNotIn("maria", self.saida.getvalue().split("Traceback")[-1].split("os.listdir")[-1].split("\n", 1)[-1])


class FormatoTest(SimpleTestCase):
    def texto(self):
        try:
            try:
                raise KeyError("dono@example.test")
            except KeyError as primeiro:
                raise RuntimeError("PIX 123") from primeiro
        except RuntimeError:
            return registro.SemDados().formatException(sys.exc_info())

    def test_os_dois_erros_sem_o_texto(self):
        texto = self.texto()
        self.assertLess(texto.index("KeyError\n"), texto.index("RuntimeError", texto.index("Depois deste erro")))
        self.assertIn("in texto", texto)
        with override_settings(DEBUG=True):
            self.assertIn("RuntimeError: PIX 123", self.texto())

    def test_configuracao(self):
        from base import settings as projeto

        self.assertEqual(projeto.LOGGING["formatters"]["verbose"]["()"], "intra.registro.SemDados")
        self.assertEqual(projeto.LOGGING["handlers"]["aviso"]["()"], "intra.registro.AvisaErro")
        for quem in (projeto.LOGGING["root"], projeto.LOGGING["loggers"]["intra"]):
            self.assertIn("aviso", quem["handlers"])

    def test_valor_da_variavel(self):
        for valor, sai in (("", "[]"), ("a@x.test, b@x.test", "['a@x.test', 'b@x.test']"), ("a@x.test;b", "ImproperlyConfigured")):
            ambiente = {**os.environ, "AVISO_DE_ERRO_EMAIL": valor, "DJANGO_DEBUG": "True", "DATABASE_URL": "sqlite:///:memory:"}
            feito = subprocess.run(
                [sys.executable, "-c", "from base import settings; print(settings.AVISO_DE_ERRO_EMAIL)"],
                env=ambiente, capture_output=True, text=True, cwd=settings.BASE_DIR,
            )
            self.assertIn(sai, feito.stdout + feito.stderr, valor)


class TarefasTest(ComTarefas):
    @override_settings(AVISO_DE_ERRO_EMAIL=["leo@example.test"], **SEM_COPIA)
    def test_cada_tarefa_deixa_o_resultado(self):
        self.rodar()
        self.assertEqual(SinalDoSistema.objects.count(), 7)
        self.assertEqual((saude.problemas(), mail.outbox), ([], []))
        self.assertIn("não está configurada", SinalDoSistema.objects.get(nome="Cópia de segurança").texto)
        with patch("intra.lembretes._enviar", side_effect=RuntimeError("dono@example.test")):
            self.rodar("Com problema: Lembretes.")
            self.rodar("Com problema: Lembretes.")
        self.assertEqual(saude.problemas(), ["Lembretes", saude.TODAS])
        self.assertIn("deu erro (RuntimeError)", SinalDoSistema.objects.get(nome="Lembretes").texto)
        (carta,) = mail.outbox
        self.assertIn("tarefas_do_dia, em Lembretes", carta.body)
        self.rodar()
        self.assertEqual(saude.problemas(), [])

    def test_anotar_que_falha_nao_derruba_as_tarefas(self):
        with patch.object(SinalDoSistema.objects, "update_or_create", side_effect=DatabaseError("x")), \
                self.assertLogs("intra.saude", "WARNING"):
            self.assertIn("Sessões vencidas: apagadas", self.rodar())


class CorreioTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        novo = patch.dict(correio._ultimo, saiu=None, quando=0)
        novo.start()
        self.addCleanup(novo.stop)

    @override_settings(EMAIL_BACKEND="intra.correio.Correio")
    def test_servidor_de_email_fora_e_de_volta(self):
        smtp = "django.core.mail.backends.smtp.EmailBackend."
        enviar = lambda: mail.send_mail("a", "b", "de@example.test", ["para@example.test"])  # noqa: E731
        with patch(smtp + "open", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            enviar()
        self.assertEqual(saude.problemas(), [saude.EMAIL])

        def abrir(correio_):
            correio_.connection = mock_smtp
            return True

        mock_smtp = MagicMock()
        with patch(smtp + "open", abrir), patch(smtp + "_send", return_value=True):
            enviar()
        self.assertEqual(saude.problemas(), [])
        with patch(smtp + "open", abrir), patch(smtp + "_send", side_effect=SMTPServerDisconnected), \
                self.assertRaises(SMTPServerDisconnected):
            enviar()
        self.assertEqual(saude.problemas(), [saude.EMAIL])
