"""Código do celular: segundo passo da entrada, códigos de reserva, obrigação por empresa e celular perdido."""
from datetime import datetime, timedelta, timezone as fuso
from io import BytesIO, StringIO
from tempfile import TemporaryDirectory
from unittest import mock
from zipfile import ZipFile

from django.conf import settings
from django.core import mail
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from openpyxl import load_workbook

from intra import privacidade, protecao, segundo_fator, tentativas
from intra.models import Configuracao, MudancaAcesso, MudancaRegra, PerfilSolicitante, RegraUsuario, SegundoFator, TentativaAcesso

from .base import SENHA, BaseReembolso, User

ENTRAR = reverse("intra:login")
CODIGO = reverse("intra:login_codigo")
CELULAR = reverse("intra:codigo_do_celular")
PERFIL = reverse("intra:meu_perfil")
LIMITE = tentativas.LIMITES[tentativas.CODIGO]


class ContaTest(SimpleTestCase):
    def test_numeros_da_rfc_6238(self):
        segredo = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        for segundos, esperado in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
            self.assertEqual(segundo_fator.codigo(segredo, segundos // 30), esperado)


class BaseCelular(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.passo = 60_000_000
        relogio = mock.patch.object(segundo_fator, "_passo_do_relogio", side_effect=lambda: self.passo)
        relogio.start()
        self.addCleanup(relogio.stop)

    def ligar(self, user):
        segredo = segundo_fator.novo_segredo()
        erro, reservas = segundo_fator.ligar(user, segredo, segundo_fator.codigo(segredo, self.passo))
        self.assertEqual(erro, "")
        self.passo += 2
        mail.outbox.clear()
        return reservas

    def certo(self, user, passo=0):
        return segundo_fator.codigo(SegundoFator.objects.get(user=user).segredo, self.passo + passo)

    def errado(self, user):
        certos = {self.certo(user, passo) for passo in (-1, 0, 1)}
        return next(c for c in ("000000", "111111", "222222", "333333") if c not in certos)

    def senha_certa(self, user, proxima=""):
        return self.client.post(ENTRAR + (f"?next={proxima}" if proxima else ""), {"email": user.email, "password": SENHA})

    def dentro(self):
        return self.client.get(PERFIL).status_code == 200


class EntradaTest(BaseCelular):
    def test_sem_codigo_ligado_entra_como_antes(self):
        self.assertRedirects(self.senha_certa(self.dono), "/", fetch_redirect_response=False)
        self.assertTrue(self.dentro())

    def test_so_a_senha_nao_abre_nada(self):
        for user in (self.dono, self.chefe, self.financeiro):
            self.ligar(user)
            self.client.logout()
            self.senha_certa(user)
            sol = self.solicitacao(user=self.dono)
            for nome, args in (
                ("home", []), ("meu_perfil", []), ("meus_dados", []), ("codigo_do_celular", []), ("dashboard_gestor", []),
                ("dashboard_export_excel", []), ("gestao_cadastros", []), ("reembolso_pdf", [sol.pk]),
                ("reembolso_detalhe_json", [sol.pk]), ("completar_cadastro", []), ("aprovar_reembolsos", []),
            ):
                endereco = reverse(f"intra:{nome}", args=args)
                resposta = self.client.get(endereco)
                self.assertEqual(resposta.status_code, 302, nome)
                self.assertTrue(resposta["Location"].startswith(CODIGO), nome)

    def test_envio_sem_o_codigo_nao_grava(self):
        self.ligar(self.financeiro)
        self.senha_certa(self.financeiro)
        resposta = self.client.post(
            reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]),
            {"alterar_senha": "1", "nova_senha": "outra-senha-77", "confirmar_senha": "outra-senha-77"}, follow=True,
        )
        self.assertContains(resposta, "não foi gravado")
        self.dono.refresh_from_db()
        self.assertTrue(self.dono.check_password(SENHA))

    def test_codigo_certo_entra_e_volta_para_a_tela_pedida(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        resposta = self.client.get("/meu-perfil/?aba=1")
        self.assertRedirects(resposta, f"{CODIGO}?next=%2Fmeu-perfil%2F%3Faba%3D1", fetch_redirect_response=False)
        self.assertContains(self.client.get(resposta["Location"]), 'name="codigo"')
        resposta = self.client.post(resposta["Location"], {"codigo": self.certo(self.dono)})
        self.assertRedirects(resposta, "/meu-perfil/?aba=1", fetch_redirect_response=False)
        self.assertTrue(self.dentro())

    def test_nao_leva_para_fora_do_sistema(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        resposta = self.client.post(f"{CODIGO}?next=//site.test/", {"codigo": self.certo(self.dono)})
        self.assertRedirects(resposta, "/", fetch_redirect_response=False)

    def test_a_sessao_troca_de_numero(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        antes = self.client.session.session_key
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.assertNotEqual(self.client.session.session_key, antes)

    def test_aceita_espaco_e_relogio_com_pouca_diferenca(self):
        self.ligar(self.dono)
        for passo in (-1, 0, 1):
            self.client.logout()
            self.senha_certa(self.dono)
            codigo = self.certo(self.dono, passo)
            self.client.post(CODIGO, {"codigo": f" {codigo[:3]} {codigo[3:]} "})
            self.assertTrue(self.dentro(), passo)
            self.passo += 3

    def test_codigo_velho_ou_adiantado_nao_entra(self):
        self.ligar(self.dono)
        self.passo += 5
        self.senha_certa(self.dono)
        for passo in (-2, 2):
            self.assertContains(self.client.post(CODIGO, {"codigo": self.certo(self.dono, passo)}), "incorreto")
        self.assertFalse(self.dentro())

    def test_o_mesmo_codigo_nao_entra_duas_vezes(self):
        self.ligar(self.dono)
        codigo = self.certo(self.dono)
        self.senha_certa(self.dono)
        self.client.post(CODIGO, {"codigo": codigo})
        self.client.logout()
        self.senha_certa(self.dono)
        self.assertContains(self.client.post(CODIGO, {"codigo": codigo}), "já foi usado")
        self.assertFalse(self.dentro())
        self.assertFalse(TentativaAcesso.objects.filter(tipo=tentativas.CODIGO).exists())

    def test_entrada_estranha_nao_da_erro(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        for dados in ({}, {"codigo": ""}, {"codigo": "ação"}, {"codigo": "9" * 5000}, {"codigo": "١٢٣٤٥٦"}, {"reserva": "\x00"}, {"reserva": "ı" * 12}):
            self.assertEqual(self.client.post(CODIGO, dados).status_code, 200, dados)
        self.assertFalse(self.dentro())

    def test_pelo_painel_tambem_pede(self):
        chefe = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.ligar(chefe)
        self.client.post("/admin/login/?next=/admin/", {"username": "raiz", "password": SENHA})
        resposta = self.client.get("/admin/")
        self.assertRedirects(resposta, f"{CODIGO}?next=%2Fadmin%2F", fetch_redirect_response=False)
        self.client.post(resposta["Location"], {"codigo": self.certo(chefe)})
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_senha_nova_pelo_link_nao_dispensa_o_codigo(self):
        self.ligar(self.dono)
        self.dono.set_password("senha-nova-33")
        self.dono.save()
        self.client.post(ENTRAR, {"email": self.dono.email, "password": "senha-nova-33"})
        self.assertFalse(self.dentro())

    def test_quem_ja_estava_dentro_continua(self):
        self.senha_certa(self.dono)
        self.ligar(self.dono)
        self.assertTrue(self.dentro())

    def test_tirado_enquanto_a_pessoa_esperava(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        SegundoFator.objects.all().delete()
        self.assertTrue(self.dentro())

    def test_paginas_publicas_e_saida_continuam_abertas(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        for nome in ("privacidade", "manual", "saude"):
            self.assertEqual(self.client.get(reverse(f"intra:{nome}")).status_code, 200, nome)
        self.assertIsNone(self.client.get(reverse("intra:sessao")).json()["pessoa"])
        self.client.get(reverse("intra:logout"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_tela_do_codigo_sem_sessao_presa(self):
        self.assertRedirects(self.client.get(CODIGO), f"{ENTRAR}?next={CODIGO}", fetch_redirect_response=False)
        self.entrar(self.dono)
        self.assertRedirects(self.client.get(CODIGO), "/", fetch_redirect_response=False)

    @override_settings(DEMO=True)
    def test_na_demonstracao_fica_desligado(self):
        SegundoFator.objects.create(user=self.dono, segredo=segundo_fator.novo_segredo())
        self.senha_certa(self.dono)
        self.assertTrue(self.dentro())
        for resposta in (self.client.get(CELULAR), self.client.post(CELULAR, {"acao": "ligar", "senha": SENHA})):
            self.assertRedirects(resposta, PERFIL, fetch_redirect_response=False)
        self.assertNotContains(self.client.get(PERFIL), CELULAR)


class LimiteTest(BaseCelular):
    def errar(self, vezes):
        for _ in range(vezes):
            resposta = self.client.post(CODIGO, {"codigo": self.errado(self.dono)})
        return resposta

    def test_para_de_conferir_depois_do_limite(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.assertContains(self.errar(LIMITE), "incorreto")
        self.assertContains(self.client.post(CODIGO, {"codigo": self.certo(self.dono)}), "Muitos códigos errados")
        self.assertFalse(self.dentro())

    def test_entrar_de_novo_com_a_senha_nao_zera(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.errar(LIMITE)
        self.client.logout()
        self.senha_certa(self.dono)
        self.assertContains(self.client.post(CODIGO, {"codigo": self.certo(self.dono)}), "Muitos códigos errados")

    def test_o_codigo_de_reserva_entra_mesmo_no_limite(self):
        reservas = self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.errar(LIMITE)
        self.client.post(CODIGO, {"reserva": reservas[0]})
        self.assertTrue(self.dentro())
        self.assertFalse(TentativaAcesso.objects.filter(tipo=tentativas.CODIGO).exists())

    def test_vence_em_24_horas_e_nao_em_15_minutos(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.errar(LIMITE)
        codigos = TentativaAcesso.objects.filter(tipo=tentativas.CODIGO)
        for horas, entra in ((23, False), (25, True)):
            codigos.update(criada_em=datetime.now(fuso.utc) - timedelta(hours=horas))
            self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
            self.assertEqual(self.dentro(), entra, horas)

    def test_nao_tranca_a_senha_nem_a_conta_do_colega(self):
        self.ligar(self.dono)
        self.ligar(self.colega)
        self.senha_certa(self.dono)
        self.errar(LIMITE)
        self.assertFalse(tentativas.bloqueado(tentativas.SENHA, self.dono))
        self.client.logout()
        self.senha_certa(self.colega)
        self.client.post(CODIGO, {"codigo": self.certo(self.colega)})
        self.assertTrue(self.dentro())


class ReservaTest(BaseCelular):
    def test_cada_um_entra_uma_vez_e_fica_registrado(self):
        reservas = self.ligar(self.dono)
        self.assertEqual(len(set(reservas)), 10)
        self.senha_certa(self.dono)
        resposta = self.client.post(CODIGO, {"reserva": reservas[0].lower().replace("-", " ")}, follow=True)
        self.assertContains(resposta, "Restam 9")
        self.assertTrue(self.dentro())
        self.client.logout()
        self.senha_certa(self.dono)
        self.assertContains(self.client.post(CODIGO, {"reserva": reservas[0]}), "já usado")
        self.assertFalse(self.dentro())
        self.assertEqual(MudancaAcesso.objects.filter(pessoa=self.dono, o_que=MudancaAcesso.RESERVA).count(), 1)

    def test_o_de_um_nao_serve_para_outro(self):
        do_dono = self.ligar(self.dono)
        self.ligar(self.colega)
        self.senha_certa(self.colega)
        self.client.post(CODIGO, {"reserva": do_dono[0]})
        self.assertFalse(self.dentro())

    def test_gerar_outros_cancela_os_antigos(self):
        antigos = self.ligar(self.dono)
        self.entrar(self.dono)
        self.client.session.pop(segundo_fator.FALTA, None)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.passo += 1
        dados = {"acao": "reservas", "senha": SENHA, "codigo_atual": self.errado(self.dono)}
        self.assertContains(self.client.post(CELULAR, dados), "incorreto")
        resposta = self.client.post(CELULAR, {**dados, "codigo_atual": self.certo(self.dono)})
        novos = SegundoFator.objects.get().reservas.split()
        self.assertContains(resposta, segundo_fator.legivel(novos[0]))
        self.assertFalse(set(novos) & {a.replace("-", "") for a in antigos})


class LigarTest(BaseCelular):
    def novo(self, passo=0):
        return segundo_fator.codigo(protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO]), self.passo + passo)

    def enviar(self, **dados):
        return self.client.post(CELULAR, {"acao": "ligar", "senha": SENHA, **dados})

    def test_liga_mostra_os_codigos_e_avisa(self):
        self.entrar(self.dono)
        tela = self.client.get(CELULAR)
        self.assertContains(tela, "<svg")
        self.assertIn("no-store", tela["Cache-Control"])
        resposta = self.enviar(codigo=self.novo())
        fator = SegundoFator.objects.get(user=self.dono)
        for reserva in fator.reservas.split():
            self.assertContains(resposta, segundo_fator.legivel(reserva))
        self.assertEqual([m.to for m in mail.outbox], [[self.dono.email]])
        self.assertNotIn(fator.segredo, mail.outbox[0].body)
        self.assertNotIn(segundo_fator.SEGREDO_NOVO, self.client.session)
        self.assertEqual(MudancaAcesso.objects.get().o_que, MudancaAcesso.CELULAR_LIGADO)
        self.assertContains(self.client.get(PERFIL), "Restam 10")

    def test_recarregar_mantem_o_mesmo_segredo(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        antes = self.novo()
        self.client.get(CELULAR)
        self.assertEqual(self.novo(), antes)

    def test_sem_a_senha_ou_com_codigo_errado_nao_liga(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        self.assertContains(self.enviar(codigo=self.novo(), senha="errada"), "Senha incorreta")
        self.assertContains(self.enviar(codigo=self.novo(9)), "incorreto")
        self.assertFalse(SegundoFator.objects.exists())

    def test_o_codigo_usado_para_ligar_nao_entra(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        codigo = self.novo()
        self.enviar(codigo=codigo)
        self.client.logout()
        self.senha_certa(self.dono)
        self.assertContains(self.client.post(CODIGO, {"codigo": codigo}), "já foi usado")

    def test_trocar_de_celular_pede_o_atual(self):
        self.entrar(self.dono)
        reservas = self.ligar(self.dono)
        velho = SegundoFator.objects.get().segredo
        self.client.get(CELULAR)
        for extra in ({}, {"codigo_atual": self.errado(self.dono)}, {"reserva": "ABCD-ABCD-ABCD"}):
            self.assertContains(self.enviar(codigo=self.novo(), **extra), "Celular atual:")
        self.assertEqual(SegundoFator.objects.get().segredo, velho)
        self.enviar(codigo=self.novo(), codigo_atual=self.certo(self.dono))
        novo = SegundoFator.objects.get()
        self.assertNotEqual(novo.segredo, velho)
        # E com um de reserva, para quem perdeu o aparelho.
        self.passo += 2
        self.client.get(CELULAR)
        self.enviar(codigo=self.novo(), reserva=segundo_fator.legivel(novo.reservas.split()[0]))
        self.assertNotIn(SegundoFator.objects.get().segredo, (velho, novo.segredo))
        self.assertNotIn(reservas[1].replace("-", ""), SegundoFator.objects.get().reservas)

    def test_codigo_novo_errado_nao_gasta_o_de_reserva(self):
        self.entrar(self.dono)
        reservas = self.ligar(self.dono)
        self.client.get(CELULAR)
        self.enviar(codigo=self.novo(9), reserva=reservas[0])
        self.assertEqual(len(SegundoFator.objects.get().reservas.split()), 10)

    def test_desligar_pede_senha_e_codigo(self):
        self.entrar(self.dono)
        self.ligar(self.dono)
        dados = {"acao": "desligar"}
        self.enviar(**dados, senha="errada", codigo_atual=self.certo(self.dono))
        self.enviar(**dados, codigo_atual=self.errado(self.dono))
        self.enviar(**dados)
        self.assertTrue(SegundoFator.objects.exists())
        self.enviar(**dados, codigo_atual=self.certo(self.dono))
        self.assertFalse(SegundoFator.objects.exists())
        self.assertEqual(MudancaAcesso.objects.first().o_que, MudancaAcesso.CELULAR_TIRADO)
        self.assertIn("desligado", mail.outbox[-1].body)

    def test_o_segredo_fica_cifrado(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        self.assertNotIn(segredo, str(dict(self.client.session)))
        self.enviar(codigo=self.novo())
        with connection.cursor() as cursor:
            cursor.execute("SELECT segredo, reservas FROM intra_segundofator")
            gravado = cursor.fetchone()
        self.assertTrue(all(protecao.cifrado(texto) for texto in gravado))

    @override_settings(DADOS_CHAVES_SECRETAS=["n" * 40, *settings.DADOS_CHAVES_SECRETAS], TEM_DADOS_CHAVE=True)
    def test_trocar_a_chave_de_dados_leva_o_segredo(self):
        with override_settings(DADOS_CHAVES_SECRETAS=settings.DADOS_CHAVES_SECRETAS[1:]):
            self.ligar(self.dono)
        with TemporaryDirectory() as vazia, override_settings(MEDIA_ROOT=vazia):
            call_command("trocar_chave", stdout=StringIO())
        with override_settings(DADOS_CHAVES_SECRETAS=["n" * 40]):
            self.assertEqual(segundo_fator.conferir(self.dono, self.certo(self.dono)), "")


@override_settings(PERSONALIZACAO_ATIVA=True)
class ObrigatorioTest(BaseCelular):
    def exigir(self, valor=True):
        config = Configuracao.objects.first() or Configuracao()
        config.exigir_segundo_fator = valor
        config.save()

    def test_o_financeiro_cadastra_ao_entrar(self):
        self.exigir()
        PerfilSolicitante.objects.filter(user=self.financeiro).delete()
        resposta = self.senha_certa(self.financeiro, "/dashboard/")
        resposta = self.client.get(resposta["Location"])
        self.assertRedirects(resposta, f"{CELULAR}?next=%2Fdashboard%2F", fetch_redirect_response=False)
        tela = self.client.get(resposta["Location"])
        self.assertContains(tela, "Cadastre o seu para continuar")
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        dados = {"acao": "ligar", "senha": SENHA, "codigo": segundo_fator.codigo(segredo, self.passo)}
        self.assertContains(self.client.post(resposta["Location"], dados), 'href="/dashboard/"')
        self.assertEqual(self.client.get("/dashboard/").status_code, 200)

    def test_administrador_sem_cadastro_completo_tambem(self):
        self.exigir()
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.client.post("/admin/login/?next=/admin/", {"username": "raiz", "password": SENHA})
        self.assertRedirects(self.client.get("/admin/"), f"{CELULAR}?next=%2Fadmin%2F")
        self.assertFalse(SegundoFator.objects.filter(user=raiz).exists())

    def test_os_outros_nao_sao_obrigados(self):
        self.exigir()
        for user in (self.dono, self.chefe):
            self.client.logout()
            self.senha_certa(user)
            self.assertTrue(self.dentro())

    def test_quem_e_obrigado_nao_desliga(self):
        self.entrar(self.financeiro)
        self.ligar(self.financeiro)
        self.exigir()
        self.assertNotContains(self.client.get(CELULAR), 'value="desligar"')
        resposta = self.client.post(CELULAR, {"acao": "desligar", "senha": SENHA, "codigo_atual": self.certo(self.financeiro)})
        self.assertContains(resposta, "obrigatório")
        self.assertTrue(SegundoFator.objects.exists())

    def test_quem_estava_trabalhando_nao_perde_a_tela(self):
        self.senha_certa(self.financeiro)
        self.exigir()
        self.assertTrue(self.dentro())

    def test_so_vale_com_a_personalizacao_ligada(self):
        self.exigir()
        with override_settings(PERSONALIZACAO_ATIVA=False):
            self.senha_certa(self.financeiro)
            self.assertTrue(self.dentro())

    def test_a_regra_muda_na_tela_e_fica_registrada(self):
        self.entrar(self.financeiro)
        tela = reverse("intra:configuracao")
        self.client.post(tela, {"nome": "Acme", "cor": "#2c3e50", "cidade": "Campinas", "valor_km": "1.10", "versao": "", "exigir_segundo_fator": "on"})
        self.assertTrue(Configuracao.objects.get().exigir_segundo_fator)
        self.assertTrue(MudancaRegra.objects.filter(descricao="Código do celular obrigatório no financeiro: não → sim").exists())


class PerdeuTest(BaseCelular):
    def tirar(self, pessoa):
        return self.client.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), {"tirar_celular": "1"}, follow=True)

    def test_o_financeiro_tira_registra_e_avisa(self):
        self.ligar(self.dono)
        self.entrar(self.financeiro)
        tela = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        self.assertContains(self.client.get(tela), "Desligar o código")
        resposta = self.tirar(self.dono)
        self.assertContains(resposta, "Código do celular desligado, por Financeiro")
        self.assertFalse(SegundoFator.objects.exists())
        troca = MudancaAcesso.objects.first()
        self.assertEqual((troca.pessoa, troca.quem, troca.o_que), (self.dono, self.financeiro, MudancaAcesso.CELULAR_TIRADO))
        self.assertEqual([m.to for m in mail.outbox], [[self.dono.email]])
        self.tirar(self.dono)  # clique duplo
        self.assertEqual(MudancaAcesso.objects.filter(o_que=MudancaAcesso.CELULAR_TIRADO).count(), 1)
        self.assertEqual(len(mail.outbox), 1)

    def test_nao_tira_de_administrador_do_financeiro_nem_o_proprio(self):
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(self.financeiro)
        for pessoa in (outra, raiz, self.financeiro):
            self.ligar(pessoa)
            self.assertNotContains(self.client.get(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk])), "tirar_celular")
            self.assertContains(self.tirar(pessoa), "não pode ser desligado por aqui")
        self.assertEqual(SegundoFator.objects.count(), 3)
        self.assertEqual(mail.outbox, [])

    def test_os_outros_papeis_nao_tiram(self):
        self.ligar(self.dono)
        for user in (None, self.colega, self.chefe, self.dono):
            self.client.logout()
            if user:
                self.client.force_login(user)
            self.tirar(self.dono)
            self.assertTrue(SegundoFator.objects.exists(), user)

    def test_pelo_painel_so_o_administrador(self):
        self.ligar(self.financeiro)
        fator = SegundoFator.objects.get()
        apagar = reverse("admin:intra_segundofator_delete", args=[fator.pk])
        lista = reverse("admin:intra_segundofator_changelist")
        User.objects.create_user("equipe", "equipe@example.test", SENHA, is_staff=True)
        self.client.force_login(User.objects.get(username="equipe"))
        self.assertEqual(self.client.post(apagar, {"post": "yes"}).status_code, 403)
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.client.force_login(raiz)
        ver = self.client.get(reverse("admin:intra_segundofator_change", args=[fator.pk]))
        for tela in (ver, self.client.get(lista), self.client.get(apagar)):
            self.assertNotContains(tela, fator.segredo)
            self.assertNotContains(tela, fator.reservas.split()[0])
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(apagar, {"post": "yes"})
        self.assertFalse(SegundoFator.objects.exists())
        self.assertEqual(MudancaAcesso.objects.first().quem, raiz)
        self.assertEqual([m.to for m in mail.outbox], [[self.financeiro.email]])
        self.ligar(self.financeiro)
        self.client.post(lista, {"action": "delete_selected", "_selected_action": [SegundoFator.objects.get().pk], "post": "yes"})
        self.assertFalse(SegundoFator.objects.exists())
        self.assertEqual(MudancaAcesso.objects.filter(quem=raiz).count(), 2)

    def test_comando_do_servidor(self):
        raiz = User.objects.create_superuser("raiz", "", SENHA)
        self.ligar(raiz)
        call_command("tirar_codigo_do_celular", "raiz", stdout=StringIO())
        self.assertFalse(SegundoFator.objects.exists())
        self.assertIsNone(MudancaAcesso.objects.first().quem)
        for conta in ("raiz", "ninguem", ""):
            with self.assertRaises(CommandError):
                call_command("tirar_codigo_do_celular", conta, stdout=StringIO())

    def test_exclusao_dos_dados_apaga_o_segredo(self):
        self.solicitacao(pago=True, concluido=True, status="CONCLUIDO")
        self.ligar(self.dono)
        privacidade.excluir(self.dono, self.financeiro)
        self.assertTrue(User.objects.filter(pk=self.dono.pk).exists())
        self.assertFalse(SegundoFator.objects.exists())

    def test_copia_dos_dados_diz_que_esta_ligado_sem_o_segredo(self):
        self.ligar(self.dono)
        self.entrar(self.dono)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        resposta = self.client.post(reverse("intra:meus_dados_baixar"))
        pacote = ZipFile(BytesIO(b"".join(resposta.streaming_content) if resposta.streaming else resposta.content))
        livro = load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))
        texto = str([[c.value for c in linha] for aba in livro for linha in aba.iter_rows()])
        self.assertIn("Código do celular", texto)
        self.assertNotIn(SegundoFator.objects.get().segredo, texto)
