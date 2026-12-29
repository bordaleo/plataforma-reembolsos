"""Convite por e-mail: link de uso único com prazo, e nenhum convite perdido nem repetido."""
import re
from datetime import datetime, timedelta
from smtplib import SMTPRecipientsRefused
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import CommandError
from django.test import override_settings

from intra import convites, gestores
from intra.enderecos import SemTela
from intra.models import PerfilSolicitante, RegraUsuario

from .base import BaseReembolso
from .test_carga import planilha

User = get_user_model()
P = PerfilSolicitante
SENHA = "Reembolso-novo-77"


ENDERECO = override_settings(CSRF_TRUSTED_ORIGINS=["https://acme.example.test"])


@ENDERECO
class ConviteTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.ana = self.cadastrar("ana")
        self.entrar(self.financeiro)
        mail.outbox.clear()

    def cadastrar(self, nome):
        user = User.objects.create_user(f"{nome}@empresa.com", f"{nome}@empresa.com")
        P.objects.update_or_create(user=user, defaults={"nome_solicitante": nome.title()})
        return user

    def convidar(self, pessoa=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post("/convites/", {"pessoa": pessoa.pk} if pessoa else {}, follow=True)

    def link(self, mensagem=-1):
        return re.search(r"https?://[^/]+(/convite/\S+)", mail.outbox[mensagem].body)[1]

    def estado(self, user):
        return P.objects.get(user=user).convite

    def abrir(self, link):
        self.client.logout()
        return self.client.get(link, follow=True)

    def test_a_pessoa_cria_a_senha_e_entra(self):
        self.assertContains(self.convidar(), "1 convite por e-mail saindo agora")
        self.assertEqual((mail.outbox[0].to, self.estado(self.ana)), (["ana@empresa.com"], P.CONVITE_ENVIADO))
        self.assertIn("vale por 7 dias", mail.outbox[0].body)
        link = self.link()
        tela = self.abrir(link)
        self.assertTrue(tela.context["validlink"])
        self.client.post(tela.redirect_chain[-1][0], {"new_password1": SENHA, "new_password2": SENHA})
        self.assertTrue(User.objects.get(pk=self.ana.pk).check_password(SENHA))
        self.assertFalse(self.abrir(link).context["validlink"])  # só uma vez

    def test_prazo(self):
        self.convidar()
        for dias, vale in ((6, True), (8, False)):
            with mock.patch.object(convites.token, "_now", return_value=datetime.now() + timedelta(days=dias)):
                self.assertEqual(self.abrir(self.link()).context["validlink"], vale)

    def test_link_torto_ou_de_outra_pessoa(self):
        self.convidar()
        outra = self.cadastrar("beto")
        numero, chave = self.link().strip("/").split("/")[1:]
        self.assertFalse(self.abrir(f"/convite/{convites.urlsafe_base64_encode(str(outra.pk).encode())}/{chave}/").context["validlink"])
        for torto in ("x", "-", chave[:-1] + ("a" if chave[-1] != "a" else "b")):
            self.assertFalse(self.abrir(f"/convite/{numero}/{torto}/").context["validlink"])
        self.assertFalse(self.abrir(f"/redefinir-senha/{numero}/{chave}/").context["validlink"])  # um não vale pelo outro

    def test_quem_vira_financeiro_ou_perde_a_conta_nao_usa_o_link(self):
        self.convidar()
        for mudar in (lambda: self.ana.regras_usuario.create(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO),
                      lambda: User.objects.filter(pk=self.ana.pk).update(is_active=False)):
            mudar()
            self.assertFalse(self.abrir(self.link()).context["validlink"])
            self.ana.regras_usuario.all().delete()

    def test_so_quem_o_financeiro_cadastrou_e_ainda_nao_foi(self):
        self.cadastrar("sem_nome")
        P.objects.filter(user__username="sem_nome@empresa.com").update(nome_solicitante="")  # cadastrou-se sozinho
        chefe_novo = self.cadastrar("fin")
        chefe_novo.regras_usuario.create(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.assertContains(self.client.get("/gestao-cadastros/"), "1 pessoa cadastrada sem convite")
        self.convidar()
        self.assertEqual([m.to for m in mail.outbox], [["ana@empresa.com"]])
        self.assertContains(self.convidar(), "Não há ninguém para convidar")
        for quem in (chefe_novo, self.dono):  # nem pedindo pelo número
            self.convidar(quem)
        self.assertEqual(len(mail.outbox), 1)
        self.convidar(self.ana)  # de novo, a pedido
        self.assertContains(self.client.get(f"/gestao-cadastros/{self.ana.pk}/editar/"), "Convite enviado em")
        self.assertEqual(len(mail.outbox), 2)

    def test_servidor_fora_deixa_na_fila_e_a_tarefa_do_dia_manda(self):
        for nome in ("b", "c", "d", "e"):
            self.cadastrar(nome)
        with mock.patch.object(convites, "send_mail", side_effect=OSError) as mandar:
            self.convidar()
        self.assertEqual(mandar.call_count, convites.FALHAS_SEGUIDAS)
        self.assertEqual(convites.na_fila().count(), 5)
        self.assertFalse(P.objects.exclude(convite_em=None).exists())
        self.assertEqual(convites.enviar(SemTela(), quantos=2), (2, 0, 3))
        self.assertEqual(convites.enviar(SemTela()), (3, 0, 0))
        self.assertEqual(len({m.to[0] for m in mail.outbox}), 5)

    def test_endereco_recusado_nao_prende_os_outros(self):
        beto, enviar = self.cadastrar("beto"), convites.send_mail

        def recusar(assunto, texto, de, para):
            if para == ["ana@empresa.com"]:
                raise SMTPRecipientsRefused({para[0]: (550, b"5.1.1 nao existe")})
            return enviar(assunto, texto, de, para)

        with mock.patch.object(convites, "send_mail", side_effect=recusar):
            self.convidar()
        self.assertEqual((self.estado(self.ana), self.estado(beto)), (P.CONVITE_FALHOU, P.CONVITE_ENVIADO))
        self.assertContains(self.client.get("/gestao-cadastros/"), "O endereço recusou o convite")

    def test_dois_envios_ao_mesmo_tempo_mandam_um(self):
        convites.pedir([self.ana])
        mandar = convites._mandar

        def no_meio(request, perfil):
            self.assertEqual(convites.enviar(request)[0], 0)
            mandar(request, perfil)

        with mock.patch.object(convites, "_mandar", side_effect=no_meio):
            convites.enviar(SemTela())
        self.assertEqual(len(mail.outbox), 1)

    def test_quem_criou_a_senha_enquanto_esperava_sai_da_fila(self):
        convites.pedir([self.ana])
        self.ana.set_password(SENHA)
        self.ana.save()
        self.assertEqual(convites.enviar(SemTela()), (0, 0, 0))

    def test_so_o_financeiro_convida(self):
        for quem in (self.dono, self.chefe):
            self.entrar(quem)
            self.assertEqual(self.client.post("/convites/").status_code, 403)
        self.assertFalse(mail.outbox)

    @override_settings(DEMO=True)
    def test_na_demonstracao_nada_sai(self):
        self.convidar()
        self.assertEqual((self.estado(self.ana), len(mail.outbox)), ("", 0))
        self.assertNotContains(self.client.get("/gestao-cadastros/"), "sem convite")

    def test_pela_planilha(self):
        for marcado in (True, False):
            nome = "com" if marcado else "sem"
            conferida = self.client.post("/carga/", {"planilha": planilha([(nome, f"{nome}@empresa.com", "sim")])}).context["conferida"]
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post("/carga/", {"conferida": conferida, **({"convidar": "on"} if marcado else {})})
        self.assertEqual([m.to for m in mail.outbox], [["com@empresa.com"]])
        self.assertTrue(gestores.pode_aprovar("com@empresa.com"))


@ENDERECO
class ConviteNaTarefaTest(BaseReembolso):
    def test_conta_o_que_houve(self):
        from intra.management.commands.tarefas_do_dia import Command, Falhou, Pendente

        user = User.objects.create_user("ana@empresa.com", "ana@empresa.com")
        P.objects.update_or_create(user=user, defaults={"nome_solicitante": "Ana", "convite": P.CONVITE_NA_FILA})
        self.assertFalse(issubclass(Pendente, CommandError))
        with mock.patch.object(convites, "send_mail", side_effect=OSError), self.assertRaises(Falhou) as erro:
            Command().convites()
        self.assertNotIsInstance(erro.exception, Pendente)
        self.assertEqual(Command().convites(), "1 enviado(s).")
        self.assertEqual(Command().convites(), "nenhum na fila.")
