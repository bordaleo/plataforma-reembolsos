
from intra.models import ItemReembolso

from .base import S, BaseReembolso


class FiltrosTest(BaseReembolso):
    """Um concluído, um em processo e um rejeitado, com tipos de despesa diferentes."""

    def setUp(self):
        super().setUp()
        aprovado = {"status_gestor": S.STATUS_APROVADO, "aprovado_por_gestor": self.chefe}
        self.concluido = self.aprovada(status=S.STATUS_CONCLUIDO, concluido=True, pago=True, **aprovado)
        self.em_processo = self.aprovada(valor_total=40, **aprovado)
        self.rejeitado = self.solicitacao(
            status=S.STATUS_REJEITADO, status_gestor_admin=S.STATUS_REJEITADO, valor_total=5, **aprovado
        )
        ItemReembolso.objects.create(solicitacao=self.em_processo, tipo_despesa="TAXI", descricao="t", valor=30)

    def painel(self, **filtros):
        return self.entrar(self.financeiro).get("/dashboard/", filtros).context

    def totais(self, **filtros):
        contexto = self.painel(**filtros)
        return [contexto[f"total_{s}"] for s in ("concluido", "em_processo", "rejeitado")]

    def test_totais(self):
        self.assertEqual(self.totais(), [10, 40, 5])

    def test_status_mostra_so_a_situacao_pedida(self):
        self.assertEqual(self.totais(status="concluido"), [10, 0, 0])
        self.assertEqual(self.totais(status="em_processo"), [0, 40, 0])
        self.assertEqual(self.totais(status=S.STATUS_REJEITADO), [0, 0, 5])
        self.assertEqual(self.totais(status=S.STATUS_AGUARDANDO_PAGAMENTO), [0, 40, 0])

    def test_tipo_soma_so_os_itens_dele(self):
        self.assertEqual(self.totais(tipo_despesa="TAXI"), [0, 30, 0])
        self.assertEqual(self.totais(tipo_despesa="TAXI", status="concluido"), [0, 0, 0])

    def test_grafico_por_mes_segue_os_filtros(self):
        self.assertEqual(self.painel(tipo_despesa="TAXI")["tela"]["mesesEmProcesso"], [30])
        self.assertEqual(self.painel(status="concluido")["tela"]["mesesEmProcesso"], [0])

    def test_gastos_por_tipo_segue_o_status(self):
        self.assertEqual(sum(g["valor"] for g in self.painel(status="concluido")["gastos_por_tipo"]), 10)
        self.assertEqual(sum(g["valor"] for g in self.painel(status="em_processo")["gastos_por_tipo"]), 40)

    def test_valor_invalido_e_ignorado(self):
        self.assertEqual(self.totais(data_inicio="ontem", id="abc"), [10, 40, 5])

    def test_listas_separam_as_tres_situacoes(self):
        for pessoa, url in (
            (self.financeiro, "/ultimos-reembolsos/"),
            (self.chefe, "/ultimos-reembolsos-gestor/"),
        ):
            with self.subTest(url):
                self.entrar(pessoa)
                self.assertIn(self.em_processo, self.client.get(url).context["pedidos"])
                concluidos = self.client.get(url, {"tabela_atual": "concluidos"}).context
                self.assertEqual(concluidos["pedidos"], [self.concluido])
                self.assertIn({"id": "concluidos", "nome": "Concluídos", "total": 1}, concluidos["abas"])

    def test_gestor_ve_so_o_que_ele_decidiu(self):
        contexto = self.entrar(self.outro_gestor).get("/ultimos-reembolsos-gestor/").context
        self.assertEqual([aba["total"] for aba in contexto["abas"]], [0, 0, 0])
