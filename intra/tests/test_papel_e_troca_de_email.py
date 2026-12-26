"""O papel de gestor quando a pessoa troca de e-mail, entra pela primeira vez, completa o cadastro ou sai."""
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.core import mail
from django.core.files.base import ContentFile
from django.db import connections
from django.test import skipUnlessDBFeature
from django.urls import reverse

from intra import cadastro, decisoes, gestores, privacidade
from intra.admin import UserAdminComRegras
from intra.models import GestorAutorizado, RegraUsuario

from .base import SENHA, BaseReembolso, S, User
from .test_edicao_do_financeiro import ComFinanceiro
from .test_entrada_e_cadastro import COMPLETAR
from .test_filas_e_travas import AUTORIZADO, FINANCEIRO, GESTOR, NOVO, PENDENTE, RECUSADO, lista
from .test_filas_e_travas import AoMesmoTempoTest as DuasConexoes

DADOS = {**COMPLETAR, "nome_solicitante": "Pessoa Nova"}


def papeis(user):
    return set(user.regras_usuario.values_list("role", flat=True))


class Painel:
    def painel(self):
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(self.raiz)

    def salvar_conta(self, pessoa, email, cliente=None):
        return (cliente or self.client).post(reverse("admin:auth_user_change", args=[pessoa.pk]), {
            "username": pessoa.username, "email": email, "is_active": "on", "date_joined_0": "2026-01-01",
            "date_joined_1": "10:00:00", "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
            **({"is_superuser": "on", "is_staff": "on"} if pessoa.is_superuser else {}),
        }, follow=True)

    def apagar_conta(self, *pessoas, lote=False, cliente=None):
        cliente = cliente or self.client
        if lote:
            return cliente.post(reverse("admin:auth_user_changelist"), {
                "action": "delete_selected", "_selected_action": [p.pk for p in pessoas], "post": "yes",
            }, follow=True)
        return cliente.post(reverse("admin:auth_user_delete", args=[pessoas[0].pk]), {"post": "yes"}, follow=True)


class SoDoFinanceiroTest(Painel, ComFinanceiro):
    """Quem é só do financeiro já faz a segunda aprovação: não ganha a primeira pelo e-mail."""

    def test_troca_para_email_autorizado_e_recusada_na_tela_e_no_painel(self):
        gestores.autorizar(NOVO, self.financeiro)
        antes = self.financeiro.email
        r = self.client.post(reverse("intra:gestao_cadastro_editar", args=[self.financeiro.pk]), {
            "editar_acesso": "1", "email": NOVO, "tipo_pessoa": "PF", "nome_solicitante": "F", "senha_atual": SENHA,
        }, follow=True)
        self.assertContains(r, "quem é do financeiro já faz a segunda aprovação")
        self.painel()
        self.assertContains(self.salvar_conta(self.financeiro, NOVO), "quem é do financeiro já faz a segunda aprovação")
        self.financeiro.refresh_from_db()
        self.assertEqual((self.financeiro.email, papeis(self.financeiro)), (antes, {FINANCEIRO}))

    def test_troca_para_outro_email_continua_podendo(self):
        self.painel()
        self.salvar_conta(self.financeiro, NOVO)
        self.financeiro.refresh_from_db()
        self.assertEqual(self.financeiro.email, NOVO)

    def test_autorizado_na_lista_nao_basta(self):
        GestorAutorizado.objects.create(email=self.financeiro.email, situacao=AUTORIZADO)
        self.assertFalse(gestores.pode_aprovar(self.financeiro.email))
        self.assertIn("já faz a segunda aprovação", gestores.motivo_para_nao_indicar(self.financeiro.email))
        self.assertContains(self.client.get(reverse("intra:gestores")), "é do financeiro: não aprova como gestor", 1)

    def test_completar_cadastro_nao_da_o_papel(self):
        GestorAutorizado.objects.create(email=self.financeiro.email, situacao=AUTORIZADO)
        self.client.post(reverse("intra:completar_cadastro"), DADOS)
        self.financeiro.perfil_solicitante.refresh_from_db()
        self.assertEqual(self.financeiro.perfil_solicitante.nome_solicitante, "Pessoa Nova")
        self.assertEqual(papeis(self.financeiro), {FINANCEIRO})

    def test_conta_parada_do_financeiro_tambem_nao_e_autorizada(self):
        parada = self.pessoa("parada", FINANCEIRO)
        User.objects.filter(pk=parada.pk).update(is_active=False)
        r = self.client.post(reverse("intra:gestores_adicionar"), {"emails": parada.email}, follow=True)
        self.assertContains(r, "já faz a segunda aprovação")
        self.assertRaises(gestores.NaoPodeAutorizar, gestores.autorizar, parada.email, self.financeiro)
        self.assertEqual(papeis(parada), {FINANCEIRO})

    def test_primeiro_acesso_de_conta_que_ja_existe_nao_da_o_papel(self):
        GestorAutorizado.objects.create(email=self.financeiro.email, situacao=AUTORIZADO)
        self.client.logout()
        self.client.post("/esqueceu-acesso/", {"email": self.financeiro.email})
        self.assertEqual(papeis(self.financeiro), {FINANCEIRO})

    def test_quem_tem_os_dois_papeis_leva_a_autorizacao(self):
        RegraUsuario.objects.create(user=self.chefe, role=FINANCEIRO)
        gestores.autorizar(self.chefe.email, self.financeiro)
        self.painel()
        self.salvar_conta(self.chefe, NOVO)
        self.assertEqual((lista(), papeis(self.chefe)), ({NOVO: AUTORIZADO}, {GESTOR, FINANCEIRO}))


class ContaApagadaNoPainelTest(Painel, BaseReembolso):
    def setUp(self):
        super().setUp()
        self.painel()

    def test_autorizacao_sai_junto(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                pessoa = self.pessoa(f"gestora{int(lote)}", GESTOR)
                GestorAutorizado.objects.create(email=pessoa.email, situacao=AUTORIZADO)
                self.apagar_conta(pessoa, lote=lote)
                self.assertFalse(User.objects.filter(pk=pessoa.pk).exists())
                self.assertEqual(lista(), {})
                self.client.logout()
                self.client.post("/esqueceu-acesso/", {"email": pessoa.email})
                self.assertEqual(papeis(User.objects.get(email=pessoa.email)), set())
                self.entrar(self.raiz)

    def test_arquivos_dos_pedidos_saem_com_a_conta(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                pessoa = self.pessoa(f"anexou{int(lote)}")
                item = self.solicitacao(user=pessoa).itens.get()
                item.anexo.save("recibo.pdf", ContentFile(b"%PDF-recibo"))
                guardado = item.anexo
                with self.captureOnCommitCallbacks(execute=True):
                    self.apagar_conta(pessoa, lote=lote)
                self.assertFalse(User.objects.filter(pk=pessoa.pk).exists())
                self.assertFalse(guardado.storage.exists(guardado.name))

    def test_lote_com_a_propria_conta(self):
        outras = [self.pessoa("z1"), self.pessoa("z2")]
        self.apagar_conta(self.raiz, *outras, lote=True)
        self.assertFalse(User.objects.filter(pk__in=[p.pk for p in (self.raiz, *outras)]).exists())

    def test_pedidos_que_esperavam_a_pessoa_continuam_em_gestores(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                pessoa = self.pessoa(f"espera{int(lote)}", GESTOR)
                sol = self.solicitacao(gestor=pessoa, nome_gestor=pessoa.email)
                r = self.apagar_conta(pessoa, lote=lote)
                self.assertContains(r, f"1 pedido(s) esperam a aprovação de {pessoa.email}. Resolva em Gestores.")
                self.assertEqual(lista()[pessoa.email], PENDENTE)
                self.assertEqual({g.email: g.aguardando for g in gestores.listar()}[pessoa.email], 1)
                self.assertEqual([p.pk for p in gestores.recusar(pessoa.email, self.financeiro)], [sol.pk])

    def test_apagar_a_conta_repetida_nao_mexe_na_da_gestora(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                gestora, repetida = self.pessoa(f"fica{int(lote)}", GESTOR), self.pessoa(f"sai{int(lote)}")
                User.objects.filter(pk=repetida.pk).update(email=gestora.email)
                GestorAutorizado.objects.create(email=gestora.email, situacao=AUTORIZADO)
                sol, na_repetida = (self.solicitacao(nome_gestor=gestora.email) for _ in range(2))
                S.objects.filter(pk=sol.pk).update(gestor=gestora)
                S.objects.filter(pk=na_repetida.pk).update(gestor=repetida)
                self.assertNotContains(self.apagar_conta(repetida, lote=lote), "Resolva em Gestores")
                self.assertFalse(User.objects.filter(pk=repetida.pk).exists())
                self.assertEqual((lista()[gestora.email], papeis(gestora)), (AUTORIZADO, {GESTOR}))
                self.assertEqual({*S.objects.filter(nome_gestor=gestora.email).values_list("gestor", flat=True)}, {gestora.pk})

    def test_apagar_uma_gestora_avisa_o_que_ficou_sem_ninguem(self):
        """A outra conta com o e-mail está desativada, ou é de quem fez o pedido."""
        for motivo in ("desativada", "autora", "terceira"):
            with self.subTest(motivo):
                sai, fica = self.pessoa(f"sai-{motivo}", GESTOR), self.pessoa(f"fica-{motivo}", GESTOR)
                contas, terceira = [fica.pk], None
                if motivo == "terceira":
                    terceira = self.pessoa("terceira", GESTOR)
                    contas.append(terceira.pk)
                User.objects.filter(pk__in=contas).update(email=sai.email, is_active=motivo != "desativada")
                GestorAutorizado.objects.create(email=sai.email, situacao=AUTORIZADO)
                sol = self.solicitacao(user=self.dono if motivo == "desativada" else fica, nome_gestor=sai.email)
                S.objects.filter(pk=sol.pk).update(gestor=sai)
                aviso = f"1 pedido(s) esperam a aprovação de {sai.email}. Resolva em Gestores."
                (self.assertNotContains if terceira else self.assertContains)(self.apagar_conta(sai), aviso)
                sol.refresh_from_db()
                self.assertEqual(sol.gestor, terceira)

    def test_excluir_a_pessoa_do_email_repetido_mantem_a_autorizacao(self):
        User.objects.filter(pk=self.colega.pk).update(email=self.chefe.email)
        GestorAutorizado.objects.create(email=self.chefe.email, situacao=AUTORIZADO)
        self.colega.refresh_from_db()
        privacidade.excluir(self.colega, self.financeiro)
        self.assertEqual((lista(), papeis(self.chefe)), ({self.chefe.email: AUTORIZADO}, {GESTOR}))

    def test_lote_conta_e_registra_so_o_que_saiu(self):
        # O pedido foi pago depois de a tela conferir e antes de travar.
        with patch("intra.admin.SolicitacaoReembolsoAdmin.has_delete_permission", return_value=True):
            pago, sai = self.aprovada(pago=True), self.solicitacao(user=self.colega)
            r = self.client.post(reverse("admin:intra_solicitacaoreembolso_changelist"), {
                "action": "delete_selected", "_selected_action": [pago.pk, sai.pk], "post": "yes",
            }, follow=True)
            avisos = [str(m) for m in r.context["messages"]]
            self.assertEqual(avisos, ["1 excluído(s).", f"Pagos agora há pouco, continuam guardados: #{pago.pk}."])
            self.assertEqual(list(LogEntry.objects.values_list("object_id", flat=True)), [str(sai.pk)])
            r = self.apagar_conta(self.dono, self.colega, lote=True)
        self.assertEqual(
            [str(m) for m in r.context["messages"]],
            ["1 excluído(s).", "Têm pedido pago agora há pouco e continuam: dono."],
        )
        self.assertEqual(LogEntry.objects.filter(object_id=str(self.dono.pk)).count(), 0)
        self.assertEqual(LogEntry.objects.filter(object_id=str(self.colega.pk)).count(), 1)


class SemEmailTest(Painel, BaseReembolso):
    def test_vazio_nao_entra_na_lista_nem_da_papel(self):
        self.painel()
        RegraUsuario.objects.create(user=self.raiz, role=GESTOR)
        GestorAutorizado.objects.create(email=self.raiz.email, situacao=AUTORIZADO)
        sem_gestor, dela = self.solicitacao(nome_gestor=""), self.solicitacao(nome_gestor=self.raiz.email)
        S.objects.filter(pk=dela.pk).update(gestor=self.raiz)
        self.salvar_conta(self.raiz, "")
        self.raiz.refresh_from_db()
        dela.refresh_from_db()
        self.assertEqual((self.raiz.email, lista()), ("", {}))
        self.assertEqual((dela.gestor, dela.nome_gestor), (self.raiz, "raiz@example.test"))
        GestorAutorizado.objects.create(email="", situacao=AUTORIZADO)
        outra = User.objects.create_superuser("raiz2", "", SENHA)
        gestores.conceder_se_autorizado(outra)
        self.assertEqual(papeis(outra), set())
        self.salvar_conta(self.raiz, NOVO)
        sem_gestor.refresh_from_db()
        self.assertEqual((sem_gestor.nome_gestor, sem_gestor.gestor), ("", None))

    def test_quem_estava_sem_email_assume_o_que_o_esperava(self):
        self.painel()
        User.objects.filter(pk=self.raiz.pk).update(email="")
        gestores.autorizar(NOVO, self.financeiro)
        sol = self.solicitacao(nome_gestor=NOVO)
        self.salvar_conta(self.raiz, NOVO)
        sol.refresh_from_db()
        self.assertEqual((sol.gestor, papeis(self.raiz)), (self.raiz, {GESTOR}))


class TrocaTest(Painel, ComFinanceiro):
    def trocar(self, pessoa, email):
        mail.outbox.clear()
        r = self.client.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), {
            "editar_acesso": "1", "email": email, "tipo_pessoa": "PF", "nome_solicitante": "Pessoa",
        }, follow=True)
        pessoa.refresh_from_db()
        return " ".join(str(m) for m in r.context["messages"])

    def pediram_aprovacao(self):
        return [m.to for m in mail.outbox if "Aguardando sua Aprovação" in m.subject]

    def test_pendente_que_encontra_pendente_continua_pendente(self):
        for email in (self.colega.email, NOVO):
            GestorAutorizado.objects.create(email=email, situacao=PENDENTE)
        self.trocar(self.colega, NOVO)
        self.assertEqual((lista(), papeis(self.colega)), ({NOVO: PENDENTE}, set()))

    def test_pendente_tambem_nao_troca_para_recusado(self):
        GestorAutorizado.objects.create(email=self.colega.email, situacao=PENDENTE)
        GestorAutorizado.objects.create(email=NOVO, situacao=RECUSADO)
        self.assertIn("Autorize em Gestores", self.trocar(self.colega, NOVO))
        self.assertNotEqual(self.colega.email, NOVO)

    def test_pedido_ligado_a_outra_conta_fica_como_esta(self):
        antes = self.chefe.email
        do_outro = self.solicitacao(nome_gestor=antes)
        S.objects.filter(pk=do_outro.pk).update(gestor=self.outro_gestor)
        solto = self.solicitacao(nome_gestor=antes)
        S.objects.filter(pk=solto.pk).update(gestor=None)
        self.trocar(self.chefe, NOVO)
        do_outro.refresh_from_db()
        solto.refresh_from_db()
        self.assertEqual((do_outro.gestor, do_outro.nome_gestor), (self.outro_gestor, antes))
        self.assertEqual((solto.gestor, solto.nome_gestor), (self.chefe, NOVO))

    def test_quem_nao_e_gestor_nao_e_chamado_a_aprovar(self):
        GestorAutorizado.objects.create(email=NOVO, situacao=PENDENTE)
        self.solicitacao(nome_gestor=NOVO, user=self.dono)
        self.trocar(self.colega, NOVO)
        self.assertEqual(self.pediram_aprovacao(), [])

    def test_troca_no_painel_avisa_o_gestor(self):
        self.solicitacao(nome_gestor=NOVO)
        self.painel()
        with self.captureOnCommitCallbacks(execute=True):
            self.salvar_conta(self.chefe, NOVO)
        self.assertEqual(self.pediram_aprovacao(), [[NOVO]])

    def test_ninguem_vira_gestor_do_proprio_pedido(self):
        for no_painel in (False, True):
            with self.subTest(no_painel=no_painel):
                novo = f"novo{int(no_painel)}@example.test"
                gestores.autorizar(novo, self.financeiro)
                pessoa = self.pessoa(f"p{no_painel}")
                proprio, alheio = self.solicitacao(user=pessoa, nome_gestor=novo), self.solicitacao(nome_gestor=novo)
                mail.outbox.clear()
                if no_painel:
                    self.painel()
                    with self.captureOnCommitCallbacks(execute=True):
                        texto = self.salvar_conta(pessoa, novo).content.decode()
                else:
                    texto = self.trocar(pessoa, novo)
                proprio.refresh_from_db()
                alheio.refresh_from_db()
                self.assertEqual((proprio.gestor, alheio.gestor), (None, pessoa))
                self.assertIn(f"Falta outro gestor em #{proprio.pk}:", texto)
                self.assertEqual(self.pediram_aprovacao(), [[novo]])

    def test_autorizado_sem_papel_ainda_leva_a_autorizacao(self):
        gestores.autorizar("errado@example.test", self.financeiro)
        self.painel()
        nova = User.objects.create_user("nova", "errado@example.test", SENHA)
        self.salvar_conta(nova, NOVO)
        self.assertEqual((lista(), papeis(nova)), ({NOVO: AUTORIZADO}, {GESTOR}))

    def test_email_repetido_a_autorizacao_fica_com_quem_e_gestor(self):
        """Contas antigas podem ter o mesmo e-mail."""
        self.painel()
        for no_painel in (False, True):
            for registro in (False, True):
                with self.subTest(no_painel=no_painel, registro=registro):
                    nome = f"dupla{int(no_painel)}{int(registro)}"
                    gestora, colega = self.pessoa(nome, GESTOR), self.pessoa(f"{nome}b")
                    User.objects.filter(pk=colega.pk).update(email=gestora.email)
                    novo = f"novo-{nome}@example.test"
                    if registro:
                        GestorAutorizado.objects.create(email=gestora.email, situacao=AUTORIZADO)
                    ligado, solto, na_colega = (self.solicitacao(nome_gestor=gestora.email) for _ in range(3))
                    S.objects.filter(pk=solto.pk).update(gestor=None)
                    S.objects.filter(pk=ligado.pk).update(gestor=gestora)
                    S.objects.filter(pk=na_colega.pk).update(gestor=colega)
                    self.entrar(self.raiz if no_painel else self.financeiro)
                    (self.salvar_conta if no_painel else self.trocar)(colega, novo)
                    colega.refresh_from_db()
                    self.assertEqual((colega.email, papeis(colega), papeis(gestora)), (novo, set(), {GESTOR}))
                    self.assertEqual((lista().get(gestora.email), novo in lista()), (AUTORIZADO, False))
                    for sol in (ligado, solto, na_colega):
                        sol.refresh_from_db()
                        self.assertEqual(sol.nome_gestor, gestora.email)
                    self.assertEqual((ligado.gestor, na_colega.gestor), (gestora, gestora))

    def test_email_repetido_a_gestora_leva_a_autorizacao(self):
        antes = self.chefe.email
        User.objects.filter(pk=self.colega.pk).update(email=antes)
        sol = self.solicitacao()
        self.trocar(self.chefe, NOVO)
        sol.refresh_from_db()
        self.assertEqual((lista(), papeis(self.chefe), papeis(self.colega)), ({NOVO: AUTORIZADO}, {GESTOR}, set()))
        self.assertEqual((sol.gestor, sol.nome_gestor), (self.chefe, NOVO))

    def test_email_repetido_o_pedido_vai_para_quem_e_gestor(self):
        """A conta repetida é a mais antiga."""
        gestora = self.pessoa("nova-gestora", GESTOR)
        User.objects.filter(pk=gestora.pk).update(email=self.colega.email)
        novo, preso = self.solicitacao(nome_gestor=self.colega.email), self.solicitacao(nome_gestor=self.colega.email)
        self.assertEqual(novo.gestor, gestora)
        S.objects.filter(pk=preso.pk).update(gestor=self.colega)
        gestora.refresh_from_db()
        self.trocar(gestora, NOVO)
        for sol in (novo, preso):
            sol.refresh_from_db()
            self.assertEqual((sol.gestor, sol.nome_gestor), (gestora, NOVO))

    def test_email_repetido_de_duas_gestoras_vale_para_as_duas(self):
        antes = self.chefe.email
        User.objects.filter(pk=self.outro_gestor.pk).update(email=antes)
        dela, da_outra = self.solicitacao(), self.solicitacao()
        S.objects.filter(pk=dela.pk).update(gestor=self.chefe)
        S.objects.filter(pk=da_outra.pk).update(gestor=self.outro_gestor)
        self.trocar(self.chefe, NOVO)
        self.assertEqual(lista(), {antes: AUTORIZADO, NOVO: AUTORIZADO})
        self.assertEqual(
            list(S.objects.order_by("pk").values_list("gestor", "nome_gestor")),
            [(self.chefe.pk, NOVO), (self.outro_gestor.pk, antes)],
        )

    def test_duas_gestoras_o_pedido_sem_conta_ligada_fica_com_a_que_nao_trocou(self):
        antes = self.chefe.email
        User.objects.filter(pk=self.outro_gestor.pk).update(email=antes)
        solto, da_outra = self.solicitacao(), self.solicitacao(user=self.outro_gestor)
        S.objects.update(gestor=None)
        self.trocar(self.chefe, NOVO)
        solto.refresh_from_db()
        da_outra.refresh_from_db()
        self.assertEqual((solto.gestor, solto.nome_gestor), (self.outro_gestor, antes))
        self.assertEqual((da_outra.gestor, da_outra.nome_gestor), (self.chefe, NOVO))  # ninguém aprova o próprio

    def test_duas_gestoras_com_a_outra_parada_o_pedido_vai_com_quem_trocou(self):
        User.objects.filter(pk=self.outro_gestor.pk).update(email=self.chefe.email, is_active=False)
        solto = self.solicitacao()
        S.objects.update(gestor=None)
        self.trocar(self.chefe, NOVO)
        solto.refresh_from_db()
        self.assertEqual((solto.gestor, solto.nome_gestor), (self.chefe, NOVO))

    def test_pagamento_desfeito_de_quem_trocou_de_email_e_deixou_de_ser_gestor(self):
        antes = self.chefe.email
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        self.pagar(sol)
        self.trocar(self.chefe, NOVO)
        gestores.recusar(NOVO, self.financeiro)
        self.salvar(sol, status_admin="aguardando_gestor_admin", nome_gestor=antes)
        sol.refresh_from_db()
        self.assertEqual((sol.pago, sol.nome_gestor), (False, NOVO))

    def test_pagamento_desfeito_depois_da_troca_usa_o_email_de_agora(self):
        antes = self.chefe.email
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        self.pagar(sol)
        self.trocar(self.chefe, NOVO)
        aviso = self.salvar(sol, status_admin="pago_aguardando_assinaturas", nome_gestor=antes)
        sol.refresh_from_db()
        self.assertEqual(sol.nome_gestor, antes)
        aviso = self.salvar(sol, status_admin="aguardando_gestor", nome_gestor=antes)
        self.assertNotIn("Falta confirmar", aviso)
        sol.refresh_from_db()
        self.assertEqual((sol.gestor, sol.nome_gestor, lista()), (self.chefe, NOVO, {NOVO: AUTORIZADO}))

    def test_email_mudado_por_outra_pessoa_nao_e_sobrescrito(self):
        original = cadastro.travar

        def no_meio(pk, quem=None):
            User.objects.filter(pk=pk).update(email="mudou@example.test")
            return original(pk, quem)

        with patch.object(cadastro, "travar", no_meio):
            self.assertIn("mudou agora, e nada foi salvo", self.trocar(self.colega, NOVO))
        self.assertEqual(self.colega.email, "mudou@example.test")

    def test_recusar_com_a_propria_conta_parada_avisa(self):
        with patch.object(gestores, "segurar", return_value=False):
            r = self.client.post(
                reverse("intra:gestores_decidir"), {"email": self.chefe.email, "acao": "recusar"}, follow=True
            )
        self.assertContains(r, "não está mais ativa")
        self.assertEqual(papeis(self.chefe), {GESTOR})


class CompletarCadastroTest(BaseReembolso):
    def test_liga_os_pedidos_e_tira_papel_antigo(self):
        RegraUsuario.objects.create(user=self.colega, role="papel_antigo")
        GestorAutorizado.objects.create(email=self.colega.email, situacao=AUTORIZADO)
        sol = self.solicitacao(nome_gestor=self.colega.email)
        S.objects.filter(pk=sol.pk).update(gestor=None)
        self.entrar(self.colega)
        self.client.post(reverse("intra:completar_cadastro"), DADOS)
        sol.refresh_from_db()
        self.assertEqual((sol.gestor, papeis(self.colega)), (self.colega, {GESTOR}))

    def test_gestora_tem_o_caminho_para_aprovar(self):
        for pessoa, vezes in ((self.chefe, 1), (self.colega, 0)):
            with self.subTest(pessoa.username):
                self.entrar(pessoa)
                r = self.client.get(reverse("intra:completar_cadastro"))
                self.assertEqual(r.content.decode().count('href="/aprovar-reembolsos/"'), vezes)


@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(Painel, DuasConexoes):
    """Duas conexões: uma espera a outra, sem impasse e sem erro do sistema."""

    def setUp(self):
        super().setUp()
        self.raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)

    def test_apagar_conta_espera_as_telas_que_envolvem_a_pessoa(self):
        """Com os pedidos já seguros por uma tela, a exclusão espera por eles antes de segurar a conta."""
        def aprovar(sol, _):
            decisoes.decidir_como_gestor(sol.pk, sol.gestor, True, None)

        def modificar(sol, _):
            self.cliente(self.financeiro).post(self.url(sol), self.tela(sol, status_admin="aguardando_gestor"))

        import intra.views.reembolso as tela

        for lote in (False, True):
            for nome, agir, onde in (
                ("aprovar", aprovar, (decisoes, "segurar")),
                ("modificar", modificar, (tela, "segurar")),
                ("recusar", lambda sol, email: gestores.recusar(email, self.financeiro), (gestores, "_segurar_contas")),
                ("autorizar", lambda sol, email: gestores.autorizar(email, self.financeiro), (gestores, "_segurar_contas")),
                ("sem pedido", lambda sol, email: gestores.autorizar(email, self.financeiro), (gestores, "_segurar_contas")),
            ):
                with self.subTest(nome, lote=lote):
                    gestora = self.pessoa(f"g{nome[:3]}{int(lote)}", GESTOR)
                    GestorAutorizado.objects.create(email=gestora.email, situacao=AUTORIZADO, decidido_por=gestora)
                    sol = nome != "sem pedido" and self.solicitacao(gestor=gestora, nome_gestor=gestora.email)
                    status = []
                    with patch("intra.decisoes._enviar_email_nova_solicitacao_gestor_admin"):
                        erros = self.durante(
                            lambda: agir(sol, gestora.email),  # noqa: B023
                            lambda: status.append(
                                self.apagar_conta(gestora, lote=lote, cliente=self.cliente(self.raiz)).status_code  # noqa: B023
                            ),
                            onde, antes=True,
                        )
                    self.assertEqual((erros, status), ([], [200]))
                    self.assertFalse(User.objects.filter(pk=gestora.pk).exists())

    def test_tela_espera_a_conta_que_esta_sendo_apagada(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                gestora = self.pessoa(f"g{lote}", GESTOR)
                sol = self.solicitacao(gestor=gestora, nome_gestor=gestora.email)
                erros = self.durante(
                    lambda: self.apagar_conta(gestora, lote=lote, cliente=self.cliente(self.raiz)),  # noqa: B023
                    lambda: decisoes.decidir_como_gestor(sol.pk, gestora, True, None),  # noqa: B023
                    (UserAdminComRegras, "delete_model"), antes=True,
                )
                self.assertEqual(erros, ["A sua conta não está mais ativa."])
                self.assertFalse(User.objects.filter(pk=gestora.pk).exists())

    def test_apagar_a_pessoa_durante_o_pagamento_do_pedido_dela(self):
        for lote in (False, True):
            with self.subTest(lote=lote):
                dono, status = self.pessoa(f"dono{int(lote)}"), []
                sol = self.aprovada(user=dono)
                with patch.object(decisoes, "_pedir_assinaturas"):
                    erros = self.durante(
                        lambda: decisoes.marcar_paga(sol.pk, self.financeiro, None),  # noqa: B023
                        lambda: status.append(self.apagar_conta(dono, lote=lote, cliente=self.cliente(self.raiz)).status_code),  # noqa: B023
                        (decisoes, "_marcar_paga"),
                        antes=True,
                    )
                self.assertEqual(erros, [])
                self.assertIn(status, ([200], [403]))
                sol.refresh_from_db()
                self.assertEqual((sol.pago, sol.user), (True, dono))

    def test_apagar_quem_esta_pagando_o_pedido_que_aprovou(self):
        for lote in (False, True):
            for papel in ("aprovado_por_gestor_admin", "aprovado_por"):
                with self.subTest(lote=lote, papel=papel):
                    quem, status = self.pessoa(f"{papel[-5:]}{int(lote)}", FINANCEIRO), []
                    sol = self.aprovada()
                    S.objects.filter(pk=sol.pk).update(**{papel: quem})
                    with patch.object(decisoes, "_pedir_assinaturas"):
                        erros = self.durante(
                            lambda: decisoes.marcar_paga(sol.pk, quem, None),  # noqa: B023
                            lambda: status.append(self.apagar_conta(quem, lote=lote, cliente=self.cliente(self.raiz)).status_code),  # noqa: B023
                            (decisoes, "segurar"), antes=True,
                        )
                    self.assertEqual((erros, status), ([], [200]))

    def test_apagar_conta_segura_a_lista_na_ordem_das_telas(self):
        """No banco, ana@ pode vir antes de ana1@. Todas as telas seguram na mesma ordem, a de `travar`."""
        for nome in ("ana1", "ana"):
            GestorAutorizado.objects.create(
                email=f"{nome}@example.test", situacao=AUTORIZADO, decidido_por=self.financeiro
            )
        ana, chamadas, original = self.pessoa("ana"), [], gestores.travar

        def anotar(*emails, **kwargs):
            chamadas.append(set(emails))
            return original(*emails, **kwargs)

        with patch.object(gestores, "travar", anotar):
            self.apagar_conta(self.financeiro, cliente=self.cliente(self.raiz))
        self.assertIn({self.financeiro.email, "ana1@example.test", ana.email}, chamadas)

        erros = self.durante(
            lambda: self.salvar_conta(ana, "ana1@example.test", self.cliente(self.raiz)),
            lambda: self.apagar_conta(ana, cliente=self.cliente(self.raiz)),
            (gestores, "trocar_email"), antes=True,
        )
        self.assertEqual(erros, [])

    def test_gestor_antigo_apagado_enquanto_alguem_o_indica(self):
        """Quem indica espera a exclusão, e o e-mail não volta à lista como autorizado."""
        for lote in (False, True):
            with self.subTest(lote=lote):
                antigo, sol = self.pessoa(f"antigo{int(lote)}", GESTOR), self.solicitacao()
                erros = self.durante(
                    lambda: self.apagar_conta(antigo, lote=lote, cliente=self.cliente(self.raiz)),  # noqa: B023
                    lambda: self.cliente(self.financeiro).post(self.url(sol), self.tela(sol, nome_gestor=antigo.email)),  # noqa: B023
                    (UserAdminComRegras, "delete_model"),
                )
                self.assertEqual(erros, [])
                self.assertNotEqual(lista().get(antigo.email), AUTORIZADO)

    def test_troca_de_email_e_recusa_esperam_a_aprovacao(self):
        """A lista e os pedidos são seguros antes: a decisão não acontece no meio da recusa."""
        for agir in (
            lambda: gestores.recusar(self.chefe.email, self.financeiro),
            lambda: self.salvar_conta(self.chefe, "depois@example.test", self.cliente(self.raiz)),
        ):
            sol = self.solicitacao(gestor=self.chefe, nome_gestor=self.chefe.email)
            RegraUsuario.objects.get_or_create(user=self.chefe, role=GESTOR)
            travar, ja = gestores.travar, []

            def depois_de_travar(*args, **kwargs):
                resultado = travar(*args, **kwargs)
                if not ja:  # noqa: B023
                    ja.append(1)  # noqa: B023
                    with connections["default"].cursor() as cursor:
                        cursor.execute("SELECT mode FROM pg_locks WHERE relation = 'intra_solicitacaoreembolso'::regclass "
                                       "AND pid = pg_backend_pid() AND mode = 'RowShareLock'")
                        self.assertTrue(cursor.fetchone(), "Os pedidos não foram seguros.")
                return resultado

            with patch.object(gestores, "travar", depois_de_travar):
                agir()
            self.assertTrue(ja)
            sol.delete()

    def test_primeiro_acesso_espera_a_autorizacao(self):
        cliente = self.client
        for ja_na_lista in (False, True):
            with self.subTest(ja_na_lista=ja_na_lista):
                email = f"novo{int(ja_na_lista)}@example.test"
                if ja_na_lista:
                    GestorAutorizado.objects.create(email=email, situacao=PENDENTE)
                erros = self.durante(
                    lambda: gestores.autorizar(email, self.financeiro),  # noqa: B023
                    lambda: cliente.post("/esqueceu-acesso/", {"email": email}),  # noqa: B023
                    (gestores, "_segurar_contas"),
                )
                self.assertEqual(erros, [])
                self.assertEqual(papeis(User.objects.get(email=email)), {GESTOR})

    def test_primeiro_acesso_nao_cria_outra_conta_com_o_email_trocado_agora(self):
        cliente = self.client
        erros = self.durante(
            lambda: self.salvar_conta(self.chefe, NOVO, self.cliente(self.raiz)),
            lambda: cliente.post("/esqueceu-acesso/", {"email": NOVO}),
            (gestores, "trocar_email"),
        )
        self.assertEqual((erros, User.objects.filter(email=NOVO).count()), ([], 1))

    def test_autorizar_o_email_que_esta_sendo_assumido(self):
        gestores.autorizar(self.chefe.email, self.financeiro)
        erros = self.durante(
            lambda: self.salvar_conta(self.chefe, NOVO, self.cliente(self.raiz)),
            lambda: gestores.autorizar(NOVO, self.financeiro),
            (gestores, "trocar_email"),
        )
        self.assertEqual((erros, lista()), ([], {NOVO: AUTORIZADO}))


# Só as daqui: as da classe de apoio já rodam no arquivo dela.
for _nome in [n for n in dir(DuasConexoes) if n.startswith("test_")]:
    setattr(AoMesmoTempoTest, _nome, None)
del DuasConexoes
