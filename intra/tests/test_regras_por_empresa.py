"""Valor do km, cidade e duas pessoas nas aprovações: cada empresa escolhe, e desligado nada muda."""
import threading
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.core import mail
from django.db import connection
from django.test import Client, RequestFactory, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from intra import decisoes, empresa, privacidade, situacao
from intra.forms import ConfiguracaoForm
from intra.models import Configuracao, MudancaRegra, RegraUsuario, TipoDespesa
from intra.pdf_folha import gerar_folha
from intra.pessoas import CONTA_PARADA
from intra.textos import nome_visivel

from .base import BaseReembolso, S, User

LIGADA = override_settings(PERSONALIZACAO_ATIVA=True)
DUAS = "As duas aprovações precisam ser de pessoas diferentes"


def texto_do_pdf(sol):
    return " ".join(p.extract_text() for p in PdfReader(BytesIO(gerar_folha(sol))).pages)


class ComRegras(BaseReembolso):
    def setUp(self):
        super().setUp()
        TipoDespesa.objects.update_or_create(
            codigo="DESLOCAMENTO", defaults={"nome": "Carro", "exige_km": True, "anexo_opcional": True}
        )
        Configuracao.objects.create(nome="Acme", valor_km="1.35", cidade="Recife", pessoas_diferentes=True)

    def enviar(self, km="100", valor_km="1.35", acao="enviar", **campos):
        dados = {
            "acao": acao, "centro_custo": "Area", "nome_gestor": self.chefe.email, "forma_pagamento": "PIX",
            "pix_chave": "x", "pix_banco": "Banco", "pix_cpf": "11144477735", "data_despesa_0": "2026-01-10",
            "tipo_despesa_0": "DESLOCAMENTO", "cod_despesa_0": "1", "descricao_0": "ida", "valor_0": "0,01", "km_0": km,
        }
        if valor_km:
            dados["valor_km"] = valor_km
        dados.update(campos)
        if "editar_id" in campos:
            dados["versao"] = situacao.versao(campos["editar_id"])
        return self.entrar(self.dono).post(reverse("intra:reembolso"), dados)

    def enviar_edicao(self, sol, **campos):
        self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_editar", args=[sol.pk]), {
            "versao": situacao.versao(sol.pk), "centro_custo": "Area", "nome_gestor": self.chefe.email,
            "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "Banco", "pix_cpf": "11144477735",
            "data_despesa_0": "2026-01-10", "tipo_despesa_0": "DESLOCAMENTO", "cod_despesa_0": "1",
            "descricao_0": "ida", "valor_0": "135,00", "km_0": "100", **campos,
        })

    def trocar_km(self, valor):
        Configuracao.objects.update(valor_km=valor)

    def avisos(self, resposta):
        return " ".join(str(m) for m in resposta.context["messages"])


class DesligadaTest(ComRegras):
    """Há uma configuração gravada, e nada dela vale."""

    def test_km_e_cidade_ficam_no_padrao(self):
        self.enviar(valor_km="1.10")
        sol = S.objects.get()
        self.assertEqual((sol.valor_total, sol.valor_km), (Decimal("110.00"), Decimal("1.10")))
        pdf = texto_do_pdf(sol)
        self.assertIn("MULTIPLICAR POR R$ 1,10", pdf)
        self.assertIn("São Paulo, ", pdf)

    def test_a_mesma_pessoa_pode_dar_as_duas(self):
        sol = self.solicitacao(status_gestor=S.STATUS_APROVADO, aprovado_por_gestor=self.financeiro)
        self.assertIn(sol, decisoes.fila_do_financeiro(self.financeiro))
        decisoes.aprovar_no_financeiro(sol.pk, self.financeiro)

    def test_modificar_ainda_da_as_duas_de_uma_vez(self):
        self.enviar(valor_km="1.10")
        sol = S.objects.get()
        self.enviar_edicao(sol, valor_0="110,00", status_admin="aguardando_pagamento")
        sol.refresh_from_db()
        self.assertEqual((sol.aprovado_por_gestor, sol.aprovado_por_gestor_admin), (self.financeiro, self.financeiro))

    def test_pagina_aberta_antes_da_atualizacao_continua_enviando(self):
        self.enviar(valor_km="")
        self.assertEqual(S.objects.get().valor_total, Decimal("110.00"))


@LIGADA
class ValorDoKmTest(ComRegras):
    def test_vale_na_tela_na_conta_e_no_pdf(self):
        resposta = self.entrar(self.dono).get(reverse("intra:reembolso"))
        self.assertContains(resposta, "km × R$ 1,35.")
        self.assertContains(resposta, 'name="valor_km" value="1.35"')
        self.assertEqual(resposta.context["tela"]["centavosPorKm"], 135)
        self.enviar()
        sol = S.objects.get()
        self.assertEqual((sol.valor_total, sol.valor_km), (Decimal("135.00"), Decimal("1.35")))
        pdf = texto_do_pdf(sol)
        self.assertIn("MULTIPLICAR POR R$ 1,35", pdf)
        self.assertIn("Recife, ", pdf)

    def test_trocado_com_a_tela_aberta_nao_grava_outro_total(self):
        self.trocar_km("0.90")
        resposta = self.enviar(valor_km="1.35")
        self.assertFalse(S.objects.exists())
        self.assertIn("O valor do km mudou para R$ 0,90", self.avisos(resposta))
        self.assertContains(resposta, 'name="valor_km" value="0.90"')
        self.enviar(valor_km="0.90")
        self.assertEqual(S.objects.get().valor_total, Decimal("90.00"))

    def test_pagina_antiga_sem_o_valor_do_km_nao_grava_outro_total(self):
        self.enviar(valor_km="")
        self.assertFalse(S.objects.exists())

    def test_troca_nao_atrapalha_quem_nao_usa_km(self):
        self.enviar(valor_km="1.10", tipo_despesa_0="PASSAGENS", valor_0="20,00", km_0="")
        self.assertEqual(S.objects.get().valor_total, Decimal("20.00"))

    def test_pedido_enviado_continua_igual(self):
        self.enviar()
        sol, antes = S.objects.get(), situacao.versao(S.objects.get().pk)
        self.trocar_km("2.00")
        self.assertIn("MULTIPLICAR POR R$ 1,35", texto_do_pdf(sol))
        self.assertEqual(situacao.versao(sol.pk), antes)
        # O financeiro abre, muda só o texto e salva.
        self.entrar(self.financeiro)
        url = reverse("intra:reembolso_admin_editar", args=[sol.pk])
        self.assertEqual(self.client.get(url).context["tela"]["centavosPorKm"], 135)
        self.enviar_edicao(sol, descricao_0="ida e volta")
        sol.refresh_from_db()
        self.assertEqual((sol.valor_total, sol.itens.get().descricao), (Decimal("135.00"), "ida e volta"))
        # E muda o km: a conta usa o valor do dia do envio.
        self.enviar_edicao(sol, km_0="50", valor_0="67,50")
        sol.refresh_from_db()
        self.assertEqual(sol.valor_total, Decimal("67.50"))

    def test_item_sem_km_guardado_usa_o_valor_do_pedido_e_nao_o_de_hoje(self):
        self.enviar()
        sol = S.objects.get()
        sol.itens.update(km=None)
        self.trocar_km("2.00")
        self.assertIn(" 100 135,00 ", f" {' '.join(texto_do_pdf(sol).split())} ")
        self.entrar(self.financeiro)
        tela = self.client.get(reverse("intra:reembolso_admin_editar", args=[sol.pk])).context["tela"]
        self.assertEqual(tela["centavosPorKm"], 135)
        self.enviar_edicao(sol, descricao_0="outra")
        item = sol.itens.get()
        self.assertEqual((item.descricao, item.valor, item.km), ("outra", Decimal("135.00"), None))

    def test_pedido_devolvido_continua_com_o_valor_do_envio(self):
        self.enviar()
        sol = S.objects.get()
        decisoes.decidir_como_gestor(sol.pk, self.chefe, False, None, "corrigir")
        self.trocar_km("2.00")
        # Também quando a pessoa guarda a correção como rascunho antes de reenviar.
        self.enviar(acao="rascunho", editar_id=sol.pk, descricao_0="corrigida")
        tela = self.client.get(reverse("intra:reembolso"), {"editar": sol.pk})
        self.assertEqual(tela.context["tela"]["centavosPorKm"], 135)
        self.enviar(editar_id=sol.pk, descricao_0="corrigida")
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.valor_total), (S.STATUS_PENDENTE, Decimal("135.00")))

    def test_devolvido_antigo_sem_a_data_da_decisao_tambem_mantem(self):
        self.enviar()
        sol = S.objects.get()
        S.objects.filter(pk=sol.pk).update(
            status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO, motivo_rejeicao_gestor="corrigir"
        )
        self.trocar_km("2.00")
        self.enviar(acao="rascunho", editar_id=sol.pk)
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.valor_total), (S.STATUS_PENDENTE, Decimal("135.00")))

    def test_rascunho_passa_para_o_valor_novo_e_avisa(self):
        self.enviar(acao="rascunho")
        sol = S.objects.get()
        self.assertEqual((sol.valor_total, sol.valor_km), (Decimal("135.00"), Decimal("1.35")))
        self.trocar_km("2.00")
        resposta = self.enviar(acao="rascunho", editar_id=sol.pk)
        self.assertIn("O valor do km mudou", self.avisos(self.client.get(resposta.url)))
        sol.refresh_from_db()
        self.assertEqual((sol.valor_total, sol.valor_km), (Decimal("200.00"), Decimal("2.00")))
        self.enviar(editar_id=sol.pk, valor_km="2.00")
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.valor_total), (S.STATUS_PENDENTE, Decimal("200.00")))

    def test_rascunho_sem_km_guardado_diz_com_que_valor_foi_salvo(self):
        self.enviar(acao="rascunho", tipo_despesa_0="PASSAGENS", valor_0="135,00", km_0="")
        sol = S.objects.get()
        TipoDespesa.objects.filter(codigo="PASSAGENS").update(exige_km=True)
        self.trocar_km("2.00")
        tela = self.client.get(reverse("intra:reembolso"), {"editar": sol.pk}).context["tela"]
        # Com os dois diferentes, a tela não adivinha o km: pede para escolher o tipo de novo.
        self.assertEqual((tela["solicitacao"]["centavos_por_km"], tela["centavosPorKm"]), (135, 200))
        self.assertIsNone(tela["solicitacao"]["itens"][0]["km"])
        # Nem com os dois iguais: o rascunho pode ser de quando o tipo não usava km. Depois de enviado, o km sai do valor.
        self.assertFalse(tela["solicitacao"]["km_sai_do_valor"])
        S.objects.filter(pk=sol.pk).update(motivo_rejeicao_gestor="corrigir")
        tela = self.client.get(reverse("intra:reembolso"), {"editar": sol.pk}).context["tela"]
        self.assertTrue(tela["solicitacao"]["km_sai_do_valor"])

    def test_maior_km_com_o_maior_valor_cabe_no_banco(self):
        self.trocar_km("99.99")
        self.enviar(km="99999999.99", valor_km="99.99")
        self.assertEqual(S.objects.get().valor_total, Decimal("9998999999.00"))


@LIGADA
class DuasPessoasTest(ComRegras):
    """Uma pessoa com os dois papéis, e outra só do financeiro."""

    def setUp(self):
        super().setUp()
        self.dois = self.pessoa("dois", RegraUsuario.ROLE_GESTOR)
        RegraUsuario.objects.create(user=self.dois, role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.sol = self.solicitacao(nome_gestor=self.dois.email)
        self.sol.itens.update(tipo_despesa="PASSAGENS", data_despesa="2026-01-10")

    def modificar(self, quem, situacao_nova, **campos):
        return self.entrar(quem).post(reverse("intra:reembolso_admin_editar", args=[self.sol.pk]), {
            "versao": situacao.versao(self.sol.pk), "status_admin": situacao_nova, "centro_custo": "Area",
            "nome_gestor": self.dois.email, "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "Banco",
            "pix_cpf": "11144477735", "data_despesa_0": "2026-01-10", "tipo_despesa_0": "PASSAGENS",
            "cod_despesa_0": "1", "descricao_0": "recibo", "valor_0": "10,00", **campos,
        })

    def test_quem_deu_a_primeira_nao_da_a_segunda(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        self.assertNotIn(self.sol, decisoes.fila_do_financeiro(self.dois))
        self.assertIn(self.sol, decisoes.fila_do_financeiro(self.financeiro))
        self.assertEqual(decisoes.quantos_esperam(self.dois, True, True), 0)
        amanha = timezone.localdate() + timedelta(days=1)
        for decidir in (
            lambda: decisoes.aprovar_no_financeiro(self.sol.pk, self.dois),
            lambda: decisoes.pagar_ou_agendar(self.sol.pk, self.dois, None),
            lambda: decisoes.pagar_ou_agendar(self.sol.pk, self.dois, None, amanha),
            lambda: decisoes.rejeitar_no_financeiro(self.sol.pk, self.dois, "x"),
        ):
            with self.assertRaisesMessage(decisoes.NaoPermitido, "Você já deu a primeira aprovação"):
                decidir()
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor_admin, S.STATUS_PENDENTE)

    def test_outra_pessoa_da_a_segunda_e_quem_deu_a_primeira_pode_pagar(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        decisoes.aprovar_no_financeiro(self.sol.pk, self.financeiro)
        self.assertIn(self.sol, decisoes.fila_de_pagamento(self.dois))
        request = RequestFactory().get("/")
        request.user = self.dois
        decisoes.marcar_paga(self.sol.pk, self.dois, request)
        self.sol.refresh_from_db()
        self.assertTrue(self.sol.pago)

    def test_modificar_nao_serve_de_atalho(self):
        """Nem dando as duas de uma vez, nem uma depois da outra."""
        amanha = str(timezone.localdate() + timedelta(days=1))
        for nova in ("aguardando_pagamento", "pagamento_agendado", "pago_aguardando_assinaturas"):
            with self.subTest(nova):
                self.assertContains(self.modificar(self.financeiro, nova, data_pagamento=amanha), DUAS)
        self.assertEqual(self.modificar(self.financeiro, "aguardando_gestor_admin").status_code, 302)
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.aprovado_por_gestor, self.financeiro)
        for nova in ("aguardando_pagamento", "rejeitado_gestor_admin"):
            with self.subTest(nova):
                recusada = self.modificar(self.financeiro, nova, motivo_rejeicao="x")
                self.assertContains(recusada, DUAS)
                # A escolha recusada continua marcada, e não outra no lugar dela.
                self.assertContains(recusada, f'<option value="{nova}" selected>')
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor_admin, S.STATUS_PENDENTE)
        self.assertEqual(self.modificar(self.dois, "aguardando_pagamento").status_code, 302)
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.aprovado_por_gestor_admin, self.dois)

    def test_no_lugar_de_quem_saiu_tambem_sao_duas(self):
        """A primeira aprovação de uma conta excluída é refeita por quem modifica."""
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        User.objects.filter(pk=self.dois.pk).update(is_active=False, username=f"excluido-{self.dois.pk}")
        self.assertTrue(situacao.aprovador_saiu(S.objects.get(pk=self.sol.pk)))
        resposta = self.modificar(self.financeiro, "aguardando_pagamento", nome_gestor=self.chefe.email)
        self.assertContains(resposta, DUAS)

    def test_devolver_a_segunda_aprovacao_avisa_quem_pode_dar(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        decisoes.aprovar_no_financeiro(self.sol.pk, self.financeiro)
        mail.outbox = []
        self.assertEqual(self.modificar(self.financeiro, "aguardando_gestor_admin").status_code, 302)
        self.assertEqual([m.to for m in mail.outbox], [[self.financeiro.email]])
        mail.outbox = []
        self.modificar(self.financeiro, "aguardando_gestor_admin", descricao_0="só o texto")
        self.assertEqual(mail.outbox, [])

    def test_pago_antigo_sem_decisoes_pode_ser_concluido(self):
        S.objects.filter(pk=self.sol.pk).update(status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, pago=True, pago_em=timezone.now())
        self.assertEqual(self.modificar(self.financeiro, "concluido").status_code, 302)
        self.sol.refresh_from_db()
        self.assertTrue(self.sol.concluido)
        # Concluir pôs as duas no nome dela. Desfazer o pagamento não pode deixar que ela pague de novo sozinha.
        for quem in (self.financeiro, self.dois):
            for alvo in ("aguardando_pagamento", "pagamento_agendado"):
                self.modificar(quem, alvo, data_pagamento=str(timezone.localdate() + timedelta(days=1)))
                self.sol.refresh_from_db()
                self.assertTrue(self.sol.pago)
        S.objects.filter(pk=self.sol.pk).update(pago=False)  # registro antigo: concluído sem a marca de pago
        for campos in ({"concluido": False}, {"concluido": True, "status": S.STATUS_PENDENTE}):
            S.objects.filter(pk=self.sol.pk).update(**campos)
            self.assertContains(self.modificar(self.financeiro, "aguardando_pagamento"), DUAS)
        self.modificar(self.dois, "aguardando_gestor_admin")
        self.sol.refresh_from_db()
        self.assertEqual((self.sol.pago, self.sol.status_gestor_admin), (False, S.STATUS_PENDENTE))
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.aprovar_no_financeiro(self.sol.pk, self.financeiro)
        decisoes.aprovar_no_financeiro(self.sol.pk, self.dois)

    def test_conta_os_pedidos_que_ninguem_pode_decidir(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        do_dois = self.solicitacao(user=self.dois, status_gestor=S.STATUS_APROVADO, aprovado_por_gestor=self.chefe)
        self.assertEqual(decisoes.sem_quem_decida(), 0)
        User.objects.filter(pk=self.financeiro.pk).update(is_active=False)
        self.assertEqual(decisoes.sem_quem_decida(), 1)
        self.entrar(self.dois)
        for url, como in (("intra:aprovar_reembolsos", {"como": "financeiro"}), ("intra:configuracao", {})):
            self.assertContains(self.client.get(reverse(url), como), "1 pedido espera a segunda aprovação, e ninguém")
        self.entrar(self.chefe)  # só gestor: não é ele quem resolve
        resposta = self.client.get(reverse("intra:aprovar_reembolsos"))
        self.assertEqual(resposta.status_code, 200)
        self.assertNotContains(resposta, "ninguém do financeiro")
        self.entrar(self.dois)
        Configuracao.objects.update(financeiro_aprova_proprio=False)
        self.assertEqual(decisoes.sem_quem_decida(), 2)
        Configuracao.objects.update(pessoas_diferentes=False)
        self.assertEqual(decisoes.sem_quem_decida(), 1)
        Configuracao.objects.update(financeiro_aprova_proprio=True)
        self.assertEqual(decisoes.sem_quem_decida(), 0)
        self.assertNotContains(self.client.get(reverse("intra:aprovar_reembolsos")), "ninguém do financeiro")
        self.assertTrue(do_dois.pk)

    def test_conta_os_pedidos_que_ninguem_pode_pagar(self):
        Configuracao.objects.update(pessoas_diferentes=False, financeiro_aprova_proprio=False)
        sol = self.aprovada(user=self.financeiro)
        agendado = self.aprovada(user=self.financeiro, status=S.STATUS_PAGAMENTO_AGENDADO)  # o sistema paga sozinho
        self.assertEqual(decisoes.sem_quem_pague(), 0)  # a outra pessoa do financeiro paga
        User.objects.filter(pk=self.dois.pk).update(is_active=False)
        self.assertEqual((decisoes.sem_quem_pague(), decisoes.sem_quem_decida()), (1, 0))
        frase = "1 pedido espera o pagamento, e ninguém do financeiro pode pagar pelas regras da empresa."
        self.entrar(self.financeiro)
        for url, como in (("intra:aprovar_reembolsos", {"como": "financeiro"}), ("intra:configuracao", {})):
            resposta = self.client.get(reverse(url), como)
            self.assertContains(resposta, frase)
            self.assertNotContains(resposta, "a segunda aprovação, e ninguém")
        self.assertNotContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "ninguém do financeiro")
        S.objects.filter(pk=agendado.pk).update(status=S.STATUS_AGUARDANDO_PAGAMENTO)
        self.assertEqual(decisoes.sem_quem_pague(), 2)
        Configuracao.objects.update(financeiro_aprova_proprio=True)
        self.assertEqual(decisoes.sem_quem_pague(), 0)
        self.assertIn(sol, decisoes.fila_de_pagamento(self.financeiro))

    def test_pedido_que_ja_tinha_as_duas_da_mesma_pessoa_segue(self):
        """A regra foi ligada depois: não há aprovação nova, só o andamento."""
        S.objects.filter(pk=self.sol.pk).update(
            status=S.STATUS_AGUARDANDO_PAGAMENTO, status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_APROVADO,
            aprovado_por_gestor=self.dois, aprovado_por_gestor_admin=self.dois,
            aprovado_em_gestor=timezone.now(), aprovado_em_gestor_admin=timezone.now(),
        )
        self.assertEqual(self.modificar(self.dois, "pago_aguardando_assinaturas").status_code, 302)
        self.sol.refresh_from_db()
        self.assertTrue(self.sol.pago)

    def test_o_aviso_vai_so_a_quem_pode_decidir(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        self.assertEqual(mail.outbox[-1].to, [self.financeiro.email])

    def test_duas_contas_com_o_mesmo_email_recebem_um_aviso_so(self):
        copia = self.pessoa("copia", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        User.objects.filter(pk=copia.pk).update(email=self.financeiro.email.upper())
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        self.assertEqual([e.lower() for e in mail.outbox[-1].to], [self.financeiro.email])

    def test_sem_outra_pessoa_no_financeiro_o_aviso_vai_a_todos(self):
        self.financeiro.regras_usuario.all().delete()
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        self.assertEqual(mail.outbox[-1].to, [self.dois.email])
        self.assertIn("Dê acesso de financeiro a outra pessoa", mail.outbox[-1].body)
        self.assertNotIn("falta sua aprovação", mail.outbox[-1].body)

    def test_primeira_aprovacao_em_modificar_avisa_quem_da_a_segunda(self):
        self.modificar(self.financeiro, "aguardando_gestor_admin")
        self.assertIn([self.dois.email], [m.to for m in mail.outbox])
        with override_settings(PERSONALIZACAO_ATIVA=False):  # desligada, só quem pediu é avisado, como antes
            outro = self.solicitacao(nome_gestor=self.dois.email)
            outro.itens.update(tipo_despesa="PASSAGENS", data_despesa="2026-01-10")
            self.sol, mail.outbox = outro, []
            self.modificar(self.financeiro, "aguardando_gestor_admin")
            self.assertNotIn(self.dois.email, [para for m in mail.outbox for para in m.to])

    def test_modificar_so_oferece_o_que_a_pessoa_pode(self):
        def opcoes(quem):
            tela = self.entrar(quem).get(reverse("intra:reembolso_admin_editar", args=[self.sol.pk]))
            return {opcao[0] for opcao in tela.context["status_admin_choices"]}, tela.context["falta_outra_pessoa"]

        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        do_primeiro, faltam = opcoes(self.dois)
        self.assertEqual(do_primeiro, {"aguardando_gestor", "aguardando_gestor_admin", "rejeitado_gestor"})
        self.assertTrue(faltam)
        todas = {alvo for alvo, _ in situacao.STATUS_ADMIN_CHOICES}
        self.assertEqual(opcoes(self.financeiro), (todas, False))
        with override_settings(PERSONALIZACAO_ATIVA=False):
            self.assertEqual(opcoes(self.dois), (todas, False))

    def test_corrigir_o_motivo_nao_conta_como_nova_decisao(self):
        decisoes.decidir_como_gestor(self.sol.pk, self.dois, True, RequestFactory().get("/"))
        decisoes.rejeitar_no_financeiro(self.sol.pk, self.financeiro, "errado")
        User.objects.filter(pk=self.dois.pk).update(is_active=False, username=f"excluido-{self.dois.pk}")
        resposta = self.modificar(
            self.financeiro, "rejeitado_gestor_admin", motivo_rejeicao="certo", nome_gestor=self.chefe.email
        )
        self.assertEqual(resposta.status_code, 302)
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.motivo_rejeicao_gestor_admin, "certo")


@LIGADA
class TelaDeConfiguracoesTest(ComRegras):
    def salvar(self, quem=None, **campos):
        return self.entrar(quem or self.financeiro).post(reverse("intra:configuracao"), {
            "versao": empresa.versao(empresa.atual()), "nome": "Acme", "cor": "#2c3e50", "cidade": "Recife", "financeiro_aprova_proprio": "on",
            "pessoas_diferentes": "on", "limite_por_pedido": "", "valor_km": "1.35", **campos,
        })

    def test_troca_de_regra_fica_registrada(self):
        self.assertEqual(self.salvar().status_code, 302)
        self.assertFalse(MudancaRegra.objects.exists())
        self.salvar(valor_km="1.5", pessoas_diferentes="", limite_por_pedido="1500")
        self.assertEqual(set(MudancaRegra.objects.values_list("descricao", "quem")), {
            ("Valor do km: R$ 1,35 → R$ 1,50", self.financeiro.pk),
            ("Duas pessoas diferentes nas aprovações: sim → não", self.financeiro.pk),
            ("Limite por pedido: sem limite → R$ 1.500,00", self.financeiro.pk),
        })
        self.assertContains(self.client.get(reverse("intra:configuracao")), "R$ 1,35 → R$ 1,50")

    def test_tela_velha_nao_desfaz_a_troca_de_outra_pessoa(self):
        velha = self.entrar(self.financeiro).get(reverse("intra:configuracao")).context["versao"]
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.salvar(outra, valor_km="2.00")
        recusada = self.salvar(versao=velha, valor_km="", nome="Acme SA")  # o erro do formulário não renova a tela
        self.assertEqual(recusada.context["versao"], velha)
        for versao in (velha, ""):
            resposta = self.salvar(versao=versao, nome="Acme SA")
            self.assertIn("As configurações mudaram", self.avisos(self.client.get(resposta.url)))
        config = empresa.atual()
        self.assertEqual((config.nome, config.valor_km), ("Acme", Decimal("2.00")))
        self.assertEqual(MudancaRegra.objects.get().quem, outra)

    def test_o_nome_de_quem_trocou_fica_ate_o_prazo(self):
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.salvar(outra, valor_km="2.00")
        troca = MudancaRegra.objects.get()
        self.assertEqual(troca.quem_nome, outra.perfil_solicitante.nome_solicitante)
        privacidade.excluir(outra, self.financeiro)
        troca.refresh_from_db()
        self.assertEqual((troca.quem, troca.quem_nome), (None, outra.perfil_solicitante.nome_solicitante))
        self.assertContains(self.entrar(self.financeiro).get(reverse("intra:configuracao")), troca.quem_nome)
        self.assertEqual(privacidade.contar_vencidos()[3], 0)
        MudancaRegra.objects.update(criado_em=timezone.now() - timedelta(days=365 * 5 + 10))
        self.assertEqual(privacidade.contar_vencidos()[3], 1)
        self.assertEqual(privacidade.limpar_vencidos()[3], 1)
        self.assertFalse(MudancaRegra.objects.exists())

    def test_cidade_perde_o_invisivel_e_o_espaco_que_sobra(self):
        for texto in ("Recife \u200b", "\u200b Recife", "Re\u200bcife"):
            self.assertEqual(nome_visivel(texto), "Recife")
        self.assertEqual(nome_visivel("São \u200b Paulo"), "São Paulo")

    def test_primeira_gravacao_nao_apaga_a_de_quem_terminou_antes(self):
        Configuracao.objects.all().delete()
        form = ConfiguracaoForm({
            "nome": "Bia", "cor": "#2c3e50", "cidade": "Recife", "valor_km": "3.00", "limite_por_pedido": "",
        }, instance=empresa.atual())
        self.assertTrue(form.is_valid())

        def outra_grava(quem):
            Configuracao.objects.create(nome="Ana", valor_km="2.00")
            return True

        with patch.object(empresa, "segurar", outra_grava):
            self.assertEqual(empresa.salvar(form, self.financeiro, ""), empresa.TELA_VELHA)
        self.assertEqual(Configuracao.objects.get().nome, "Ana")
        self.assertFalse(MudancaRegra.objects.exists())

    def test_conta_encerrada_no_meio_nao_troca_regra(self):
        tela = {"versao": empresa.versao(empresa.atual())}
        form = ConfiguracaoForm({
            "nome": "Acme", "cor": "#2c3e50", "cidade": "Recife", "valor_km": "9.00", "limite_por_pedido": "",
        }, instance=empresa.atual())
        self.assertTrue(form.is_valid())
        User.objects.filter(pk=self.financeiro.pk).update(is_active=False)
        self.assertEqual(empresa.salvar(form, self.financeiro, tela["versao"]), CONTA_PARADA)
        self.assertEqual(empresa.atual().valor_km, Decimal("1.35"))

    def test_quem_trocou_sem_ter_nome_nao_deixa_o_email(self):
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        outra.perfil_solicitante.delete()
        MudancaRegra.objects.create(quem=outra, quem_nome=outra.email, descricao="x")
        privacidade.excluir(outra, self.financeiro)
        self.assertEqual(MudancaRegra.objects.get().quem_nome, "Pessoa excluída")

    def test_primeira_gravacao_compara_com_o_padrao(self):
        Configuracao.objects.all().delete()
        self.salvar()
        self.assertIn("Valor do km: R$ 1,10 → R$ 1,35", MudancaRegra.objects.values_list("descricao", flat=True))

    def test_recusa_valores_ruins(self):
        for campos in (
            {"valor_km": ""}, {"valor_km": "0"}, {"valor_km": "-1"}, {"valor_km": "100"}, {"valor_km": "1.234"},
            {"valor_km": "NaN"}, {"valor_km": "9" * 5000}, {"cidade": ""}, {"cidade": "   "}, {"cidade": "x" * 61}, {"cidade": "\u200b\u3164"},
        ):
            with self.subTest(str(campos)[:40]):
                self.assertEqual(self.salvar(**campos).status_code, 200)
        self.assertEqual(empresa.atual().valor_km, Decimal("1.35"))
        self.assertFalse(MudancaRegra.objects.exists())

    def test_so_o_financeiro_troca(self):
        for pessoa in (self.dono, self.chefe):
            self.assertEqual(self.salvar(pessoa, valor_km="9").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("intra:configuracao"), {"valor_km": "9"}).status_code, 302)
        self.assertEqual(Configuracao.objects.get().valor_km, Decimal("1.35"))


@LIGADA
@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(TransactionTestCase):
    """Duas pessoas gravam a primeira configuração juntas: uma vale, a outra é avisada."""

    pessoa = BaseReembolso.pessoa

    def test_primeira_gravacao(self):
        pessoas = [self.pessoa(nome, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO) for nome in ("ana", "bia")]
        clientes = [Client(), Client()]
        for cliente, pessoa in zip(clientes, pessoas):
            cliente.force_login(pessoa)
        barreira, codigos = threading.Barrier(2, timeout=20), []
        gravar = Configuracao.save

        def juntos(config, *args, **kwargs):
            barreira.wait()  # as duas já viram que não há configuração
            gravar(config, *args, **kwargs)

        def salvar(cliente, km):
            try:
                codigos.append(cliente.post(reverse("intra:configuracao"), {
                    "versao": "", "nome": "Acme", "cor": "#2c3e50", "cidade": "Recife", "limite_por_pedido": "",
                    "valor_km": km,
                }).status_code)
            finally:
                connection.close()

        with patch.object(Configuracao, "save", juntos):
            linhas = [threading.Thread(target=salvar, args=par) for par in zip(clientes, ("2.00", "3.00"))]
            for linha in linhas:
                linha.start()
            for linha in linhas:
                linha.join(30)
        self.assertEqual(codigos, [302, 302])
        troca = MudancaRegra.objects.get(descricao__startswith="Valor do km")
        self.assertIn(f"{Configuracao.objects.get().valor_km:.2f}".replace(".", ","), troca.descricao)
