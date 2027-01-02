"""Convite por e-mail: link de uso único com prazo, e nenhum convite perdido nem repetido."""
import re
from datetime import datetime, timedelta
from smtplib import SMTPRecipientsRefused
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import CommandError
from django.test import override_settings
from django.utils import timezone

from intra import convites, forms, gestores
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
        self.assertIn("https://acme.example.test/login/", mail.outbox[0].body)
        self.assertEqual((mail.outbox[0].to, self.estado(self.ana)), (["ana@empresa.com"], P.CONVITE_ENVIADO))
        self.assertIn("vale por 7 dias", mail.outbox[0].body)
        link = self.link()
        tela = self.abrir(link)
        self.assertTrue(tela.context["validlink"])
        self.assertContains(tela, "Crie sua senha")
        entrada = self.client.post(tela.redirect_chain[-1][0], {"new_password1": SENHA, "new_password2": SENHA}, follow=True)
        self.assertContains(entrada, "Senha criada. Agora entre")
        self.assertTrue(User.objects.get(pk=self.ana.pk).check_password(SENHA))
        usado = self.abrir(link)  # só uma vez
        self.assertFalse(usado.context["validlink"])
        self.assertContains(usado, "Já criou a senha?")

    def test_no_computador_de_um_colega(self):
        self.convidar()
        link = self.link()
        colega = self.pessoa("vizinho")
        P.objects.filter(user=colega).update(nome_solicitante="")
        self.entrar(colega)
        tela = self.client.get(link, follow=True)
        self.assertTrue(tela.context["validlink"])  # e não o cadastro do colega
        self.client.post(tela.redirect_chain[-1][0], {"new_password1": SENHA, "new_password2": SENHA})
        self.assertNotIn("_auth_user_id", self.client.session)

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
        self.assertContains(self.client.get("/gestao-cadastros/"), "5 convites na fila")
        with mock.patch.object(convites, "POR_DIA", 2):
            self.assertEqual(convites.enviar(SemTela()), (2, 0, 3))
            self.assertEqual([m.to[0][0] for m in mail.outbox], ["d", "e"])  # os que falharam foram para o fim
            self.assertEqual(convites.enviar(SemTela()), (0, 0, 3))  # o limite é do dia, e não de cada pedido
            tela = self.convidar()
            self.assertContains(tela, "Os 2 convites de hoje já saíram: 3 ficam para os próximos dias.")
            self.assertEqual([m.level_tag for m in tela.context["messages"]], ["warning"])
        P.objects.filter(convite=P.CONVITE_ENVIADO).update(convite_em=timezone.now() - timedelta(hours=21))
        with mock.patch.object(convites, "POR_DIA", 2):
            self.assertEqual(convites.enviar(SemTela()), (2, 0, 1))
        self.assertContains(self.convidar(), "1 convite por e-mail saindo agora")  # sem esperar a tarefa do dia
        self.assertEqual(len({m.to[0] for m in mail.outbox}), 5)

    def test_quem_o_financeiro_escolhe_nao_espera_a_fila(self):
        beto = self.cadastrar("beto")
        convites.pedir([self.ana])
        with mock.patch.object(convites, "POR_DIA", 0):
            self.convidar(beto)
        self.assertEqual([m.to for m in mail.outbox], [["beto@empresa.com"]])

    def test_limite_do_dia_ja_gasto(self):
        self.convidar()
        self.cadastrar("beto")
        with mock.patch.object(convites, "POR_DIA", 1):
            self.assertContains(self.convidar(), "convites de hoje já saíram: 1 fica para os próximos dias.")
        self.assertEqual(len(mail.outbox), 1)

    def test_quem_nao_recebeu_aparece_com_a_data(self):
        def telas():
            return [" ".join(self.client.get(u).content.decode().split()) for u in ("/gestao-cadastros/", f"/gestao-cadastros/{self.ana.pk}/editar/")]

        hoje = timezone.localtime().strftime("%d/%m/%Y")
        convites.pedir([self.ana])
        for tela in telas():  # ainda não tentou
            self.assertNotRegex(tela, f"{hoje}|não saiu|última tentativa")
        for texto, na_lista, na_edicao in (
            (b"No Such User Here", f"O convite não saiu em {hoje}. Confira o e-mail", f"A última tentativa, em {hoje}"),
            (b"5.1.1 nao existe", f"O endereço recusou o convite em {hoje}", f"O endereço recusou o convite em {hoje}"),
        ):
            with mock.patch.object(convites, "send_mail", side_effect=SMTPRecipientsRefused({"ana@empresa.com": (550, texto)})):
                self.convidar(self.ana)
            lista, edicao = telas()
            self.assertIn(na_lista, lista)
            self.assertIn(na_edicao, edicao)
            convites.pedir([self.ana])  # pedir de novo não apaga a data
            self.assertIn(f"O convite não saiu em {hoje}", telas()[0])
        self.convidar(self.ana)
        convites.pedir([self.ana])  # outro, depois de um que saiu: não é uma tentativa que falhou
        for tela in telas():
            self.assertNotRegex(tela, f"{hoje}|não saiu|última tentativa")

    def test_pedir_de_novo_enquanto_sai_nao_e_falha(self):
        convites.pedir([self.ana])
        with mock.patch.object(convites, "send_mail", side_effect=lambda *a: convites.pedir([self.ana])):
            convites.enviar_a(SemTela(), self.ana.pk)
        self.assertEqual(self.estado(self.ana), P.CONVITE_NA_FILA)
        self.assertNotContains(self.client.get(f"/gestao-cadastros/{self.ana.pk}/editar/"), "última tentativa")

    def test_cada_lote_tenta_uma_vez_cada_pessoa(self):
        convites.pedir([self.ana, self.cadastrar("beto")])
        enviar, tentados = convites.send_mail, []

        def um_falha(assunto, texto, de, para):
            tentados.append(para[0])
            if para == ["ana@empresa.com"]:
                raise OSError
            return enviar(assunto, texto, de, para)

        with mock.patch.object(convites, "send_mail", side_effect=um_falha):
            self.assertEqual(convites.enviar(SemTela()), (1, 0, 1))
        self.assertEqual(tentados, ["ana@empresa.com", "beto@empresa.com"])

    def test_email_corrigido_enquanto_o_convite_dela_sai(self):
        convites.pedir([self.ana])
        with mock.patch.object(convites, "send_mail", side_effect=lambda *a: convites.esquecer(self.ana)):
            convites.enviar(SemTela())
        self.assertEqual(self.estado(self.ana), "")  # o que saiu foi para o endereço antigo

    def test_um_lote_por_vez(self):
        convites.pedir([self.ana])
        with convites._um_lote:
            self.assertEqual(convites.enviar(SemTela()), (0, 0, 1))
        self.assertEqual(convites.enviar(SemTela()), (1, 0, 0))

    def test_servidor_desligado_no_meio_volta_a_fila(self):
        convites.pedir([self.ana])
        with mock.patch.object(convites, "send_mail", side_effect=SystemExit), self.assertRaises(SystemExit):
            convites.enviar(SemTela())
        self.assertEqual((self.estado(self.ana), convites.enviar(SemTela())), (P.CONVITE_SAINDO, (0, 0, 0)))
        P.objects.filter(user=self.ana).update(convite_em=timezone.now() - timedelta(minutes=11))
        self.assertEqual(convites.enviar(SemTela()), (1, 0, 0))

    def test_o_que_muda_durante_o_envio(self):
        outros = [self.cadastrar(nome) for nome in ("b", "c", "d")]
        convites.pedir([self.ana, *outros])
        enviar = convites.send_mail

        def no_meio(assunto, texto, de, para):
            if para == ["ana@empresa.com"]:
                User.objects.filter(pk=outros[0].pk).update(email="b.certo@empresa.com")
                User.objects.filter(pk=outros[1].pk).update(is_active=False)
                outros[2].set_password(SENHA)
                outros[2].save()
            return enviar(assunto, texto, de, para)

        with mock.patch.object(convites, "send_mail", side_effect=no_meio):
            self.assertEqual(convites.enviar(SemTela()), (2, 0, 0))
        self.assertEqual([m.to[0] for m in mail.outbox], ["ana@empresa.com", "b.certo@empresa.com"])
        self.assertTrue(self.abrir(self.link()).context["validlink"])

    def test_sem_convite_nada_a_esquecer(self):
        self.assertFalse(convites.esquecer(self.ana))
        self.assertFalse(convites.esquecer(self.dono))  # já tem senha

    def test_email_corrigido_pede_outro_convite(self):
        self.convidar()
        tela = self.client.post(f"/gestao-cadastros/{self.ana.pk}/editar/", {
            "editar_acesso": "1", "email": "ana.certa@empresa.com", "nome_solicitante": "Ana", "tipo_pessoa": "PF",
        }, follow=True)
        self.assertContains(tela, "convide de novo")
        self.assertEqual(self.estado(self.ana), "")
        self.assertContains(self.convidar(), "1 convite por e-mail saindo agora")
        self.assertEqual(mail.outbox[-1].to, ["ana.certa@empresa.com"])

    def test_email_corrigido_no_painel(self):
        self.convidar()
        self.client.force_login(User.objects.create_superuser("adm", "adm@empresa.com", SENHA))
        tela = self.client.post(f"/admin/auth/user/{self.ana.pk}/change/", {
            "username": self.ana.username, "email": "ana.certa@empresa.com", "is_active": "on",
            "date_joined_0": "01/01/2026", "date_joined_1": "00:00:00",
            "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
        }, follow=True)
        self.assertContains(tela, "não vale mais")
        self.assertEqual(self.estado(self.ana), "")

    def test_salvar_o_cadastro_durante_o_envio_nao_repete_o_convite(self):
        pix = {
            "forma_pagamento": "PIX", "chave_pix": "ana@empresa.com", "banco_pix": "Nubank", "banco_pix_select": "Nubank",
            "cpf_pix": "529.982.247-25",
        }
        nome = {"nome_solicitante": "Ana", "tipo_pessoa": "PF"}
        casos = (
            (self.financeiro, f"/gestao-cadastros/{self.ana.pk}/editar/", {"editar_pagamento": "1", **pix}, forms.EditarPagamentoForm),
            (self.ana, "/meu-perfil/", {"editar_pagamento": "1", **pix}, forms.EditarPagamentoForm),
            (self.ana, "/completar-cadastro/", {**nome, **pix}, forms.CompletarCadastroForm),
        )
        for quem, tela, dados, form in casos:
            with self.subTest(tela):
                P.objects.filter(user=self.ana).update(convite=P.CONVITE_NA_FILA, chave_pix="velha")
                conferir = form.clean

                def no_meio(este):
                    convites.enviar(SemTela())
                    return conferir(este)

                self.entrar(quem)
                with mock.patch.object(form, "clean", no_meio):
                    self.client.post(tela, dados)
                self.assertEqual(self.estado(self.ana), P.CONVITE_ENVIADO)
                self.assertEqual(P.objects.get(user=self.ana).chave_pix, "ana@empresa.com")

    def test_painel_mostra_o_convite_sem_mudar(self):
        P.objects.filter(user=self.ana).update(convite=P.CONVITE_ENVIADO)
        self.client.force_login(User.objects.create_superuser("adm", "adm@empresa.com", SENHA))
        perfil = self.ana.perfil_solicitante
        tela = f"/admin/intra/perfilsolicitante/{perfil.pk}/change/"
        self.assertContains(self.client.get(tela), "Enviado")
        conferir = PerfilSolicitante.full_clean

        def no_meio(este, *args, **kwargs):
            P.objects.filter(pk=este.pk).update(convite=P.CONVITE_FALHOU)
            return conferir(este, *args, **kwargs)

        with mock.patch.object(P, "full_clean", no_meio):
            self.client.post(tela, {"user": self.ana.pk, "nome_solicitante": "Ana Lima", "convite": P.CONVITE_NA_FILA})
        perfil.refresh_from_db()
        self.assertEqual((perfil.nome_solicitante, perfil.convite), ("Ana Lima", P.CONVITE_FALHOU))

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

    def test_so_endereco_errado_desiste_da_pessoa(self):
        for codigo, texto, desiste in (
            (550, b"5.1.1 nao existe", True), (552, b"5.2.2 caixa cheia", True), (550, b"5.1.10 sem servidor", True),
            (554, b"5.7.1 Client host [45.5.2.10] blocked", False), (550, b"5.7.606 banned IP [185.5.1.3]", False),
            (550, b"limite do dia", False), (550, b"5.1.8 remetente recusado", False), (550, b"5.1.0 recusado", False),
            (450, b"tente mais tarde", False), (550, b"5.4.5 limite do dia", False), (550, b"5.7.1 sem permissao", False),
            (530, b"falta entrar", False), (421, b"4.7.0 ocupado", False),
        ):
            with self.subTest(codigo=codigo, texto=texto), mock.patch.object(
                convites, "send_mail", side_effect=SMTPRecipientsRefused({"ana@empresa.com": (codigo, texto)})
            ):
                convites.pedir([self.ana])
                convites.enviar(SemTela())
                self.assertEqual(self.estado(self.ana), P.CONVITE_FALHOU if desiste else P.CONVITE_NA_FILA)

    def test_recusa_geral_para_o_lote_e_nao_culpa_ninguem(self):
        for nome in ("b", "c", "d", "e"):
            self.cadastrar(nome)
        recusa = SMTPRecipientsRefused({"x@empresa.com": (550, b"Daily sending quota exceeded")})
        with mock.patch.object(convites, "send_mail", side_effect=recusa) as mandar:
            self.convidar()
        self.assertEqual((mandar.call_count, convites.na_fila().count()), (convites.FALHAS_SEGUIDAS, 5))

    def test_pedido_durante_um_lote_sai_no_fim_dele(self):
        beto = self.cadastrar("beto")
        convites.pedir([self.ana])
        enviar = convites.send_mail

        def no_meio(assunto, texto, de, para):
            if para == ["ana@empresa.com"]:
                convites.pedir([beto])
                self.assertEqual(convites.enviar(SemTela())[0], 0)  # a vez está ocupada
            return enviar(assunto, texto, de, para)

        with mock.patch.object(convites, "send_mail", side_effect=no_meio):
            self.assertEqual(convites.enviar(SemTela()), (2, 0, 0))

    def test_email_corrigido_durante_o_lote_sai_no_fim_dele(self):
        beto = self.cadastrar("beto")
        convites.pedir([self.ana, beto])
        enviar = convites.send_mail

        def no_meio(assunto, texto, de, para):
            if para == ["ana@empresa.com"]:
                raise SMTPRecipientsRefused({para[0]: (550, b"5.1.1 nao existe")})
            if para == ["beto@empresa.com"]:
                User.objects.filter(pk=self.ana.pk).update(email="ana.certa@empresa.com")
                convites.esquecer(self.ana)
                convites.pedir([self.ana])
            return enviar(assunto, texto, de, para)

        with mock.patch.object(convites, "send_mail", side_effect=no_meio):
            self.assertEqual(convites.enviar(SemTela()), (2, 1, 0))
        self.assertEqual(mail.outbox[-1].to, ["ana.certa@empresa.com"])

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

    def test_pela_planilha_vai_tambem_a_quem_tentou_entrar_sozinho(self):
        P.objects.filter(user=self.cadastrar("lia")).update(nome_solicitante="")
        self.convidar(self.ana)
        mail.outbox.clear()
        linhas = [("Nova", "nova@empresa.com", ""), ("Lia", "lia@empresa.com", ""), ("Ana", "ana@empresa.com", "")]
        tela = self.client.post("/carga/", {"planilha": planilha(linhas)})
        self.assertContains(tela, "convite por e-mail a 2 pessoas sem senha")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/carga/", {"conferida": tela.context["conferida"], "convidar": "on"})
        self.assertEqual({m.to[0] for m in mail.outbox}, {"nova@empresa.com", "lia@empresa.com"})  # a Ana já foi

    def gravar_carga(self, *pessoas):
        tela = self.client.post("/carga/", {"planilha": planilha(pessoas, [(f"Programa {len(pessoas)}",)])})
        resposta = self.client.post("/carga/", {"conferida": tela.context["conferida"], "convidar": "on"}, follow=True)
        return [str(m) for m in resposta.context["messages"]]

    def test_o_que_a_tela_da_carga_diz_dos_convites(self):
        self.assertEqual(
            self.gravar_carga(("Nova", "nova@empresa.com", "")),
            ["Cadastrados: 1 pessoa, 1 programa, 0 códigos. 1 convite por e-mail saindo agora."],
        )
        P.objects.update(convite="")
        self.assertEqual(self.gravar_carga(), ["Cadastrados: 0 pessoas, 1 programa, 0 códigos."])  # ninguém a convidar

    @override_settings(DEMO=True)
    def test_na_demonstracao_a_carga_nao_convida(self):
        self.assertEqual(self.gravar_carga(("Nova", "nova@empresa.com", "")), ["Cadastrados: 1 pessoa, 1 programa, 0 códigos."])
        self.assertEqual(P.objects.get(user__email="nova@empresa.com").convite, "")

    def test_a_lista_so_fala_do_convite_de_quem_pode_receber(self):
        P.objects.filter(user=self.ana).update(convite=P.CONVITE_NA_FILA)
        self.assertContains(self.client.get("/gestao-cadastros/"), "Convite na fila")
        papel = RegraUsuario.objects.create(user=self.ana, role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.assertNotContains(self.client.get("/gestao-cadastros/"), "Convite na fila")
        papel.delete()
        User.objects.filter(pk=self.ana.pk).update(is_active=False)
        self.assertNotContains(self.client.get("/gestao-cadastros/"), "Convite na fila")


@ENDERECO
class ConviteNaTarefaTest(BaseReembolso):
    def test_conta_o_que_houve(self):
        from intra.management.commands.tarefas_do_dia import Command, Falhou, Pendente

        def na_fila(*nomes):
            for nome in nomes:
                user = User.objects.create_user(f"{nome}@empresa.com", f"{nome}@empresa.com")
                P.objects.update_or_create(user=user, defaults={"nome_solicitante": nome, "convite": P.CONVITE_NA_FILA})

        na_fila("ana")
        self.assertFalse(issubclass(Pendente, CommandError))
        with mock.patch.object(convites, "send_mail", side_effect=OSError):
            with self.assertRaises(Pendente):
                Command().convites()
            na_fila("b", "c")
            with self.assertRaises(Falhou) as erro:
                Command().convites()
        self.assertNotIsInstance(erro.exception, Pendente)
        with mock.patch.object(convites, "POR_DIA", 2):  # esperar o dia seguinte não é falha
            for saem in (2, 0):
                self.assertEqual(Command().convites(), f"{saem} enviado(s). 1 ficou para a próxima vez. Já saíram os 2 de hoje.")
        self.assertEqual(Command().convites(), "1 enviado(s).")
        self.assertEqual(Command().convites(), "nenhum na fila.")
        na_fila("d", "e", "f", "g")  # saiu um e os outros não: o servidor manda, e alguém confere os endereços
        with mock.patch.object(convites, "send_mail", side_effect=[1, OSError, OSError, OSError]), self.assertRaises(Pendente):
            Command().convites()
