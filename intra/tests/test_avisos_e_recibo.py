"""O sino do topo, o recibo depois do envio, o caminho do pedido e as etapas do dashboard."""
from datetime import timedelta
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone

from intra import detalhe, painel
from intra.filtros import STATUS_EM_PROCESSO, Filtros, q_em_processo, q_status
from intra.models import Configuracao, GestorAutorizado
from intra.situacao import _get_status_descritivo

from .base import S, BaseReembolso


class SinoTest(BaseReembolso):
    def avisos(self, user, url):
        return [a["titulo"] for a in self.entrar(user).get(url).context["avisos"]]

    def test_diz_a_cada_pessoa_o_que_espera_por_ela(self):
        nova = self.solicitacao()
        paga = self.aprovada(pago=True, aprovado_por_gestor=self.chefe)
        self.solicitacao(status_gestor=S.STATUS_APROVADO)
        assinar = f"Pedido #{paga.pk} espera sua assinatura"
        for url in ("/", reverse("intra:meu_perfil")):  # o início já contou; a outra tela conta sozinha
            with self.subTest(url):
                self.assertEqual(self.avisos(self.dono, url), [assinar])
                self.assertEqual(self.avisos(self.chefe, url), [assinar, "1 pedido esperando sua aprovação"])
                self.assertEqual(self.avisos(self.financeiro, url), ["1 pedido esperando sua aprovação"])
                self.assertEqual(self.avisos(self.colega, url), [])
        self.assertEqual(_get_status_descritivo(nova), "aguardando_gestor")

    def test_sino_e_tela_de_aprovar_contam_os_mesmos_pedidos(self):
        amanha = timezone.localdate() + timedelta(days=1)
        self.aprovada()
        self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=amanha)
        self.aprovada(pago=True)
        proprio = self.aprovada(user=self.financeiro)
        for aprova_proprio, para_pagar in ((False, 1), (True, 2)):
            with patch("intra.empresa.atual", return_value=Configuracao(financeiro_aprova_proprio=aprova_proprio)):
                esperado = f"{para_pagar} pedido{'s' if para_pagar > 1 else ''} esperando o pagamento"
                for url in ("/", reverse("intra:meu_perfil")):
                    with self.subTest(url, aprova_proprio=aprova_proprio):
                        self.assertEqual(self.avisos(self.financeiro, url), [esperado])
                tela = self.client.get(reverse("intra:aprovar_reembolsos"))
                self.assertEqual(tela.context["page_obj"].paginator.count, para_pagar)
        self.assertEqual(_get_status_descritivo(proprio), "aguardando_pagamento")
        self.solicitacao(status_gestor=S.STATUS_APROVADO)
        self.assertContains(self.entrar(self.financeiro).get("/"), "1 pedido esperando sua aprovação e 2 esperando o pagamento")

    def test_financeiro_ve_o_gestor_por_confirmar(self):
        GestorAutorizado.objects.create(email="novo@example.test", situacao=GestorAutorizado.PENDENTE)
        self.assertEqual(self.avisos(self.financeiro, "/"), ["Gestor novo para confirmar"])
        self.assertEqual(self.avisos(self.chefe, "/"), [])


class ReciboTest(BaseReembolso):
    def test_so_quem_pediu_ve(self):
        sol = self.solicitacao()
        url = reverse("intra:reembolso_enviado", args=[sol.pk])
        for user, codigo in ((self.dono, 200), (self.colega, 404), (self.chefe, 404), (self.financeiro, 404)):
            with self.subTest(user.email):
                self.assertEqual(self.entrar(user).get(url).status_code, codigo)

    def test_rascunho_nao_tem_recibo(self):
        sol = self.solicitacao(status=S.STATUS_RASCUNHO)
        self.assertRedirects(
            self.entrar(self.dono).get(reverse("intra:reembolso_enviado", args=[sol.pk])),
            reverse("intra:meus_reembolsos"),
        )

    def test_rejeitado_vai_para_onde_se_corrige(self):
        sol = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        self.assertRedirects(
            self.entrar(self.dono).get(reverse("intra:reembolso_enviado", args=[sol.pk])),
            reverse("intra:meus_reembolsos"),
        )

    def test_abrir_de_novo_nao_envia_outro(self):
        sol = self.solicitacao()
        for _ in range(2):
            self.entrar(self.dono).get(reverse("intra:reembolso_enviado", args=[sol.pk]))
        self.assertEqual(S.objects.count(), 1)


class CaminhoTest(BaseReembolso):
    def test_mostra_onde_o_pedido_esta(self):
        amanha = timezone.localdate() + timedelta(days=1)
        casos = (
            (self.solicitacao(status=S.STATUS_RASCUNHO), []),
            (self.solicitacao(), ["feita", "agora", "espera", "espera", "espera"]),
            (self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO),
             ["feita", "recusada", "espera", "espera", "espera"]),
            (self.aprovada(status=S.STATUS_REJEITADO, status_gestor_admin=S.STATUS_REJEITADO),
             ["feita", "feita", "recusada", "espera", "espera"]),
            (self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=amanha),
             ["feita", "feita", "feita", "agora", "espera"]),
            (self.aprovada(pago=True), ["feita", "feita", "feita", "feita", "agora"]),
            # Registros antigos: a etiqueta e o caminho dizem a mesma coisa, mesmo sem as decisões gravadas.
            (self.solicitacao(status=S.STATUS_PAGAMENTO_AGENDADO), ["feita", "feita", "feita", "agora", "espera"]),
            (self.solicitacao(pago=True), ["feita", "feita", "feita", "feita", "agora"]),
            (self.solicitacao(status=S.STATUS_CONCLUIDO, concluido=True), ["feita"] * 5),  # antigo, sem as decisões
        )
        for sol, esperado in casos:
            situacao = _get_status_descritivo(sol)
            with self.subTest(situacao):
                self.assertEqual([e["estado"] for e in detalhe.caminho(sol, situacao)], esperado)


    def test_concluido_sem_assinatura_nao_diz_que_assinaram(self):
        sol = self.aprovada(status=S.STATUS_CONCLUIDO, concluido=True, pago=True)
        self.assertEqual(detalhe.caminho(sol, "concluido")[-1]["nome"], "Concluído")

    def test_diz_em_palavras_que_foi_rejeitado_e_que_voltou(self):
        ontem = timezone.now() - timedelta(days=1)
        sol = self.solicitacao(aprovado_em_gestor=ontem, aprovado_em_gestor_admin=ontem)
        etapas = detalhe.caminho(sol, "rejeitado_gestor_admin")
        self.assertEqual(etapas[0]["nome"], "Reenviado")
        self.assertIn("rejeitado em", etapas[2]["quando"])


class EtapasTest(BaseReembolso):
    def test_somam_o_em_processo(self):
        self.solicitacao(status_gestor=S.STATUS_APROVADO)
        self.aprovada()
        self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO)
        self.aprovada(status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, pago=True)
        self.aprovada(status=S.STATUS_PENDENTE)  # registro antigo: aprovado, com a situação por atualizar
        self.aprovada(status=S.STATUS_CONCLUIDO, concluido=True, pago=True)
        # Mais antigos: a data ficou, mas já foi pago; e agendado sem as decisões gravadas.
        self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, pago=True)
        self.solicitacao(status=S.STATUS_PAGAMENTO_AGENDADO)
        for escolha in ({}, {"tipo_despesa": "X"}, {"status": S.STATUS_AGUARDANDO_PAGAMENTO}, {"status": "concluido"}):
            with self.subTest(escolha):
                dados = painel.calcular(Filtros.de(escolha))
                self.assertEqual(sum(e["count"] for e in dados["etapas"]), dados["numeros"]["count_em_processo"])
                self.assertEqual(sum(e["total"] for e in dados["etapas"]), dados["numeros"]["total_em_processo"])
        self.assertEqual([e["count"] for e in painel.calcular(Filtros())["etapas"]], [1, 2, 2, 2])

    def test_a_etapa_e_a_da_etiqueta(self):
        """O dashboard e a lista filtrada dizem o mesmo que a etiqueta do pedido, em qualquer combinação antiga."""
        decisoes = (S.STATUS_PENDENTE, S.STATUS_APROVADO)
        for status in (S.STATUS_PENDENTE, S.STATUS_AGUARDANDO_PAGAMENTO, S.STATUS_PAGAMENTO_AGENDADO,
                       S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, S.STATUS_REJEITADO):
            for gestor in decisoes:
                for financeiro in decisoes:
                    for pago in (False, True):
                        self.solicitacao(status=status, status_gestor=gestor, status_gestor_admin=financeiro, pago=pago)
        self.solicitacao(status_gestor=S.STATUS_APROVADO, status_gestor_admin="OUTRA")
        em_processo = S.objects.filter(q_em_processo())
        achados = {status: set(em_processo.filter(q_status(status))) for status in STATUS_EM_PROCESSO}
        self.assertEqual(sum(map(len, achados.values())), em_processo.count())
        for status, pedidos in achados.items():
            self.assertTrue(pedidos)
            self.assertEqual({_get_status_descritivo(sol).upper() for sol in pedidos}, {status})
        # A lista do gestor traz também o que ainda espera a decisão dele, que não é etapa nenhuma destas.
        S.objects.update(aprovado_por_gestor=self.chefe)
        self.entrar(self.chefe)
        vistos = 0
        for status in STATUS_EM_PROCESSO:
            pagina = self.client.get("/ultimos-reembolsos-gestor/", {"status": status}).context["pagina"]
            pedidos = pagina.paginator.object_list
            self.assertEqual({_get_status_descritivo(sol).upper() for sol in pedidos}, {status})
            vistos += len(pedidos)
        todos = self.client.get("/ultimos-reembolsos-gestor/").context["pagina"].paginator.object_list
        self.assertEqual(vistos, sum(_get_status_descritivo(sol) != "aguardando_gestor" for sol in todos))

    def test_concluido_antigo_aparece_no_filtro_da_lista(self):
        sol = self.aprovada(status=S.STATUS_PENDENTE, concluido=True, pago=True)
        resposta = self.entrar(self.financeiro).get(
            "/ultimos-reembolsos/", {"tabela_atual": "concluidos", "status": S.STATUS_CONCLUIDO}
        )
        self.assertEqual(resposta.context["pedidos"], [sol])
