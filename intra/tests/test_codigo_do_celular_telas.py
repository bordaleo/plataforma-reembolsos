"""Código do celular: o que cada formulário envia, de quem é cada informação e as travas de cada mudança."""
import re
from io import BytesIO, StringIO
from unittest import mock
from zipfile import ZipFile

from django.core import mail
from django.core.management import call_command
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from openpyxl import load_workbook

from intra import admin as painel, privacidade, protecao, segundo_fator
from intra.management.commands import tirar_codigo_do_celular as comando
from intra.models import RegraUsuario, SegundoFator

from .base import SENHA, BaseReembolso, User
from .test_codigo_do_celular import CELULAR, CODIGO, PERFIL, BaseCelular


def formularios(resposta):
    """Os campos de cada formulário da tela, na ordem, e o endereço de envio."""
    return [
        (re.search(r'action="([^"]*)"', f)[1], set(re.findall(r'<(?:input|button|select)[^>]*\bname="([^"]+)"', f)))
        for f in re.findall(r"<form.*?</form>", resposta.content.decode(), re.S)
    ]


class FormulariosTest(BaseCelular):
    def test_tela_do_codigo(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        volta = f"{CODIGO}?next=%2Fmeu-perfil%2F%3Fa%3D1%26b%3D2"
        self.assertEqual(formularios(self.client.get(volta)), [
            (volta, {"csrfmiddlewaretoken", "codigo"}), (volta, {"csrfmiddlewaretoken", "reserva"}),
        ])

    def test_tela_de_trocar_gerar_e_desligar(self):
        self.entrar(self.dono)
        self.ligar(self.dono)
        tela = self.client.get(f"{CELULAR}?next=/dashboard/")
        base = {"csrfmiddlewaretoken", "acao", "senha", "codigo_atual"}
        self.assertEqual(formularios(tela), [
            (f"{CELULAR}?next=%2Fdashboard%2F", base | {"codigo", "reserva"}), (CELULAR, base), (CELULAR, base | {"reserva"}),
        ])
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        self.assertEqual(re.search(r'class="chave">([^<]+)<', tela.content.decode())[1].replace(" ", ""), segredo)

    def test_gestao_de_cadastros(self):
        self.ligar(self.dono)
        self.entrar(self.financeiro)
        tela = self.client.get(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]))
        self.assertIn({"csrfmiddlewaretoken", "tirar_celular"}, [campos for _, campos in formularios(tela)])

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_configuracoes(self):
        self.entrar(self.financeiro)
        self.assertContains(self.client.get(reverse("intra:configuracao")), 'name="exigir_segundo_fator"')


class SoDaPessoaTest(BaseCelular):
    def test_excluir_uma_conta_nao_tira_o_codigo_das_outras(self):
        self.ligar(self.dono)
        self.ligar(self.colega)
        privacidade.excluir(self.dono, self.financeiro)
        self.assertEqual(SegundoFator.objects.get().user, self.colega)

    def test_perfil_e_gestao_mostram_o_da_pessoa(self):
        self.ligar(self.colega)
        self.entrar(self.dono)
        self.assertContains(self.client.get(PERFIL), "Desligado.")
        self.assertNotContains(self.client.get(CELULAR), 'value="desligar"')

    def celular_na_copia(self, user):
        self.client.force_login(user)
        if SegundoFator.objects.filter(user=user).exists():
            self.client.post(CODIGO, {"codigo": self.certo(user)})
        resposta = self.client.post(reverse("intra:meus_dados_baixar"))
        pacote = ZipFile(BytesIO(b"".join(resposta.streaming_content) if resposta.streaming else resposta.content))
        livro = load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))
        return next(linha[1].value for aba in livro for linha in aba.iter_rows() if linha[0].value == "Código do celular")

    def test_copia_dos_dados_diz_desde_quando(self):
        self.ligar(self.dono)
        self.assertNotEqual(self.celular_na_copia(self.dono), "Desligado")
        self.assertEqual(self.celular_na_copia(self.colega), "Desligado")

    def test_abrir_um_endereco_nao_desliga(self):
        self.ligar(self.dono)
        self.entrar(self.financeiro)
        self.client.get(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {"tirar_celular": "1"})
        self.assertTrue(SegundoFator.objects.exists())

    def test_email_do_financeiro_diz_o_que_mudou(self):
        self.ligar(self.dono)
        self.entrar(self.financeiro)
        endereco = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        self.client.post(endereco, {"tirar_celular": "1"})
        self.assertIn("desligou o código do celular", mail.outbox[-1].body)
        self.ligar(self.dono)
        with mock.patch("intra.views.cadastros.avisar_troca", return_value=False):
            self.assertContains(self.client.post(endereco, {"tirar_celular": "1"}, follow=True), "conte à pessoa")


class ForcaTest(BaseCelular):
    def test_reserva_tem_12_letras_sorteadas_sem_as_que_confundem(self):
        # Sem limite de tentativas, o tamanho é a única proteção.
        with mock.patch.object(segundo_fator.secrets, "choice", wraps=segundo_fator.secrets.choice) as sorteio:
            reservas = self.ligar(self.dono)
        self.assertEqual(sorteio.call_count, 120)
        for reserva in reservas:
            self.assertRegex(reserva, r"^[A-HJKMNP-Z2-9]{4}(-[A-HJKMNP-Z2-9]{4}){2}$")


class TravasTest(BaseCelular):
    def ordem(self, acao):
        ordem, contas, fatores = [], segundo_fator.travar_contas, SegundoFator.objects.select_for_update
        with mock.patch.object(segundo_fator, "travar_contas", side_effect=lambda *p: ordem.append("conta") or contas(*p)), \
                mock.patch.object(SegundoFator.objects, "select_for_update", side_effect=lambda: ordem.append("codigo") or fatores()):
            acao()
        return ordem

    def test_toda_mudanca_trava_a_conta_e_depois_o_codigo(self):
        self.ligar(self.dono)
        novo = segundo_fator.novo_segredo()
        for acao in (
            lambda: segundo_fator.novas_reservas(self.dono, ""), lambda: segundo_fator.desligar(self.dono),
            lambda: segundo_fator.ligar(self.dono, novo, segundo_fator.codigo(novo, self.passo)),
        ):
            self.assertEqual(self.ordem(acao), ["conta", "codigo"])

    def test_painel_e_comando_travam_as_contas(self):
        self.ligar(self.dono)
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(raiz)
        with mock.patch.object(painel, "travar_contas", wraps=painel.travar_contas) as trava:
            self.client.post(reverse("admin:intra_segundofator_delete", args=[SegundoFator.objects.get().pk]), {"post": "yes"})
        trava.assert_called_once_with(raiz.pk, self.dono.pk)
        self.ligar(self.dono)
        with mock.patch.object(comando, "travar_contas", wraps=comando.travar_contas) as trava:
            call_command("tirar_codigo_do_celular", self.dono.email, stdout=StringIO())
        trava.assert_called_once_with(self.dono.pk)


@skipUnlessDBFeature("has_select_for_update")
class CadaUmNaSuaTransacaoTest(TransactionTestCase):
    """TestCase já abre uma transação, e esconde a falta de outra: no PostgreSQL, travar fora dela dá erro."""

    pessoa = BaseReembolso.pessoa

    def test_todas_as_mudancas(self):
        dono, chefe = self.pessoa("dono"), self.pessoa("fin", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        novo = segundo_fator.novo_segredo()

        def ligar():
            with mock.patch.object(segundo_fator, "_passo_do_relogio", return_value=60_000_000):
                self.assertEqual(segundo_fator.ligar(dono, novo, segundo_fator.codigo(novo, 60_000_000))[0], "")

        ligar()
        with mock.patch.object(segundo_fator, "_passo_do_relogio", return_value=60_000_002):
            self.assertEqual(segundo_fator.novas_reservas(dono, segundo_fator.codigo(novo, 60_000_002))[0], "")
        with mock.patch.object(segundo_fator, "_passo_do_relogio", return_value=60_000_004):
            self.assertEqual(segundo_fator.desligar(dono, segundo_fator.codigo(novo, 60_000_004)), "")
        ligar()
        call_command("tirar_codigo_do_celular", dono.email, stdout=StringIO())
        for quem, endereco, dados in (
            (chefe, lambda: reverse("intra:gestao_cadastro_editar", args=[dono.pk]), {"tirar_celular": "1"}),
            (raiz, lambda: reverse("admin:intra_segundofator_changelist"),
             {"action": "delete_selected", "_selected_action": [0], "post": "yes"}),
        ):
            ligar()
            if "_selected_action" in dados:
                dados["_selected_action"] = [SegundoFator.objects.get().pk]
            self.client.force_login(quem)
            self.client.post(endereco(), dados)
            self.assertFalse(SegundoFator.objects.exists(), quem)
