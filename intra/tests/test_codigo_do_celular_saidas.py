"""Código do celular: a saída de cada papel, o aviso que não saiu, a página recarregada e o registro do painel."""
import json
from io import StringIO
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse

from intra import emails, privacidade, protecao, segundo_fator
from intra.models import PerfilSolicitante, RegraUsuario, SegundoFator

from .base import SENHA, BaseReembolso, User
from .test_codigo_do_celular import CELULAR, CODIGO, PERFIL, BaseCelular

LISTA = reverse("admin:intra_segundofator_changelist")


def apagar_um(fator):
    return reverse("admin:intra_segundofator_delete", args=[fator.pk])


class RegistroDoPainelTest(BaseCelular):
    def setUp(self):
        super().setUp()
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.client.force_login(self.raiz)
        self.sai = self.pessoa("sai")
        User.objects.filter(pk=self.sai.pk).update(username="Sai@example.test")
        self.fica = self.pessoa("nao.sai")
        User.objects.filter(pk=self.fica.pk).update(username="nao.sai@example.test")
        for pessoa in (self.sai, self.fica):
            pessoa.refresh_from_db()

    def mexer(self, pessoa):
        """Tudo o que o painel registra com o nome da conta."""
        self.ligar(pessoa)
        self.client.post(apagar_um(SegundoFator.objects.get()), {"post": "yes"})
        self.ligar(pessoa)
        self.client.post(LISTA, {"action": "delete_selected", "_selected_action": [SegundoFator.objects.get().pk], "post": "yes"})
        dar = {"user": pessoa.pk, "role": RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO}
        self.client.post(reverse("admin:intra_regrausuario_add"), dar)
        self.client.post(reverse("admin:intra_regrausuario_delete", args=[pessoa.regras_usuario.get().pk]), {"post": "yes"})
        self.client.post(reverse("admin:auth_user_change", args=[pessoa.pk]), {
            "username": pessoa.username, "email": pessoa.email, "is_active": "on",
            "date_joined_0": "01/01/2026", "date_joined_1": "10:00:00",
            "regras_usuario-TOTAL_FORMS": 1, "regras_usuario-INITIAL_FORMS": 0,
            "regras_usuario-0-user": pessoa.pk, "regras_usuario-0-role": RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
        })
        pessoa.regras_usuario.all().delete()
        LogEntry.objects.create(
            user=self.raiz, content_type=ContentType.objects.get_for_model(PerfilSolicitante),
            object_id=str(pessoa.perfil_solicitante.pk), object_repr=pessoa.username, action_flag=2,
        )

    def textos(self):
        return "\n".join(f"{a.object_repr} {a.change_message}" for a in LogEntry.objects.all()).lower()

    def test_exclusao_tira_o_nome_da_conta_e_so_dela(self):
        self.mexer(self.fica)
        so_dela = list(LogEntry.objects.order_by("pk").values())
        self.assertEqual(len(so_dela), 6)
        self.mexer(self.sai)
        # Como a conta se chamava antes de trocar o e-mail.
        antiga = "antes@example.test"
        tipo = ContentType.objects.get_for_model
        for modelo, numero, texto in (
            (User, self.sai.pk, antiga), (SegundoFator, 999, f"Código do celular de {antiga}"), (RegraUsuario, 999, f"{antiga} — Gestor"),
        ):
            LogEntry.objects.create(
                user=self.raiz, content_type=tipo(modelo), object_id=str(numero), object_repr=texto, action_flag=2, change_message="",
            )
        self.assertEqual(self.textos().replace("nao.sai@example.test", "").count("sai@example.test"), 7)
        privacidade.excluir(self.sai, self.financeiro)
        depois = self.textos().replace("nao.sai@example.test", "")
        self.assertNotIn("sai@example.test", depois)
        self.assertNotIn(antiga, depois)
        self.assertEqual(LogEntry.objects.count(), 15)
        pks = [a["id"] for a in so_dela]
        self.assertEqual(list(LogEntry.objects.filter(pk__in=pks).order_by("pk").values()), so_dela)
        mudanca = json.loads(LogEntry.objects.filter(change_message__contains="Pessoa exclu").get().change_message)
        self.assertEqual(mudanca[-1]["added"]["object"], "Pessoa excluída")

    def test_nome_que_hoje_e_de_outra_pessoa_continua(self):
        LogEntry.objects.create(
            user=self.raiz, content_type=ContentType.objects.get_for_model(User), object_id=str(self.sai.pk),
            object_repr=self.fica.username, action_flag=2, change_message="",
        )
        self.ligar(self.fica)
        self.client.post(apagar_um(SegundoFator.objects.get()), {"post": "yes"})
        privacidade.excluir(self.sai, self.financeiro)
        self.assertTrue(LogEntry.objects.filter(object_repr=f"Código do celular de {self.fica.username}").exists())


class SaidaTest(BaseCelular):
    def test_o_ultimo_codigo_manda_a_quem_consegue_desligar(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        equipe = User.objects.create_user("equipe", "equipe@example.test", SENHA, is_staff=True)
        for pessoa, saida in (
            (self.dono, "que o financeiro desligue"), (self.chefe, "que o financeiro desligue"),
            (self.financeiro, "que o administrador desligue"), (equipe, "que o administrador desligue"),
            (raiz, "no painel administrativo, em Códigos do celular"),
        ):
            with self.subTest(pessoa=pessoa):
                PerfilSolicitante.objects.get_or_create(user=pessoa, defaults={"nome_solicitante": "X", "forma_pagamento": "PIX"})
                fator_reserva = self.ligar(pessoa)[0]
                fator = SegundoFator.objects.get(user=pessoa)
                fator.reservas = fator_reserva.replace("-", "")
                fator.save()
                self.client.force_login(pessoa)
                self.client.post(CODIGO, {"reserva": fator_reserva})
                avisos = " ".join(str(m) for m in self.client.get(PERFIL, follow=True).context["messages"])
                self.assertIn(saida, avisos)

    def test_a_tela_de_entrada_e_igual_para_todos(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        for pessoa in (self.dono, self.financeiro, raiz):
            self.ligar(pessoa)
            self.client.force_login(pessoa)
            tela = self.client.get(CODIGO)
            for quem in ("Fale com o financeiro", "fale com o administrador", "fale com quem cuida do servidor"):
                self.assertContains(tela, quem)

    def test_perfil_com_um_codigo_de_reserva(self):
        self.ligar(self.dono)
        fator = SegundoFator.objects.get()
        fator.reservas = fator.reservas.split()[0]
        fator.save()
        self.client.force_login(self.dono)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.assertContains(self.client.get(PERFIL), "Resta 1 código de reserva.")

    def test_comando_pelo_numero_da_conta(self):
        self.ligar(self.dono)
        outra = User.objects.create_user("dono@example.test", "outro@example.test", SENHA)
        with self.assertRaisesMessage(CommandError, f"--numero {self.dono.pk}: usuário dono, e-mail dono@example.test\n  --numero {outra.pk}:"):
            call_command("tirar_codigo_do_celular", "dono@example.test")
        for opcoes in ({}, {"numero": 0}, {"numero": outra.pk}):
            with self.assertRaises(CommandError):
                call_command("tirar_codigo_do_celular", **opcoes)
        with self.assertRaises(CommandError):
            call_command("tirar_codigo_do_celular", "dono", numero=self.dono.pk)
        self.assertTrue(SegundoFator.objects.exists())
        call_command("tirar_codigo_do_celular", numero=self.dono.pk, stdout=StringIO())
        self.assertFalse(SegundoFator.objects.exists())


class TelaDeLigarTest(BaseCelular):
    def test_recarregar_a_pagina_dos_codigos_explica(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        envio = {"acao": "ligar", "senha": SENHA, "codigo": segundo_fator.codigo(segredo, self.passo)}
        self.assertContains(self.client.post(CELULAR, envio), "gere outros em Meu perfil")
        antes = SegundoFator.objects.values().get()
        self.passo += 20
        outra_vez = self.client.post(CELULAR, envio)
        self.assertContains(outra_vez, segundo_fator.JA_ENVIADO)
        self.assertContains(outra_vez, '<details class="reserva" open>\n    <summary>Gerar novos')
        self.assertNotContains(outra_vez, "Código incorreto")
        self.assertEqual(SegundoFator.objects.values().get(), antes)
        # A tela que veio traz um segredo novo: dali dá para trocar de celular.
        novo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        troca = {**envio, "codigo": segundo_fator.codigo(novo, self.passo), "codigo_atual": self.certo(self.dono)}
        self.assertContains(self.client.post(CELULAR, troca), "Guarde estes códigos")

    def test_senha_errada_nesta_tela_tambem_tem_limite(self):
        self.entrar(self.dono)
        for _ in range(10):
            self.assertNotContains(self.client.post(CELULAR, {"acao": "ligar", "senha": "errada"}), "Muitas tentativas")
        self.assertContains(self.client.post(CELULAR, {"acao": "ligar", "senha": SENHA}), "Muitas tentativas")


class AvisoDoPainelTest(TransactionTestCase):
    pessoa = BaseReembolso.pessoa

    def setUp(self):
        self.client.force_login(User.objects.create_superuser("raiz", "raiz@example.test", SENHA))
        self.com, self.sem = self.pessoa("com"), self.pessoa("sem")
        User.objects.filter(pk=self.sem.pk).update(email="")

    def ligar(self):
        SegundoFator.objects.all().delete()
        return [SegundoFator.objects.create(user=u, segredo=segundo_fator.novo_segredo()) for u in (self.com, self.sem)]

    def test_diz_quando_o_aviso_nao_saiu(self):
        com, sem = self.ligar()
        self.assertNotContains(self.client.post(apagar_um(com), {"post": "yes"}, follow=True), "conte à pessoa")
        self.assertEqual([m.to for m in mail.outbox], [["com@example.test"]])
        self.assertContains(self.client.post(apagar_um(sem), {"post": "yes"}, follow=True), "a sem não saiu: conte à pessoa")
        dois = {"action": "delete_selected", "_selected_action": [f.pk for f in self.ligar()], "post": "yes"}
        with mock.patch.object(emails, "send_mail", side_effect=OSError):
            tela = self.client.post(LISTA, dois, follow=True)
        self.assertContains(tela, "conte à pessoa", count=2)
        self.assertFalse(SegundoFator.objects.exists())

    def test_o_email_espera_a_gravacao(self):
        com, _ = self.ligar()
        gravado = []
        with mock.patch(
            "intra.admin.avisar_codigo_do_celular",
            side_effect=lambda *a: gravado.append(not connection.in_atomic_block) or True,
        ):
            self.client.post(apagar_um(com), {"post": "yes"})
        self.assertEqual(gravado, [True])
