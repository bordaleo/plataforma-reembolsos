"""Página de saúde, sinais das tarefas, erros no painel e aviso por e-mail."""
import errno
import logging
import os
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import timedelta
from io import StringIO
from smtplib import SMTPDataError, SMTPRecipientsRefused, SMTPSenderRefused, SMTPServerDisconnected
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.models import Permission
from django.core import mail
from django.db import DatabaseError
from django.test import SimpleTestCase, override_settings
from django.urls import path
from django.utils import timezone

from intra import correio, lembretes, registro, saude
from intra.enderecos import SemTela
from intra.forms import EsqueceuAcessoForm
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
        quem = logging.getLogger("django.request")
        self.addCleanup(setattr, quem, "disabled", quem.disabled)
        quem.disabled = False
        with self.assertNoLogs("django.request", "ERROR"):
            self.ver()

    def test_quem_nao_completou_o_cadastro_tambem_ve(self):
        self.client.force_login(get_user_model().objects.create_user("novata"))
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
        self.errar(rota="outra/")  # no código do sistema, o lugar já diz qual é o defeito
        self.assertEqual(ErroDoSistema.objects.count(), 3)
        for rota in ("admin/a/", "admin/b/"):
            self.errar(onde="admin/options.py, em get", rota=rota)
        self.assertEqual(ErroDoSistema.objects.count(), 5)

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
        self.assertEqual([n for n, carta in enumerate(mail.outbox) if "Já saíram 10 avisos" in carta.body], [9])
        ErroDoSistema.objects.exclude(avisado_em=None).update(avisado_em=timezone.now() - timedelta(days=2))
        self.errar(onde="intra/11.py, em f")
        self.assertEqual(len(mail.outbox), 11)

    def test_erro_que_volta_num_dia_cheio_avisa_quando_couber(self):
        self.errar()
        ErroDoSistema.objects.update(ultimo_em=timezone.now() - timedelta(days=8), avisado_em=timezone.now() - timedelta(days=8))
        for n in range(10):
            self.errar(onde=f"intra/{n}.py, em f")
        self.errar()
        self.assertEqual(len(mail.outbox), 11)
        ErroDoSistema.objects.exclude(avisado_em=None).update(avisado_em=timezone.now() - timedelta(days=2))
        self.errar()
        self.assertEqual(len(mail.outbox), 12)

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
                patch.object(saude.empresa, "atual", side_effect=DatabaseError("x")), self.assertLogs("intra.saude", "WARNING"):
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
        vezes = []

        def registrar(*args):  # função comum: o Mock daria outro erro antes de chegar aqui
            vezes.append(args)
            if len(vezes) < 5:
                raise RuntimeError("x")

        with patch.object(saude, "registrar_erro", registrar):
            logging.getLogger("intra").error("x")
        self.assertEqual(len(vezes), 1)
        self.assertIn("Falha em segundo plano: registrar", self.saida.getvalue())

    def test_erro_dentro_do_django_aponta_onde_nasceu(self):
        self.client.raise_request_exception = False
        raiz = PainelTest.raiz(self)
        self.client.force_login(raiz)
        for lista in ("centrocusto", "programa"):
            with patch("django.contrib.admin.options.ModelAdmin.get_changelist_instance", autospec=True, side_effect=lambda *a: 1 / 0), \
                    patch.object(registro, "_do_sistema", return_value=False):
                self.client.get(f"/admin/intra/{lista}/")
        self.assertEqual(ErroDoSistema.objects.count(), 2)
        self.assertNotIn("inner", ErroDoSistema.objects.first().onde)

    def test_endereco_pessoal_no_log(self):
        self.client.raise_request_exception = False
        with patch("django.contrib.auth.views.PasswordResetConfirmView.get_user", side_effect=ValueError(DADO)):
            resposta = self.client.get("/redefinir-senha/MQ/abc123-segredo/")
        self.assertEqual(resposta.status_code, 500)
        for fim in ("/)", "/ x/", "%0Ax/y", "//"):  # endereço colado com algo a mais: a tela não abre
            self.assertEqual(self.client.get(f"/redefinir-senha/MQ/abc123-segredo{fim}").status_code, 404)
        with patch("django.contrib.sessions.middleware.SessionMiddleware.process_request", side_effect=DatabaseError("x")):
            self.assertEqual(self.client.get("/redefinir-senha/MQ/abc123-segredo/").status_code, 500)
        self.assertEqual(self.saida.getvalue().count("/redefinir-senha...\n"), 6)
        logging.getLogger("django.request").warning("Not Found: %s", "/redefinir-senha/MQ/a\nsegredo")
        self.assertNotIn("segredo", self.saida.getvalue())
        codigo = default_token_generator.make_token(get_user_model().objects.create_user("quem"))
        for comeco in ("/redefinir-senha%252FMQ%252F", "/redefinir%20-senha/MQ/", "/redefinir%252Dsenha/MQ/", "/MQ/", "/x-"):
            self.assertEqual(self.client.get(f"{comeco}{codigo}/").status_code, 404)
        self.assertNotIn(codigo.partition("-")[2], self.saida.getvalue())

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
        self.assertEqual(SinalDoSistema.objects.count(), 9)
        self.assertEqual((saude.problemas(), mail.outbox), ([], []))
        self.assertIn("não está configurada", SinalDoSistema.objects.get(nome="Cópia de segurança").texto)
        with patch("intra.lembretes._enviar", side_effect=RuntimeError("dono@example.test")):
            self.rodar("Com problema: Lembretes.")
            self.rodar("Com problema: Lembretes.")
        self.assertEqual(saude.problemas(), ["Lembretes", saude.TODAS])
        self.assertNotIn("dono@", str(SinalDoSistema.objects.values()))
        self.assertIn("deu erro (RuntimeError)", SinalDoSistema.objects.get(nome="Lembretes").texto)
        (carta,) = mail.outbox
        self.assertIn("tarefas_do_dia, em Lembretes", carta.body)
        self.rodar()
        self.assertEqual(saude.problemas(), [])

    def test_anotar_que_falha_nao_derruba_as_tarefas(self):
        with patch.object(SinalDoSistema.objects, "update_or_create", side_effect=DatabaseError("x")), \
                self.assertLogs("intra.saude", "WARNING"):
            self.assertIn("Sessões vencidas: apagadas", self.rodar())


    def test_o_que_depende_de_alguem_nao_deixa_o_vigia_em_alarme(self):
        for _ in range(2):  # o de ontem e o de hoje
            with patch("intra.lembretes._enviar", return_value=(0, {7: {"a@example.test"}}, [])):
                self.rodar("Com problema: Lembretes.")
            self.assertEqual(saude.problemas(), [])
        self.assertIn("#7", SinalDoSistema.objects.get(nome="Lembretes").texto)
        for pagos, ruins in (
            (([], [7], [], [9], []), []), (([], [7], [8], [], []), ["Pagamentos programados", saude.TODAS]),
        ):
            with patch("intra.decisoes.pagar_programados", return_value=pagos):
                self.rodar("Com problema: Pagamentos programados.")
            self.assertEqual(saude.problemas(), ruins)
        for provedor, ruins in (("docusign", []), ("interno", ["Assinaturas não pedidas", saude.TODAS])):
            with patch("intra.decisoes.pedir_assinaturas_que_faltam", return_value=(0, [], [7], [])), \
                    override_settings(ASSINATURA_PROVEDOR=provedor):
                self.rodar("Com problema: Assinaturas não pedidas.")
            self.assertEqual(saude.problemas(), ruins)

    def test_defeito_nos_lembretes_nao_parece_endereco_errado(self):
        sol = self.sem_assinar()
        with patch("intra.assinaturas.signatarios", side_effect=DatabaseError("x")), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Lembretes.")
        self.assertIn(f"Lembretes: 0 pedido(s) com e-mail enviado. Deu erro em #{sol.pk}.", saida)
        self.assertEqual(saude.problemas(), ["Lembretes", saude.TODAS])

    def test_nenhum_lembrete_sai(self):
        for sairam, falhas, pessoas, ruins in (
            (0, 9, 9, []), (1, 10, 10, []), (0, 10, 2, []), (0, 10, 3, ["Lembretes", saude.TODAS]),
            (0, 4, 10, ["Lembretes", saude.TODAS]),
        ):
            falharam = {pk: set() for pk in range(falhas)}
            for n in range(max(falhas, pessoas)):
                falharam[n % falhas].add(f"{n % pessoas}@example.test")
            with patch("intra.lembretes._enviar", return_value=(sairam, falharam, [])):
                self.rodar("Com problema: Lembretes.")
            self.assertEqual(saude.problemas(), ruins)

    def test_aviso_de_rascunho_que_nao_sai_aparece(self):
        sol = self.solicitacao(status="RASCUNHO", rascunho_em=timezone.now() - timedelta(days=400))
        with patch("intra.emails.send_mail", side_effect=OSError("x")), self.assertLogs("intra", "ERROR"):
            self.assertIn(f"Algum e-mail não saiu em #{sol.pk}.", self.rodar("Com problema: Lembretes."))
        self.assertEqual(saude.problemas(), [])

    def test_muitos_pedidos_da_mesma_pessoa_nao_sao_o_servico_parado(self):
        pedidos = [self.sem_assinar() for _ in range(10)]
        recusa = SMTPRecipientsRefused({"x@example.test": (550, b"5.1.1 no such user")})
        with patch("intra.assinaturas.send_mail", side_effect=recusa), self.assertLogs("intra", "ERROR"):
            self.rodar("Com problema: Lembretes.")
        self.assertEqual(saude.problemas(), [])
        for n, sol in enumerate(pedidos):
            dono = get_user_model().objects.create_user(f"p{n}", f"p{n}@example.test")
            type(sol).objects.filter(pk=sol.pk).update(user=dono, assinatura_pedida_em=None)
        with patch("intra.assinaturas.send_mail", side_effect=recusa), self.assertLogs("intra", "ERROR"):
            self.rodar("Com problema: Lembretes.")
        self.assertEqual(saude.problemas(), ["Lembretes", saude.TODAS])

    def donos(self, *pedidos):
        """Um dono diferente para cada pedido. O gestor continua o mesmo."""
        for sol in pedidos:
            dono = get_user_model().objects.create_user(f"d{sol.pk}", f"d{sol.pk}@example.test")
            type(sol).objects.filter(pk=sol.pk).update(user=dono)

    def test_caixa_que_nao_existe_e_tentada_tres_vezes_e_nao_segura_os_outros(self):
        presos = [self.sem_assinar() for _ in range(12)]
        outro = self.sem_assinar()
        self.donos(outro)
        mandados = []

        def mandar(assunto, texto, de, para):
            mandados.extend(para)
            if para[0] in (self.dono.email, self.chefe.email):
                raise SMTPRecipientsRefused({para[0]: (550, b"5.1.1 no such user")})

        with patch("intra.assinaturas.send_mail", mandar), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Lembretes.")
        self.assertEqual(sorted(mandados), sorted([self.dono.email, self.chefe.email] * 3 + [f"d{outro.pk}@example.test"]))
        self.assertIn("1 pedido(s) com e-mail enviado.", saida)
        self.assertIn(f"#{presos[-1].pk}", saida)
        self.assertEqual(saude.problemas(), [])

    def test_falha_passageira_nao_tira_os_outros_lembretes_da_pessoa(self):
        """Doze pedidos, donos diferentes, o mesmo gestor, e todas as caixas boas."""
        for caso, recusadas, perde in (
            ("a primeira ao gestor", lambda para, vez, total: para == self.chefe.email and vez == 1, 1),
            ("a primeira da execução", lambda para, vez, total: total == 1, 1),
            ("duas, uma sai, duas, uma sai", lambda para, vez, total: para == self.chefe.email and vez % 3, 8),
        ):
            pedidos = [self.sem_assinar() for _ in range(12)]
            self.donos(*pedidos)
            for dia in range(2):  # na semana seguinte, de novo
                type(pedidos[0]).objects.filter(pk__in=[p.pk for p in pedidos]).update(assinatura_pedida_em=None)
                tentados, saidos = [], []

                def mandar(assunto, texto, de, para):
                    tentados.extend(para)  # noqa: B023
                    if recusadas(para[0], tentados.count(para[0]), len(tentados)):  # noqa: B023
                        raise SMTPRecipientsRefused({para[0]: (451, b"4.3.0 try later")})
                    saidos.extend(para)  # noqa: B023

                with self.subTest(caso, dia=dia), patch("intra.assinaturas.send_mail", mandar), \
                        self.assertLogs("intra", "ERROR"):
                    lembretes._enviar(SemTela(), 300, 10)
                    self.assertEqual((len(tentados), len(saidos)), (24, 24 - perde))
                    self.assertGreaterEqual(saidos.count(self.chefe.email), 12 - perde)
            type(pedidos[0]).objects.filter(pk__in=[p.pk for p in pedidos]).update(concluido=True)

    def test_servico_parado_acusa_mesmo_com_uma_pessoa_na_frente(self):
        for _ in range(30):
            self.sem_assinar()
        self.donos(*[self.sem_assinar() for _ in range(5)])
        recusa = SMTPRecipientsRefused({"x@example.test": (550, b"relay not permitted")})
        with patch("intra.assinaturas.send_mail", side_effect=recusa), self.assertLogs("intra", "ERROR"):
            self.rodar("Com problema: Lembretes.")
        self.assertEqual(saude.problemas(), ["Lembretes", saude.TODAS])

    def test_quando_desiste(self):
        """Com 2 seguidas. Um que sai zera a conta, e defeito também conta, um por pedido."""
        for _ in range(5):
            self.sem_assinar()
        nao, sim = (False, {"a@x.test"}), (True, set())
        for respostas, chamadas in (
            ([nao, (False, {"b@x.test"})], 2), ([nao, nao, nao, nao, nao], 5), ([nao, sim, (False, {"b@x.test"}), sim, sim], 5),
            ([RuntimeError, RuntimeError], 2),
        ):
            with patch.object(lembretes, "_lembrar_assinatura", side_effect=respostas) as mandar, \
                    patch.object(lembretes.logger, "exception"):
                lembretes._enviar(None, desiste=2)
            self.assertEqual(mandar.call_count, chamadas)

    def test_rascunho_conta_as_falhas_da_mesma_pessoa(self):
        for pedidos, avisos in ((2, 1), (1, 0)):
            for _ in range(pedidos):
                self.sem_assinar()
            S = type(self.solicitacao(status="RASCUNHO", rascunho_em=timezone.now() - timedelta(days=400)))
            S.objects.update(assinatura_pedida_em=None, aviso_tentado_em=None)
            with patch("intra.assinaturas.send_mail", side_effect=OSError("x")), \
                    patch("intra.emails.send_mail", side_effect=OSError("x")) as avisar, self.assertLogs("intra", "ERROR"):
                saida = self.rodar("Com problema: Lembretes.")
            self.assertEqual(avisar.call_count, avisos)
        for rascunho in S.objects.filter(status="RASCUNHO"):
            self.assertIn(f"#{rascunho.pk}", saida)

    def test_rascunho_que_sai_zera_a_conta(self):
        for _ in range(5):
            self.solicitacao(status="RASCUNHO", rascunho_em=timezone.now() - timedelta(days=400))
        erro = OSError("x")
        for respostas, tentativas in ((erro, 3), ([erro, erro, 1, erro, erro], 5)):
            type(self.solicitacao()).objects.update(aviso_tentado_em=None)
            with patch("intra.emails.send_mail", side_effect=respostas) as avisar, self.assertLogs("intra", "ERROR"):
                lembretes._enviar(SemTela(), 300, 10)
            self.assertEqual(avisar.call_count, tentativas)

    @override_settings(AVISO_DE_ERRO_EMAIL=["leo@example.test"])
    def test_pendencia_de_todo_dia_nao_cala_o_aviso_da_falha(self):
        with patch("intra.decisoes.pagar_programados", return_value=([], [7], [], [], [])):
            self.rodar("Com problema: Pagamentos programados.")
        with patch("intra.decisoes.pagar_programados", side_effect=RuntimeError("x")):
            self.rodar("Com problema: Pagamentos programados.")
        self.assertEqual(
            [carta.subject.partition(": ")[2] for carta in mail.outbox], ["Tarefa pendente", "Tarefa com problema"])

    def test_um_endereco_errado_no_pagamento_nao_e_falha(self):
        sol = self.agendada()
        with patch("intra.assinaturas.send_mail", side_effect=OSError("x")), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Pagamentos programados.")
        self.assertIn(f"1 marcado(s) como pago(s). Algum e-mail não saiu em #{sol.pk}.", saida)
        self.assertNotIn("avise por outro meio", saida)
        self.assertEqual(saude.problemas(), [])

    def test_primeira_vez_que_morre_no_meio(self):
        with patch("intra.management.commands.tarefas_do_dia.Command.copia", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.rodar()
        self.assertEqual(saude.problemas(), [saude.TODAS])
        self.rodar()
        self.assertEqual(saude.problemas(), [])
        with patch("intra.management.commands.tarefas_do_dia.Command.copia", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.rodar()
        self.assertEqual(saude.problemas(), [])  # o atraso de 30 horas pega este

    def test_sem_as_tabelas_da_saude_as_tarefas_rodam(self):
        sol = self.agendada()
        with patch.object(SinalDoSistema.objects, "filter", side_effect=DatabaseError("x")), \
                patch.object(SinalDoSistema.objects, "update_or_create", side_effect=DatabaseError("x")), \
                self.assertLogs("intra.saude", "WARNING"):
            self.assertIn("Sessões vencidas: apagadas", self.rodar())
        sol.refresh_from_db()
        self.assertTrue(sol.pago)

    def test_o_conjunto_fica_gravado_mesmo_se_o_teste_do_servidor_quebrar(self):
        with patch("intra.correio.testar", side_effect=RuntimeError("x")), self.assertRaises(RuntimeError):
            self.rodar()
        self.assertEqual(SinalDoSistema.objects.get(nome=saude.TODAS).texto, "Todas rodaram.")

    def test_testa_o_servidor_de_email(self):
        for aceitou, texto in ((True, "Servidor de e-mail: aceita envios."), (False, "NÃO respondeu"), (None, "")):
            with patch("intra.correio.testar", return_value=aceitou):
                saida = self.rodar()
            self.assertIn(texto, saida)
        self.assertNotIn("Servidor de e-mail", saida)


@override_settings(EMAIL_BACKEND="intra.correio.Correio", DEFAULT_FROM_EMAIL="Acme <de@example.test>")
class CorreioTest(BaseReembolso):
    SMTP = "django.core.mail.backends.smtp.EmailBackend."

    def setUp(self):
        super().setUp()
        self.servidor = MagicMock()
        self.servidor.mail.return_value = (250, b"ok")

        def abrir(correio_):
            correio_.connection = self.servidor
            return True

        no_ar = patch(self.SMTP + "open", abrir)
        no_ar.start()
        self.addCleanup(no_ar.stop)

    def enviar(self, erro=None, onde="_send"):
        troca = {"side_effect": erro} if erro else {"return_value": True}
        with patch(self.SMTP + onde, **troca):
            try:
                mail.send_mail("a", "b", "de@example.test", ["para@example.test"])
            except OSError as deu:
                self.assertIs(deu, erro)
        return saude.problemas()

    def test_servidor_fora_e_de_volta(self):
        ruim, recusado = [saude.EMAIL], SMTPRecipientsRefused({"para@example.test": (550, b"")})
        self.assertEqual(self.enviar(recusado), [])
        for erro, onde in (
            (TimeoutError(), "open"), (SMTPServerDisconnected(), "_send"), (SMTPDataError(550, b""), "_send"),
            (SMTPSenderRefused(530, b"", "de@example.test"), "_send"),
        ):
            self.assertEqual(self.enviar(erro, onde), ruim)
            self.assertEqual(self.enviar(recusado), ruim)  # não diz nada sobre os outros
            self.assertEqual(self.enviar(), [])

    def test_quem_recusa_todo_mundo_e_o_servidor(self):
        for resposta in ((554, b"5.7.1 Relay access denied"), (530, b"Authentication required")):
            self.assertEqual(self.enviar(SMTPRecipientsRefused({"para@example.test": resposta})), [saude.EMAIL])
            self.assertEqual(self.enviar(), [])
        um_so = {"a@example.test": (550, b"5.1.1 no such user"), "b@example.test": (550, b"5.7.1 no")}
        self.assertEqual(self.enviar(SMTPRecipientsRefused(um_so)), [])

    def test_teste_do_dia_nao_apaga_a_recusa_das_mensagens(self):
        self.enviar(SMTPDataError(550, b""))
        self.assertTrue(correio.testar())
        self.assertEqual(saude.problemas(), [saude.EMAIL])
        self.enviar()
        self.assertEqual(saude.problemas(), [])
        self.enviar(TimeoutError(), "open")
        self.assertTrue(correio.testar())
        self.assertEqual(saude.problemas(), [])

    def test_remetente_com_acento_e_mal_escrito(self):
        with override_settings(DEFAULT_FROM_EMAIL="Acme <a@çaí.example>"):
            self.assertTrue(correio.testar())
        self.assertRegex(self.servidor.mail.call_args[0][0], "^Acme <a@xn--[a-z0-9-]+.example>$")
        for torto in ("Reeflua, Reembolsos <a@example.test>", "Reembolsos <>"):
            with override_settings(DEFAULT_FROM_EMAIL=torto):
                self.assertFalse(correio.testar())
        self.assertEqual(self.servidor.mail.call_count, 1)

    @override_settings(DEFAULT_FROM_EMAIL="", EMAIL_HOST_USER="apikey")
    def test_sem_remetente_a_pagina_de_saude_acusa(self):
        self.assertFalse(correio.testar())
        self.assertEqual(self.client.get("/saude/").status_code, 503)
        self.assertIn("DEFAULT_FROM_EMAIL", SinalDoSistema.objects.get().texto)
        self.servidor.mail.assert_not_called()
        with override_settings(DEFAULT_FROM_EMAIL="de@example.test"):
            self.assertTrue(correio.testar())
        self.assertEqual(self.client.get("/saude/").status_code, 200)

    def test_vale_o_que_esta_gravado_e_nao_o_que_este_processo_lembra(self):
        self.enviar()
        saude.anotar(saude.EMAIL, False)  # as tarefas do dia, noutro processo
        self.assertEqual(self.enviar(), [])
        antes = SinalDoSistema.objects.get().ok_em
        self.enviar()
        self.assertEqual(SinalDoSistema.objects.get().ok_em, antes)  # sem novidade, não grava a cada e-mail
        SinalDoSistema.objects.update(ok_em=antes - timedelta(minutes=11), falhou_em=None)
        self.enviar()
        self.assertGreater(SinalDoSistema.objects.get().ok_em, antes)

    def test_anotar_que_falha_nao_muda_o_envio(self):
        with patch("intra.segundo_plano.depois", side_effect=RuntimeError("fim")), self.assertLogs("intra.correio", "WARNING"):
            self.assertEqual(self.enviar(), [])

    def test_teste_do_dia_nao_manda_nada(self):
        self.assertTrue(correio.testar())
        self.servidor.mail.assert_called_once_with("Acme <de@example.test>")
        self.servidor.sendmail.assert_not_called()
        self.assertEqual(saude.problemas(), [])
        self.servidor.mail.return_value = (530, b"")
        self.assertFalse(correio.testar())
        self.assertEqual(saude.problemas(), [saude.EMAIL])
        self.servidor.mail.return_value = (250, b"")
        self.assertTrue(correio.testar())
        self.assertEqual(saude.problemas(), [])
        with patch(self.SMTP + "open", side_effect=ConnectionRefusedError):
            self.assertFalse(correio.testar())
        self.assertEqual(saude.problemas(), [saude.EMAIL])
        for ajuste in ({"DEFAULT_FROM_EMAIL": ""}, {"EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend"}):
            with override_settings(**ajuste):
                self.assertIsNone(correio.testar())


class DeForaTest(BaseReembolso):
    """O que uma pessoa sem conta manda não pode virar erro 500: cada um gastaria um aviso do dia."""

    def test_outra_codificacao(self):
        corpo = b"".join(
            b'--x\r\nContent-Disposition: form-data; name="%s"\r\n\r\n\\ud800@b.com\r\n' % campo for campo in (b"email", b"password")
        ) + b"--x--\r\n"
        for tipo in ("raw_unicode_escape", "latin-1", "idna"):
            for caminho in ("/login/", "/esqueceu-acesso/"):
                resposta = self.client.generic("POST", caminho, corpo, f"multipart/form-data; boundary=x; charset={tipo}")
                self.assertEqual(resposta.status_code, 400)
        resposta = self.client.get("/login/?next=%5Cud800", CONTENT_TYPE="text/plain; charset=raw_unicode_escape")
        self.assertEqual(resposta.status_code, 400)
        for tipo in ("utf-8", "UTF-8", '"utf-8"', "utf8"):
            resposta = self.client.generic("POST", "/login/", corpo, f"multipart/form-data; boundary=x; charset={tipo}")
            self.assertEqual(resposta.status_code, 200)

    def test_envio_malformado(self):
        # Simulado: quais envios quebram a leitura depende da versão do Django.
        self.client.raise_request_exception = False
        for erro, certo in (
            (LookupError("x"), 400), (OSError(errno.ENAMETOOLONG, "x"), 400), (OSError(errno.ENOSPC, "x"), 500),
        ):
            for caminho in ("/login/", "/nada/"):
                with patch("django.core.handlers.wsgi.WSGIRequest._load_post_and_files", side_effect=erro):
                    self.assertEqual(self.client.post(caminho).status_code, certo)

    def test_endereco_recusado_no_primeiro_acesso_nao_e_erro(self):
        recusa = SMTPRecipientsRefused({"errado@example.test": (550, b"")})
        with patch("intra.views.acesso.send_mail", side_effect=recusa) as mandar, self.assertNoLogs("intra", "ERROR"):
            for _ in range(8):  # nada saiu: tentar de novo não esbarra no limite
                self.client.post("/esqueceu-acesso/", {"email": "errado@example.test"})
        self.assertEqual(mandar.call_count, 8)

    def test_sessao_com_caractere_nulo(self):
        # Pelo cabeçalho, como chega de fora: o Python novo não deixa montar este cookie, mas ainda o lê.
        for valor in ("a" * 20 + "\0", '"' + "a" * 20 + '\\000"'):
            visto = {}
            with patch("django.contrib.sessions.middleware.SessionMiddleware.process_request", autospec=True,
                       side_effect=lambda eu, pedido: visto.update(pedido.COOKIES)):  # noqa: B023
                self.client.raise_request_exception = False
                self.client.get("/saude/", headers={"cookie": f"sessionid={valor}; outro=1"})
            self.assertEqual(visto, {"outro": "1"})

    def test_dominio_que_nao_pode_receber(self):
        with self.assertNoLogs("intra", "ERROR"):
            resposta = self.client.post("/esqueceu-acesso/", {"email": "a@" + "漢" * 60 + ".com"})
        self.assertContains(resposta, "endereço de email válido")

    def test_formulario_recusa_o_que_o_envio_nao_monta(self):
        """Alguns destes o Python novo consegue montar. Vale a regra, e não a resposta de cada um."""
        servidor = correio.Correio(host="x", fail_silently=False)
        servidor.connection = MagicMock()
        respostas = {}
        for email in (
            "a@" + "漢" * 60 + ".com", '"=?utf-8?q?a=0ab?="@x.test', '"=?utf-8?q?=ff?="@x.test', "=?utf-8?b?____?=@x.test",
            '"[a"@çaí.com', "ana.b+c@example.test", "o'neil@example.test", "a@çaí.example",
        ):
            try:
                sai = servidor._send(mail.EmailMessage("x", "x", "de@example.test", [email]))
            except Exception:
                sai = False
            respostas[email] = sai
            with self.subTest(email):
                self.assertEqual(EsqueceuAcessoForm({"email": email}).is_valid(), sai)
        # Nas duas versões, os três comuns saem e o primeiro não.
        self.assertEqual(list(respostas.values())[-3:] + list(respostas.values())[:1], [True, True, True, False])

    def test_teto_de_contas_novas_nao_gasta_aviso(self):
        with override_settings(CADASTROS_POR_HORA=0), self.assertNoLogs("intra", "ERROR"):
            self.client.post("/esqueceu-acesso/", {"email": "nova@example.test"})


class OutrosLogsTest(SimpleTestCase):
    def test_comprovante_sem_o_nome(self):
        from intra.formulario import _descartar

        arquivo = MagicMock()
        arquivo.name = "Atestado_Maria.pdf"
        arquivo.storage.delete.side_effect = PermissionError
        with self.assertLogs("intra", "ERROR") as log:
            _descartar(arquivo)
        self.assertNotIn("Maria", log.records[0].getMessage())

    def test_tempo_da_tela_sem_o_texto_do_erro(self):
        from intra.comum import medir_tempo

        saida = StringIO()
        with redirect_stdout(saida), self.assertRaises(ValueError):
            medir_tempo(quebra)(MagicMock(path="/x/"), 1)
        self.assertIn("ERRO: ValueError", saida.getvalue())
        self.assertNotIn("dono@", saida.getvalue())

    def test_banco_que_nao_atende_nao_prende_a_tela(self):
        for fim, certo in (("", "10"), ("?connect_timeout=3", "3")):
            ambiente = {**os.environ, "DJANGO_DEBUG": "True", "DATABASE_URL": f"postgres://a:b@127.0.0.1:1/c{fim}"}
            feito = subprocess.run(
                [sys.executable, "-c", "from base import settings; print(settings.DATABASES['default']['OPTIONS']['connect_timeout'])"],
                env=ambiente, capture_output=True, text=True, cwd=settings.BASE_DIR,
            )
            self.assertEqual(feito.stdout.strip(), certo)
