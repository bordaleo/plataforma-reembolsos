"""Pagar, programar e concluir: o que pode e o que não pode acontecer."""
from datetime import date, timedelta

from django.core import mail
from django.urls import NoReverseMatch, get_resolver, reverse
from django.utils import timezone

from .base import S, BaseReembolso


class ConcluirTest(BaseReembolso):
    def concluir(self, sol, user=None, metodo="post", **extra):
        self.entrar(user or self.financeiro)
        resposta = getattr(self.client, metodo)(
            f"/reembolso/{sol.pk}/concluir/", **extra
        )
        sol.refresh_from_db()
        return resposta

    def paga(self, **campos):
        dados = {
            "status": S.STATUS_PAGO_AGUARDANDO_ASSINATURAS,
            "pago": True,
            "pago_em": timezone.now(),
            "envelope_id_docusign": "env-1",
            "status_docusign": "completed",
        }
        dados.update(campos)
        return self.aprovada(**dados)

    def test_conclui_paga_e_assinada_e_registra(self):
        sol = self.paga()
        self.concluir(sol)
        self.assertTrue(sol.concluido)
        self.assertEqual(sol.status, S.STATUS_CONCLUIDO)
        self.assertIsNotNone(sol.concluido_em)
        self.assertEqual(sol.historico.get().usuario, self.financeiro)

    def test_recusa_o_que_falta(self):
        casos = {
            "sem pagamento": {"pago": False},
            "sem envelope": {"envelope_id_docusign": None},
            "sem todas as assinaturas": {"status_docusign": "sent"},
            "sem aprovação": {"status_gestor_admin": S.STATUS_PENDENTE},
        }
        for nome, campos in casos.items():
            with self.subTest(nome):
                sol = self.paga(**campos)
                self.concluir(sol)
                self.assertFalse(sol.concluido)

    def test_nao_conclui_duas_vezes(self):
        sol = self.paga()
        self.concluir(sol)
        quando = sol.concluido_em
        self.concluir(sol)
        self.assertEqual(sol.concluido_em, quando)
        self.assertEqual(sol.historico.count(), 1)

    def test_abrir_o_endereco_nao_conclui(self):
        sol = self.paga()
        self.concluir(sol, metodo="get")
        self.assertFalse(sol.concluido)

    def test_so_o_financeiro_conclui(self):
        for user in (self.dono, self.chefe):
            sol = self.paga()
            self.assertEqual(self.concluir(sol, user).status_code, 403)
            self.assertFalse(sol.concluido)

    def test_volta_so_para_paginas_do_sistema(self):
        resposta = self.concluir(self.paga(), HTTP_REFERER="https://fora.example/x")
        self.assertEqual(resposta["Location"], reverse("intra:ultimos_reembolsos"))
        resposta = self.concluir(
            self.paga(), HTTP_REFERER="http://testserver/aprovar-reembolsos/?page=2"
        )
        self.assertEqual(
            resposta["Location"], "http://testserver/aprovar-reembolsos/?page=2"
        )


class ProgramarPagamentoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.sol = self.solicitacao(status_gestor=S.STATUS_APROVADO)
        self.url = f"/reembolso/{self.sol.pk}/programar-pagamento/"
        self.entrar(self.financeiro)

    def conferir_intacta(self):
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor_admin, S.STATUS_PENDENTE)
        self.assertEqual(mail.outbox, [])

    def test_abrir_o_endereco_nao_envia_email(self):
        self.client.get(self.url)
        self.conferir_intacta()

    def test_sem_data_ou_com_data_invalida_nao_aprova(self):
        self.client.post(self.url, {})
        self.client.post(self.url, {"data_pagamento": "31/12/2026"})
        self.conferir_intacta()

    def test_data_futura_aprova_e_agenda(self):
        quando = date.today() + timedelta(days=5)
        self.client.post(self.url, {"data_pagamento": quando.isoformat(), "versoes": self.versoes(self.sol)})
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor_admin, S.STATUS_APROVADO)
        self.assertEqual(self.sol.status, S.STATUS_PAGAMENTO_AGENDADO)
        self.assertEqual(self.sol.data_pagamento_programada, quando)
        self.assertFalse(self.sol.pago)
        self.assertTrue(mail.outbox)

    def test_mudar_a_data_nao_repete_o_aviso_de_aprovacao(self):
        for dias in (5, 9):
            quando = date.today() + timedelta(days=dias)
            self.client.post(self.url, {"data_pagamento": quando.isoformat(), "versoes": self.versoes(self.sol)})
            self.sol.refresh_from_db()
            self.assertEqual(self.sol.data_pagamento_programada, quando)
            if dias == 5:
                avisos = len(mail.outbox)
        self.assertEqual(len(mail.outbox), avisos)

    def test_marcar_como_pago_aprova_e_paga(self):
        self.client.post(self.url, {"marcar_como_pago": "on", "versoes": self.versoes(self.sol)})
        self.sol.refresh_from_db()
        self.assertEqual(self.sol.status_gestor_admin, S.STATUS_APROVADO)
        self.assertTrue(self.sol.pago)


class RotasTest(BaseReembolso):
    def rotas(self):
        for grupo in get_resolver().url_patterns:
            if getattr(grupo, "app_name", "") == "intra":
                return grupo.url_patterns
        raise NoReverseMatch("intra")

    def test_nenhum_endereco_repetido(self):
        enderecos = [str(r.pattern) for r in self.rotas()]
        self.assertEqual(len(enderecos), len(set(enderecos)))

    def test_so_telas_de_acesso_abrem_sem_login(self):
        publicas = {"manual", "privacidade", "login", "logout", "esqueceu_acesso", "redefinir_senha", "convite", "sessao", "saude"}
        # Respondem 404 até serem ligadas: test_configuracao, test_politica e test_site.
        desligadas = {
            "configuracao", "trocar_politica", "politica", "marca_logo",
            "site_planos", "site_assinar", "site_demonstracao", "site_recebido", "site_privacidade",
        }
        for rota in self.rotas():
            if rota.name in publicas | desligadas:
                continue
            args = {n: 1 for n in rota.pattern.converters}
            url = reverse(f"intra:{rota.name}", kwargs=args)
            for metodo in ("get", "post"):
                with self.subTest(url=url, metodo=metodo):
                    resposta = getattr(self.client, metodo)(url)
                    self.assertEqual(resposta.status_code, 302)
                    self.assertTrue(resposta["Location"].startswith("/login/"))
