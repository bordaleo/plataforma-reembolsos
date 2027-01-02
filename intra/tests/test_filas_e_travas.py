"""Quem pode ser gestor, a fila de cada papel e a ordem em que lista, pedido e conta são travados."""
import threading
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connections
from django.test import Client, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from intra import decisoes, gestores, privacidade
from intra.models import GestorAutorizado, RegraUsuario

from .base import PDF, SENHA, BaseReembolso, S, User
from .test_edicao_do_financeiro import ComFinanceiro, Edicao

AUTORIZADO, PENDENTE, RECUSADO = GestorAutorizado.AUTORIZADO, GestorAutorizado.PENDENTE, GestorAutorizado.RECUSADO
GESTOR, FINANCEIRO = RegraUsuario.ROLE_GESTOR, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
NOVO = "novo@example.test"


def lista():
    return dict(GestorAutorizado.objects.values_list("email", "situacao"))


class ListaTest(ComFinanceiro):
    def adicionar(self, texto):
        r = self.client.post(reverse("intra:gestores_adicionar"), {"emails": texto}, follow=True)
        return " ".join(str(m) for m in r.context["messages"])

    def test_quem_e_so_do_financeiro_nao_vira_gestor_por_nenhum_botao(self):
        for situacao in (PENDENTE, RECUSADO):
            with self.subTest(situacao):
                GestorAutorizado.objects.update_or_create(email=self.financeiro.email, defaults={"situacao": situacao})
                r = self.client.post(
                    reverse("intra:gestores_decidir"), {"email": self.financeiro.email, "acao": "autorizar"}, follow=True
                )
                self.assertContains(r, "já faz a segunda aprovação")
                self.assertEqual(lista()[self.financeiro.email], situacao)
                self.assertFalse(self.financeiro.regras_usuario.filter(role=GESTOR).exists())

    def test_quem_tem_os_dois_papeis_continua_podendo(self):
        RegraUsuario.objects.create(user=self.chefe, role=FINANCEIRO)
        self.adicionar(self.chefe.email)
        self.assertEqual(lista()[self.chefe.email], AUTORIZADO)

    def test_email_comprido_nao_impede_os_outros(self):
        comprido = f"{'a' * 60}@{'b' * 60}.{'c' * 60}.{'d' * 60}.{'e' * 30}.test"
        aviso = self.adicionar(f"{comprido} {NOVO}")
        self.assertIn("Não reconheci", aviso)
        self.assertEqual(lista(), {NOVO: AUTORIZADO})

    def test_conta_desativada_aparece_na_lista(self):
        User.objects.filter(pk=self.chefe.pk).update(is_active=False)
        self.assertContains(self.client.get(reverse("intra:gestores")), "conta desativada", 1)

    def test_quem_indicou_foi_quem_salvou(self):
        sol = self.solicitacao()
        mail.outbox.clear()
        self.salvar(sol, nome_gestor=NOVO)
        self.assertEqual(GestorAutorizado.objects.get(email=NOVO).indicado_por, self.financeiro)
        self.assertIn(f"{self.financeiro.email} indicou", mail.outbox[0].body)

    def test_pedido_nao_volta_a_esperar_gestor_recusado(self):
        sol = self.solicitacao()
        gestores.recusar(self.chefe.email, self.financeiro)
        self.assertIn("não autorizou", self.salvar(sol, status_admin="aguardando_gestor"))
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor")
        self.salvar(sol, status_admin="aguardando_gestor", nome_gestor=self.outro_gestor.email)
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")


class ContaNovaTest(BaseReembolso):
    def test_primeiro_acesso_assume_os_pedidos_que_esperavam(self):
        sol = self.solicitacao(nome_gestor=NOVO)
        gestores.autorizar(NOVO, self.financeiro)
        self.client.post("/esqueceu-acesso/", {"email": NOVO})
        nova = User.objects.get(email=NOVO)
        sol.refresh_from_db()
        self.assertEqual(sol.gestor, nova)
        self.entrar(nova)
        self.assertContains(self.client.get("/aprovar-reembolsos/"), "1 pedido esperando você")


class TrocaDeEmailTest(ComFinanceiro):
    def trocar(self, pessoa, email):
        mail.outbox.clear()
        r = self.client.post(reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]), {
            "editar_acesso": "1", "email": email, "tipo_pessoa": "PF", "nome_solicitante": "Pessoa",
        }, follow=True)
        pessoa.refresh_from_db()
        return " ".join(str(m) for m in r.context["messages"])

    def test_autorizacao_acompanha_o_gestor(self):
        antes = self.chefe.email
        gestores.autorizar(antes, self.financeiro)
        self.trocar(self.chefe, NOVO)
        self.assertEqual((self.chefe.email, lista()), (NOVO, {NOVO: AUTORIZADO}))
        self.client.logout()
        self.client.post("/esqueceu-acesso/", {"email": antes})
        self.assertFalse(User.objects.get(email=antes).regras_usuario.exists())

    def test_autorizacao_antiga_vence_a_indicacao_do_email_novo(self):
        GestorAutorizado.objects.create(email=NOVO, situacao=PENDENTE)
        self.trocar(self.chefe, NOVO)
        self.assertEqual(lista(), {NOVO: AUTORIZADO})

    def test_email_recusado_pede_a_autorizacao_antes(self):
        GestorAutorizado.objects.create(email=NOVO, situacao=RECUSADO)
        self.assertIn("Autorize em Gestores", self.trocar(self.chefe, NOVO))
        self.assertNotEqual(self.chefe.email, NOVO)
        self.assertEqual(lista()[NOVO], RECUSADO)

    def test_solicitante_troca_sem_mexer_na_lista(self):
        GestorAutorizado.objects.create(email=self.colega.email, situacao=RECUSADO)
        GestorAutorizado.objects.create(email=NOVO, situacao=RECUSADO)
        antes = lista()
        self.trocar(self.colega, "outro.novo@example.test")
        self.trocar(self.colega, NOVO)
        self.assertEqual((self.colega.email, lista()), (NOVO, antes))
        self.assertFalse(self.colega.regras_usuario.exists())

    def test_autorizacao_acompanha_quem_ainda_nao_tem_o_papel(self):
        """Conta criada no painel. Se o e-mail antigo ficasse autorizado, quem o usasse depois entraria como gestor."""
        GestorAutorizado.objects.create(email=self.colega.email, situacao=AUTORIZADO)
        self.trocar(self.colega, NOVO)
        self.assertEqual(lista(), {NOVO: AUTORIZADO})
        self.assertTrue(self.colega.regras_usuario.filter(role=GESTOR).exists())

    def test_indicacao_pendente_acompanha_a_pessoa(self):
        sol = self.solicitacao(nome_gestor=self.colega.email)
        GestorAutorizado.objects.create(email=self.colega.email, situacao=PENDENTE)
        self.trocar(self.colega, NOVO)
        self.assertEqual(lista(), {NOVO: PENDENTE})
        gestores.autorizar(NOVO, self.financeiro)
        sol.refresh_from_db()
        self.assertEqual((sol.gestor, sol.nome_gestor), (self.colega, NOVO))

    def test_email_corrigido_liga_os_pedidos_e_avisa(self):
        sol = self.solicitacao(nome_gestor=NOVO)
        self.assertIsNone(sol.gestor)
        self.trocar(self.chefe, NOVO)
        sol.refresh_from_db()
        self.assertEqual(sol.gestor, self.chefe)
        self.assertEqual([m.to for m in mail.outbox if "Aguardando sua Aprovação" in m.subject], [[NOVO]])

    def test_quem_ja_estava_na_lista_com_o_email_certo_vira_gestor(self):
        gestores.autorizar(NOVO, self.financeiro)
        self.trocar(self.colega, NOVO)
        self.assertTrue(self.colega.regras_usuario.filter(role=GESTOR).exists())

    def test_pedido_aberto_mostra_o_email_novo_e_o_pago_fica_como_foi(self):
        antes = self.chefe.email
        aberto, pago = self.solicitacao(), self.aprovada(aprovado_por_gestor=self.chefe)
        self.pagar(pago)
        assinado = pago.documentos_assinatura.get().sha256
        self.trocar(self.chefe, NOVO)
        aberto.refresh_from_db()
        pago.refresh_from_db()
        self.assertEqual((aberto.nome_gestor, pago.nome_gestor), (NOVO, antes))
        self.assertEqual(pago.documentos_assinatura.get().sha256, assinado)

    def test_troca_no_painel_segue_a_mesma_regra(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        self.entrar(raiz)
        url = reverse("admin:auth_user_change", args=[self.chefe.pk])
        dados = {
            "username": "chefe", "email": NOVO, "is_active": "on", "date_joined_0": "2026-01-01",
            "date_joined_1": "10:00:00", "regras_usuario-TOTAL_FORMS": "0", "regras_usuario-INITIAL_FORMS": "0",
        }
        sol = self.solicitacao()
        GestorAutorizado.objects.create(email=NOVO, situacao=RECUSADO)
        self.assertContains(self.client.post(url, dados), "Autorize em Gestores")
        GestorAutorizado.objects.all().delete()
        self.assertEqual(self.client.post(url, dados).status_code, 302)
        sol.refresh_from_db()
        self.assertEqual((lista(), sol.nome_gestor), ({NOVO: AUTORIZADO}, NOVO))


class DoisPapeisTest(BaseReembolso):
    """Quem é gestor e financeiro decide cada pedido pelo papel da fila em que ele está."""

    def setUp(self):
        super().setUp()
        RegraUsuario.objects.create(user=self.chefe, role=FINANCEIRO)
        self.primeira = self.solicitacao()
        self.segunda = self.solicitacao(gestor=self.outro_gestor, status_gestor=S.STATUS_APROVADO)
        self.entrar(self.chefe)

    def fila(self, como=""):
        r = self.client.get("/aprovar-reembolsos/", {"como": como} if como else {})
        return r, [s.pk for s in r.context["solicitacoes"]]

    def decidir(self, sol, acao="aprovar", **dados):
        self.client.post(f"/reembolso/{sol.pk}/decidir/", {"acao": acao, "versoes": self.versoes(sol), **dados})
        sol.refresh_from_db()
        return sol.status_gestor, sol.status_gestor_admin

    def test_cada_fila_mostra_so_o_que_e_dela(self):
        tela, pedidos = self.fila("gestor")
        self.assertEqual((pedidos, tela.context["tela"]["financeiro"]), ([self.primeira.pk], False))
        self.assertNotContains(tela, 'id="janela-pagamento"')
        tela, pedidos = self.fila("financeiro")
        self.assertEqual((pedidos, tela.context["tela"]["financeiro"]), ([self.segunda.pk], True))
        self.assertContains(tela, 'id="janela-pagamento"')
        self.assertContains(tela, "Como gestor (1)")

    def test_sem_escolher_abre_a_que_tem_pedido(self):
        self.assertEqual(self.fila()[1], [self.primeira.pk])
        self.decidir(self.primeira, como="gestor")
        self.assertEqual(sorted(self.fila()[1]), [self.primeira.pk, self.segunda.pk])

    def test_decide_um_a_um_nos_dois_papeis(self):
        self.assertEqual(self.decidir(self.primeira, como="gestor"), (S.STATUS_APROVADO, S.STATUS_PENDENTE))
        self.assertEqual(self.decidir(self.segunda, como="financeiro"), (S.STATUS_APROVADO, S.STATUS_APROVADO))

    def test_rejeita_como_financeiro(self):
        self.decidir(self.segunda, "rejeitar", como="financeiro", motivo_rejeicao="Sem verba")
        self.assertEqual(self.segunda.status_gestor_admin, S.STATUS_REJEITADO)

    def test_lote_como_financeiro_paga(self):
        r = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "como": "financeiro", "ids_csv": str(self.segunda.pk),
            "versoes": self.versoes(self.segunda), "marcar_como_pago": "on",
        })
        self.segunda.refresh_from_db()
        self.assertTrue(self.segunda.pago)
        self.assertRedirects(r, "/aprovar-reembolsos/?como=financeiro")

    def test_janela_de_pagamento_manda_o_papel(self):
        self.assertContains(self.fila("financeiro")[0], 'name="como" value="financeiro"', 4)

    def test_quem_tem_um_papel_so_nao_escolhe_o_outro(self):
        self.entrar(self.outro_gestor)
        tela, _ = self.fila("financeiro")
        self.assertFalse(tela.context["tela"]["financeiro"])
        self.assertNotContains(tela, "Como financeiro")
        self.segunda.refresh_from_db()
        self.assertEqual(self.decidir(self.segunda, como="financeiro")[1], S.STATUS_PENDENTE)
        self.entrar(self.financeiro)
        self.assertEqual(self.decidir(self.primeira, como="gestor")[0], S.STATUS_PENDENTE)


class SemDadosBancariosTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.chefe.perfil_solicitante.delete()
        self.sol = self.solicitacao()
        self.sol.itens.update(anexo="")
        item = self.sol.itens.get()
        item.anexo.save("r.pdf", SimpleUploadedFile("r.pdf", PDF))
        self.item = item
        self.entrar(self.chefe)

    def test_gestor_confere_e_decide(self):
        for url in (
            f"/reembolso/{self.sol.pk}/detalhe-gestor/", f"/reembolso/{self.sol.pk}/anexos/",
            f"/reembolso/{self.sol.pk}/pdf/", f"/anexo/{self.item.pk}/", "/ultimos-reembolsos-gestor/",
        ):
            with self.subTest(url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(
            f"/reembolso/{self.sol.pk}/decidir/", {"acao": "aprovar", "versoes": self.versoes(self.sol)}
        )
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor, S.STATUS_APROVADO)

    def test_gestor_decide_varios(self):
        self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids_csv": str(self.sol.pk), "versoes": self.versoes(self.sol),
        })
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor, S.STATUS_APROVADO)

    def test_pedir_e_assinar_ainda_pedem_o_cadastro(self):
        for url in ("/reembolso/", "/meus-reembolsos/", f"/reembolso/{self.sol.pk}/assinar/"):
            with self.subTest(url):
                self.assertIn("/completar-cadastro/", self.client.get(url)["Location"])


class ContaParadaTest(ComFinanceiro):
    def test_quem_foi_desativado_no_meio_nao_decide(self):
        sol = self.aprovada()
        User.objects.filter(pk=self.financeiro.pk).update(is_active=False)
        with self.assertRaisesMessage(decisoes.NaoPermitido, "não está mais ativa"):
            decisoes.marcar_paga(sol.pk, self.financeiro, None)
        for agir in (gestores.autorizar, gestores.recusar):
            with self.assertRaisesMessage(gestores.NaoPodeAutorizar, "não está mais ativa"):
                agir(NOVO, self.financeiro)
        self.assertEqual(lista(), {})


class DuasConexoes(Edicao):
    """Duas conexões de verdade: a segunda espera a primeira terminar, e nenhuma fica presa."""

    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        cache.clear()
        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", GESTOR)
        self.outro = self.pessoa("outro", GESTOR)
        self.financeiro = self.pessoa("fin", FINANCEIRO)
        self.outra = self.pessoa("fin2", FINANCEIRO)

    def cliente(self, user):
        cliente = Client()
        cliente.force_login(user)
        return cliente

    def durante(self, uma, outra, onde, antes=False):
        """No meio de `uma`, em `onde`, começa `outra`. Devolve os erros das duas."""
        modulo, nome = onde
        original, erros, principal, ja = getattr(modulo, nome), [], threading.current_thread(), []

        def rodar():
            try:
                outra()
            except Exception as erro:
                erros.append(str(erro))
            finally:
                connections.close_all()

        linha = threading.Thread(target=rodar)

        def no_meio(*args, **kwargs):
            if threading.current_thread() is not principal or ja:
                return original(*args, **kwargs)
            ja.append(1)
            resultado = None if antes else original(*args, **kwargs)
            linha.start()
            linha.join(1)
            self.assertTrue(linha.is_alive(), "A outra ação não esperou.")
            return original(*args, **kwargs) if antes else resultado

        with patch.object(modulo, nome, no_meio):
            try:
                uma()
            except AssertionError:
                raise
            except Exception as erro:
                erros.append(str(erro))
        linha.join(20)
        self.assertFalse(linha.is_alive())
        return erros

    def pedir(self, gestor, **campos):
        return self.cliente(self.dono).post("/reembolso/", {
            **self.tela(self.modelo, nome_gestor=gestor), "versao": "", "status_admin": "",
            "tipo_despesa_0": "REFEICAO", "anexo_0": SimpleUploadedFile("r.pdf", PDF), **campos,
        })


@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(DuasConexoes, TransactionTestCase):
    def test_gestor_recusado_enquanto_o_pedido_e_enviado(self):
        import intra.views.reembolso as tela

        self.modelo = self.solicitacao()
        erros = self.durante(
            lambda: self.pedir(self.chefe.email), lambda: gestores.recusar(self.chefe.email, self.financeiro), (tela, "_gravar")
        )
        self.assertEqual(erros, [])
        self.assertEqual(S.objects.count(), 2)
        self.assertEqual({self.situacao_de(s) for s in S.objects.all()}, {"rejeitado_gestor"})

    def test_autorizado_que_ainda_nao_tem_conta_segue_a_mesma_regra(self):
        import intra.views.reembolso as tela

        self.modelo = self.solicitacao()
        cliente = self.cliente(self.financeiro)
        for enviar in (
            lambda: self.pedir(NOVO),
            lambda: cliente.post(self.url(self.modelo), self.tela(self.modelo, nome_gestor=NOVO)),
        ):
            gestores.autorizar(NOVO, self.financeiro)
            erros = self.durante(enviar, lambda: gestores.recusar(NOVO, self.outra), (tela, "_gravar"))
            self.assertEqual(erros, [])
            self.assertEqual({self.situacao_de(s) for s in S.objects.filter(nome_gestor=NOVO)}, {"rejeitado_gestor"})
        self.assertEqual(S.objects.filter(nome_gestor=NOVO).count(), 2)

    def test_pedido_enviado_enquanto_o_gestor_e_recusado(self):
        self.modelo = self.solicitacao()
        erros = self.durante(
            lambda: gestores.recusar(self.chefe.email, self.financeiro), lambda: self.pedir(self.chefe.email),
            (gestores, "_segurar_contas"),
        )
        self.assertEqual((erros, S.objects.count()), ([], 1))

    def test_gestor_excluido_enquanto_o_pedido_e_enviado_a_ele(self):
        import intra.views.reembolso as tela

        self.modelo = self.solicitacao(gestor=self.outro, nome_gestor=self.outro.email)
        erros = self.durante(
            lambda: self.pedir(self.chefe.email), lambda: privacidade.excluir(self.chefe, self.financeiro), (tela, "_gravar")
        )
        self.assertIn("dependem desta pessoa como gestor", " ".join(erros))
        self.assertEqual(S.objects.filter(gestor=self.chefe).count(), 1)

    def test_pedido_enviado_a_quem_esta_sendo_excluido(self):
        self.modelo = self.solicitacao(gestor=self.outro, nome_gestor=self.outro.email)
        email = self.chefe.email
        erros = self.durante(
            lambda: privacidade.excluir(self.chefe, self.financeiro), lambda: self.pedir(email), (privacidade, "impedimentos")
        )
        self.assertEqual(erros, [])
        self.assertIsNone(S.objects.get(nome_gestor=email).gestor)
        self.assertEqual(lista()[email], PENDENTE)

    def test_financeiro_excluido_enquanto_decide(self):
        for agir in (
            lambda pk: decisoes.aprovar_no_financeiro(pk, self.outra),
            lambda pk: decisoes.rejeitar_no_financeiro(pk, self.outra, "motivo"),
        ):
            sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
            erros = self.durante(
                lambda: privacidade.excluir(self.outra, self.financeiro), lambda: agir(sol.pk),  # noqa: B023
                (privacidade, "impedimentos"),
            )
            self.assertEqual(erros, ["A sua conta não está mais ativa."])
            self.assertEqual(self.situacao_de(sol), "aguardando_gestor_admin")
            self.outra = self.pessoa("fin3", FINANCEIRO)

    def test_financeiro_excluido_enquanto_edita(self):
        sol, cliente = self.aprovada(), self.cliente(self.outra)
        dados, respostas = self.tela(sol, valor_0="8,00"), []
        erros = self.durante(
            lambda: privacidade.excluir(self.outra, self.financeiro),
            lambda: respostas.append(cliente.post(self.url(sol), dados).status_code), (privacidade, "impedimentos"),
        )
        sol.refresh_from_db()
        self.assertEqual((erros, respostas, sol.valor_total), ([], [302], 10))

    def test_financeiro_excluido_enquanto_autoriza_ou_recusa(self):
        for agir in (gestores.autorizar, gestores.recusar):
            with self.subTest(agir.__name__):
                gestores.autorizar(NOVO, self.outra)  # decidido por ela: apagar a conta mexe neste registro
                erros = self.durante(
                    lambda: agir(NOVO, self.outra), lambda: privacidade.excluir(self.outra, self.financeiro),  # noqa: B023
                    (gestores, "_segurar_contas"), antes=True,
                )
                self.assertEqual(erros, [])
                self.assertFalse(User.objects.filter(username="fin2").exists())
                self.assertIsNone(GestorAutorizado.objects.get(email=NOVO).decidido_por)
                self.outra = self.pessoa("fin2", FINANCEIRO)

    def test_troca_de_email_e_envio_para_o_antigo(self):
        from intra import cadastro

        self.modelo = self.solicitacao()
        cliente, antigo = self.cliente(self.financeiro), self.chefe.email
        erros = self.durante(
            lambda: cliente.post(reverse("intra:gestao_cadastro_editar", args=[self.chefe.pk]), {
                "editar_acesso": "1", "email": NOVO, "tipo_pessoa": "PF", "nome_solicitante": "Chefe",
            }),
            lambda: self.pedir(antigo), (cadastro, "travar"),
        )
        self.assertEqual(erros, [])
        self.assertEqual(lista(), {NOVO: AUTORIZADO, antigo: PENDENTE})
        self.modelo.refresh_from_db()
        self.assertEqual(self.modelo.nome_gestor, NOVO)
