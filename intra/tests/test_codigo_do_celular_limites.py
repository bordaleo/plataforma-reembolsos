"""Código do celular: relógio, QR code, sessão presa, tudo ou nada, painel e envios que chegam juntos."""
import re
import threading
from datetime import datetime, timedelta, timezone as fuso
from io import StringIO
from unittest import mock

from django.contrib.admin.models import LogEntry
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connections
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import get_resolver, reverse
from reportlab.graphics.barcode import qrencoder

from intra import cadastro, empresa, protecao, segundo_fator, tentativas
from intra.models import Configuracao, MudancaAcesso, SegundoFator, TentativaAcesso

from .base import SENHA, BaseReembolso, User
from .test_codigo_do_celular import CELULAR, CODIGO, ENTRAR, LIMITE, PERFIL, BaseCelular


class RelogioTest(SimpleTestCase):
    def test_relogio_passo_de_30_segundos(self):
        with mock.patch.object(segundo_fator.timezone, "now", return_value=datetime.fromtimestamp(1111111109, fuso.utc)):
            self.assertEqual(segundo_fator.codigo("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", segundo_fator._passo_do_relogio()), "081804")

    def test_segredo_de_160_bits(self):
        self.assertEqual(len(segundo_fator.novo_segredo()), 32)


class QrTest(BaseCelular):
    def test_endereco_leva_o_segredo_e_a_conta(self):
        self.dono.email = "a:b&c@example.test"
        marca = mock.Mock(nome="Acme: R&D Ltda")
        marca.nome = "Acme: R&D Ltda"
        with mock.patch.object(empresa, "atual", return_value=marca):
            self.assertEqual(
                segundo_fator.endereco(self.dono, "ABCD"),
                "otpauth://totp/Acme%20%20R%26D%20Ltda:a%20b%26c%40example.test?secret=ABCD&issuer=Acme%20%20R%26D%20Ltda",
            )

    def test_qr_code_mostra_o_endereco_da_tela(self):
        self.entrar(self.dono)
        tela = self.client.get(CELULAR)
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        self.assertIn(f"secret={segredo}&", tela.context["endereco"])
        qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
        qr.addData(tela.context["endereco"])
        qr.make()
        lado = range(qr.getModuleCount())
        pontos = {(int(x), int(y)) for x, y in re.findall(r"M(\d+) (\d+)h1v1h-1z", tela.content.decode())}
        self.assertEqual(pontos, {(coluna, linha) for linha in lado for coluna in lado if qr.isDark(linha, coluna)})


class NaEntradaTest(BaseCelular):
    def test_codigo_anterior_ao_ultimo_usado_nao_entra(self):
        self.ligar(self.dono)
        anterior, adiantado = self.certo(self.dono), self.certo(self.dono, 1)
        self.senha_certa(self.dono)
        self.client.post(CODIGO, {"codigo": adiantado})
        self.assertTrue(self.dentro())
        self.client.logout()
        self.senha_certa(self.dono)
        self.assertContains(self.client.post(CODIGO, {"codigo": anterior}), "já foi usado")
        self.assertFalse(self.dentro())

    def test_numeros_de_largura_inteira(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono).translate({48 + n: 0xFF10 + n for n in range(10)})})
        self.assertTrue(self.dentro())

    def test_conta_desativada_na_sessao_presa(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        User.objects.filter(pk=self.dono.pk).update(is_active=False)
        self.assertEqual(self.client.get(PERFIL).status_code, 302)
        self.assertEqual(self.client.get(reverse("intra:privacidade")).status_code, 200)

    def test_conta_desativada_no_meio_nao_confere_nem_liga(self):
        reservas = self.ligar(self.dono)
        User.objects.filter(pk=self.dono.pk).update(is_active=False)
        self.assertEqual(segundo_fator.conferir(self.dono, self.certo(self.dono)), segundo_fator.MUDOU)
        self.assertEqual(segundo_fator.conferir(self.dono, reserva=reservas[0]), segundo_fator.MUDOU)
        SegundoFator.objects.all().delete()
        novo = segundo_fator.novo_segredo()
        self.assertEqual(segundo_fator.ligar(self.dono, novo, segundo_fator.codigo(novo, self.passo)), (segundo_fator.MUDOU, []))

    def test_codigo_tirado_no_meio(self):
        self.assertEqual(segundo_fator.conferir(self.dono, "123456"), segundo_fator.MUDOU)
        self.assertEqual(segundo_fator.novas_reservas(self.dono, "123456"), (segundo_fator.MUDOU, []))
        self.assertEqual(segundo_fator.desligar(self.dono, "123456"), segundo_fator.MUDOU)

    def test_a_tela_do_codigo_nao_fica_guardada(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.assertIn("no-store", self.client.get(CODIGO)["Cache-Control"])

    def test_segredo_da_sessao_com_chave_antiga(self):
        self.entrar(self.dono)
        self.client.get(CELULAR)
        with override_settings(DADOS_CHAVES_SECRETAS=["z" * 40], TEM_DADOS_CHAVE=True):
            self.assertEqual(self.client.get(CELULAR).status_code, 200)

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_solto_uma_vez_continua_solto(self):
        self.ligar(self.financeiro)
        self.senha_certa(self.financeiro)
        SegundoFator.objects.all().delete()
        self.assertTrue(self.dentro())
        Configuracao.objects.create(exigir_segundo_fator=True)
        self.assertTrue(self.dentro())


@override_settings(PERSONALIZACAO_ATIVA=True)
class QuemEExigidoTest(BaseCelular):
    def test_equipe_e_superusuario_separados(self):
        Configuracao.objects.create(exigir_segundo_fator=True)
        for nome, dados in (("equipe", {"is_staff": True}), ("super", {"is_superuser": True})):
            user = self.pessoa(nome)
            User.objects.filter(pk=user.pk).update(**dados)
            self.client.logout()
            self.senha_certa(user)
            self.assertRedirects(self.client.get(PERFIL), f"{CELULAR}?next=%2Fmeu-perfil%2F")

    def test_saida_da_tela_de_reservas_nao_leva_para_fora(self):
        Configuracao.objects.create(exigir_segundo_fator=True)
        self.senha_certa(self.financeiro)
        fora = f"{CELULAR}?next=https://site.test/"
        self.client.get(fora)
        segredo = protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO])
        resposta = self.client.post(fora, {"acao": "ligar", "senha": SENHA, "codigo": segundo_fator.codigo(segredo, self.passo)})
        self.assertContains(resposta, "Guarde estes códigos")
        self.assertNotContains(resposta, "site.test")


class MudarTest(BaseCelular):
    def test_gerar_reservas_pede_a_senha(self):
        self.entrar(self.dono)
        self.ligar(self.dono)
        antes = SegundoFator.objects.get().reservas
        dados = {"acao": "reservas", "senha": "errada", "codigo_atual": self.certo(self.dono)}
        self.assertContains(self.client.post(CELULAR, dados), "Senha incorreta")
        self.assertEqual(SegundoFator.objects.get().reservas, antes)

    def test_trocar_de_celular_avisa_registra_e_muda_a_data(self):
        self.ligar(self.dono)
        velha = datetime.now(fuso.utc) - timedelta(days=90)
        SegundoFator.objects.update(ligado_em=velha)
        novo = segundo_fator.novo_segredo()
        erro, _ = segundo_fator.ligar(self.dono, novo, segundo_fator.codigo(novo, self.passo), self.certo(self.dono))
        self.assertEqual(erro, "")
        self.assertIn("trocado para outro celular", mail.outbox[-1].body)
        self.assertEqual(MudancaAcesso.objects.filter(o_que=MudancaAcesso.CELULAR_LIGADO).count(), 2)
        self.assertGreater(SegundoFator.objects.get().ligado_em, velha + timedelta(days=80))

    def test_desligar_com_codigo_de_reserva(self):
        self.entrar(self.dono)
        reservas = self.ligar(self.dono)
        self.client.post(CELULAR, {"acao": "desligar", "senha": SENHA, "reserva": reservas[0]})
        self.assertFalse(SegundoFator.objects.exists())

    def test_tirar_zera_os_erros_do_codigo_e_so_os_dela(self):
        self.ligar(self.dono)
        for user in (self.dono, self.colega):
            for _ in range(LIMITE):
                tentativas.registrar(tentativas.CODIGO, user)
        self.entrar(self.financeiro)
        self.client.post(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {"tirar_celular": "1"})
        self.assertFalse(tentativas.bloqueado(tentativas.CODIGO, self.dono))
        self.assertTrue(tentativas.bloqueado(tentativas.CODIGO, self.colega))

    def test_codigo_certo_nao_zera_os_erros_de_senha(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        tentativas.registrar(tentativas.SENHA, self.dono)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.assertTrue(TentativaAcesso.objects.filter(tipo=tentativas.SENHA).exists())


class ContagemTest(BaseCelular):
    def test_o_limite_e_de_15_em_24_horas(self):
        self.assertEqual(tentativas.LIMITES[tentativas.CODIGO], 15)
        self.assertEqual(tentativas.JANELAS[tentativas.CODIGO], timedelta(hours=24))

    def test_codigos_errados_que_chegam_juntos_nao_passam_do_limite(self):
        for _ in range(LIMITE):
            tentativas.registrar(tentativas.CODIGO, self.dono)
        certo, chamadas = tentativas._algum_cheio, []

        def primeiro_ainda_nao_ve(tipo, chaves, sobra=0):
            chamadas.append(sobra)
            return certo(tipo, chaves, sobra) if len(chamadas) > 1 else False

        with mock.patch.object(tentativas, "_algum_cheio", primeiro_ainda_nao_ve):
            self.assertEqual(tentativas.registrar(tentativas.CODIGO, self.dono), [])

    def test_o_acerto_de_um_nao_zera_os_erros_do_colega(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        tentativas.registrar(tentativas.CODIGO, self.colega)
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.assertEqual(TentativaAcesso.objects.filter(tipo=tentativas.CODIGO).count(), 1)


class SessaoPresaTest(BaseCelular):
    ABERTAS = {"logout", "login", "privacidade", "manual", "marca_logo", "saude", "sessao", "login_codigo"}

    def test_nenhuma_outra_rota_abre_por_metodo_nenhum(self):
        self.ligar(self.financeiro)
        self.senha_certa(self.financeiro)
        rotas = get_resolver("intra.urls").reverse_dict
        for nome in {n for n in rotas if isinstance(n, str)} - self.ABERTAS:
            parametros = rotas.getlist(nome)[0][0][0][1]
            args = {"uidb64": "x", "token": "y"}
            endereco = reverse(f"intra:{nome}", args=[args.get(p, 1) for p in parametros])
            for metodo in ("get", "head", "post", "put", "patch", "delete", "options"):
                resposta = getattr(self.client, metodo)(endereco)
                self.assertEqual(resposta.status_code, 302, (nome, metodo))
                self.assertTrue(resposta["Location"].startswith(CODIGO), (nome, metodo))

    def test_volta_para_o_endereco_com_todos_os_filtros(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        resposta = self.client.get("/meu-perfil/?a=1&b=2")
        resposta = self.client.post(resposta["Location"], {"codigo": self.certo(self.dono)})
        self.assertRedirects(resposta, "/meu-perfil/?a=1&b=2", fetch_redirect_response=False)

    @override_settings(PERSONALIZACAO_ATIVA=True)
    def test_o_logotipo_abre_na_tela_do_codigo(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.assertNotEqual(self.client.get(reverse("intra:marca_logo")).status_code, 302)


class TudoOuNadaTest(BaseCelular):
    def falhar(self):
        return mock.patch.object(segundo_fator, "_anotar", side_effect=RuntimeError)

    def test_reserva_so_se_gasta_se_ficou_registrada(self):
        reservas = self.ligar(self.dono)
        with self.falhar(), self.assertRaises(RuntimeError):
            segundo_fator.conferir(self.dono, reserva=reservas[0])
        self.assertEqual(len(SegundoFator.objects.get().reservas.split()), 10)

    def test_ligar_desfaz_tudo_se_falhar(self):
        novo = segundo_fator.novo_segredo()
        with self.falhar(), self.assertRaises(RuntimeError):
            segundo_fator.ligar(self.dono, novo, segundo_fator.codigo(novo, self.passo))
        self.assertFalse(SegundoFator.objects.exists())

    def test_conferir_trava_a_conta_e_depois_o_codigo(self):
        self.ligar(self.dono)
        ordem, contas, fatores = [], segundo_fator.travar_contas, SegundoFator.objects.select_for_update
        with mock.patch.object(segundo_fator, "travar_contas", side_effect=lambda *p: ordem.append("conta") or contas(*p)), \
                mock.patch.object(SegundoFator.objects, "select_for_update", side_effect=lambda: ordem.append("codigo") or fatores()):
            self.assertEqual(segundo_fator.conferir(self.dono, self.certo(self.dono)), "")
        self.assertEqual(ordem, ["conta", "codigo"])


class PainelTest(BaseCelular):
    def setUp(self):
        super().setUp()
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(self.raiz)
        self.lista = reverse("admin:intra_segundofator_changelist")

    def test_nao_cria_nem_altera(self):
        self.ligar(self.dono)
        pk = SegundoFator.objects.get().pk
        self.assertEqual(self.client.get(reverse("admin:intra_segundofator_add")).status_code, 403)
        self.assertEqual(self.client.post(reverse("admin:intra_segundofator_change", args=[pk]), {}).status_code, 403)

    def test_em_lote_avisa_cada_um_e_registra_no_painel(self):
        self.ligar(self.dono)
        self.ligar(self.colega)
        pks = list(SegundoFator.objects.values_list("pk", flat=True))
        with self.captureOnCommitCallbacks(execute=True):
            resposta = self.client.post(self.lista, {"action": "delete_selected", "_selected_action": pks, "post": "yes"}, follow=True)
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), [self.colega.email, self.dono.email])
        self.assertEqual(LogEntry.objects.count(), 2)
        self.assertContains(resposta, "2 excluído(s).")

    def test_ja_tirado_no_meio_nao_avisa(self):
        self.ligar(self.dono)
        fator = SegundoFator.objects.get()
        with mock.patch.object(segundo_fator, "tirar", return_value=False), self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("admin:intra_segundofator_delete", args=[fator.pk]), {"post": "yes"})
        self.assertEqual(mail.outbox, [])

    def test_quem_perdeu_o_papel_no_meio_nao_tira(self):
        self.ligar(self.dono)
        self.entrar(self.financeiro)
        certo = cadastro.travar

        def perder(*args):
            self.financeiro.regras_usuario.all().delete()
            return certo(*args)

        with mock.patch.object(cadastro, "travar", perder):
            self.client.post(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {"tirar_celular": "1"})
        self.assertTrue(SegundoFator.objects.exists())

    def test_comando_por_email_e_com_nome_repetido(self):
        self.ligar(self.dono)
        call_command("tirar_codigo_do_celular", "DONO@example.test", stdout=StringIO())
        self.assertFalse(SegundoFator.objects.exists())
        self.ligar(self.dono)
        User.objects.create_user("dono@example.test", "outro@example.test", SENHA)
        with self.assertRaises(CommandError):
            call_command("tirar_codigo_do_celular", "dono@example.test", stdout=StringIO())
        self.assertTrue(SegundoFator.objects.exists())

    def test_sem_a_chave_de_dados_o_painel_ainda_desliga(self):
        self.ligar(self.dono)
        apagar = reverse("admin:intra_segundofator_delete", args=[SegundoFator.objects.get().pk])
        with override_settings(DADOS_CHAVES_SECRETAS=["z" * 40], TEM_DADOS_CHAVE=True):
            self.assertContains(self.client.get(self.lista), self.dono.username)
            self.assertEqual(self.client.get(apagar).status_code, 200)
            self.client.post(apagar, {"post": "yes"})
        self.assertFalse(SegundoFator.objects.exists())


class EnvioRepetidoTest(BaseCelular):
    def test_ligar_duas_vezes_mostra_os_mesmos_codigos(self):
        segredo = segundo_fator.novo_segredo()
        codigo = segundo_fator.codigo(segredo, self.passo)
        primeiro = segundo_fator.ligar(self.dono, segredo, codigo)
        self.assertEqual(segundo_fator.ligar(self.dono, segredo, codigo), primeiro)
        self.assertEqual(len(primeiro[1]), 10)
        self.assertEqual(MudancaAcesso.objects.count(), 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(TentativaAcesso.objects.filter(tipo=tentativas.CODIGO).exists())
        # Sem um código válido, repetir não mostra nada.
        self.assertEqual(segundo_fator.ligar(self.dono, segredo, segundo_fator.codigo(segredo, self.passo + 9)), (segundo_fator.ERRADO, []))

    def test_as_telas_seguram_o_segundo_clique(self):
        self.ligar(self.dono)
        self.senha_certa(self.dono)
        self.assertContains(self.client.get(CODIGO), "js/codigo_do_celular.js")
        self.client.post(CODIGO, {"codigo": self.certo(self.dono)})
        self.assertContains(self.client.get(CELULAR), "js/codigo_do_celular.js")

    def test_campo_vazio_nao_conta_como_erro(self):
        self.entrar(self.dono)
        self.ligar(self.dono)
        self.client.get(CELULAR)
        novo = segundo_fator.codigo(protecao.decifrar(self.client.session[segundo_fator.SEGREDO_NOVO]), self.passo)
        for dados in ({"acao": "ligar", "codigo": novo}, {"acao": "desligar"}, {"acao": "reservas", "codigo_atual": " - "}):
            self.assertContains(self.client.post(CELULAR, {"senha": SENHA, **dados}), segundo_fator.VAZIO)
        self.assertFalse(TentativaAcesso.objects.filter(tipo=tentativas.CODIGO).exists())

    def test_o_aviso_so_sai_depois_de_gravado(self):
        novo = segundo_fator.novo_segredo()
        with mock.patch.object(segundo_fator, "_ligar", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            segundo_fator.ligar(self.dono, novo, segundo_fator.codigo(novo, self.passo))
        self.ligar(self.dono)
        with mock.patch.object(segundo_fator, "_anotar", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            segundo_fator.desligar(self.dono, self.certo(self.dono))
        self.assertEqual(mail.outbox, [])


class ReservasNoFimTest(BaseCelular):
    def entrar_com_reserva(self, sobram):
        reservas = self.ligar(self.dono)
        fator = SegundoFator.objects.get()
        fator.reservas = " ".join(fator.reservas.split()[:sobram + 1])
        fator.save()
        self.senha_certa(self.dono)
        return self.client.post(CODIGO, {"reserva": reservas[0]}, follow=True)

    def test_o_ultimo_diz_a_quem_pedir_ajuda(self):
        resposta = self.entrar_com_reserva(0)
        self.assertContains(resposta, "Era o último")
        self.assertContains(resposta, '<li data-tipo="fica info">')  # entrou: não é "Não deu certo"
        self.assertContains(resposta, "financeiro desligue")
        self.assertNotContains(resposta, "cadastre o novo")

    def test_com_um_ainda_da_para_trocar(self):
        self.assertContains(self.entrar_com_reserva(1), "Resta 1.")

    def test_desligado_logo_depois_de_conferir(self):
        reservas = self.ligar(self.dono)
        self.senha_certa(self.dono)
        certo = segundo_fator.conferir

        def e_desligar(*args):
            erro = certo(*args)
            SegundoFator.objects.all().delete()
            return erro

        with mock.patch.object(segundo_fator, "conferir", e_desligar):
            self.assertEqual(self.client.post(CODIGO, {"reserva": reservas[0]}).status_code, 302)
        self.assertTrue(self.dentro())


@skipUnlessDBFeature("has_select_for_update")
class JuntosTest(TransactionTestCase):
    pessoa = BaseReembolso.pessoa

    def test_o_mesmo_codigo_em_quatro_entradas_ao_mesmo_tempo(self):
        cache.clear()
        dono, passo = self.pessoa("dono"), 60_000_000
        with mock.patch.object(segundo_fator, "_passo_do_relogio", return_value=passo):
            segredo = segundo_fator.novo_segredo()
            _, reservas = segundo_fator.ligar(dono, segredo, segundo_fator.codigo(segredo, passo - 1))
            for dados in ({"codigo": segundo_fator.codigo(segredo, passo)}, {"reserva": reservas[0]}):
                clientes = [Client() for _ in range(4)]
                for cliente in clientes:
                    cliente.post(ENTRAR, {"email": dono.email, "password": SENHA})
                largada, respostas = threading.Barrier(4), []

                def enviar(cliente):
                    try:
                        largada.wait(20)
                        respostas.append(cliente.post(CODIGO, dados).status_code)
                    finally:
                        connections.close_all()

                fios = [threading.Thread(target=enviar, args=[cliente]) for cliente in clientes]
                for fio in fios:
                    fio.start()
                for fio in fios:
                    fio.join(30)
                self.assertEqual(sorted(respostas), [200, 200, 200, 302], dados.keys())
