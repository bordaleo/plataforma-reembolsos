"""A planilha para o contador: o que foi pago no período, somando igual ao dashboard."""
import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO

from django.urls import reverse
from django.utils.timezone import localdate, make_aware
from openpyxl import load_workbook

from intra import contador, painel
from intra.filtros import Filtros
from intra.models import CentroCusto, ItemReembolso

from .base import S
from .test_relatorios import Relatorios

URL = "/dashboard/contador/"


def as_(ano, mes, dia, hora=12, minuto=0):
    return make_aware(datetime(ano, mes, dia, hora, minuto))


class ContadorTest(Relatorios):
    def pago(self, valor="100.00", em=as_(2026, 11, 10), itens=None, **campos):
        """`itens`: (código, valor) de cada despesa."""
        sol = self.concluido(valor_total=valor, pago_em=em, **campos)
        sol.itens.all().delete()
        for codigo, quanto in [("1", valor)] if itens is None else itens:
            ItemReembolso.objects.create(
                solicitacao=sol, tipo_despesa="REFEICAO", cod_despesa=codigo, descricao="almoço", valor=quanto,
                data_despesa=date(2026, 11, 2),
            )
        return sol

    def esperando_assinatura(self, **campos):
        return self.pago(status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, concluido=False, concluido_em=None, **campos)

    def livro(self, inicio="", fim=""):
        resposta = self.exportar(URL, {"inicio": inicio, "fim": fim})
        self.assertEqual(resposta.status_code, 200, resposta.content[:300])
        return load_workbook(BytesIO(resposta.content))

    def lancamentos(self, *periodo):
        return self.linhas(self.livro(*periodo), "Lançamentos")

    def total(self, livro):
        return next(l[2] for l in livro["Por código"].iter_rows(values_only=True) if l[0] == "Total pago")

    def notas(self, livro):
        return " ".join(str(l[0]) for l in livro["Por código"].iter_rows(values_only=True) if l[0])

    def recusa(self, *periodo):
        resposta = self.exportar(URL, dict(zip(("inicio", "fim"), periodo)))
        self.assertEqual(resposta.status_code, 409)
        return resposta.json()["erro"]

    def test_uma_linha_por_despesa(self):
        CentroCusto.objects.create(CODIGO="7.1", DESCRICAO="Viagens", PROGRAMA="Area")
        sol = self.pago("30.10", itens=[("7.1", "10.05"), ("", "20.05")])
        um, dois = self.lancamentos()
        self.assertEqual(um["Data do pagamento"], datetime(2026, 11, 10))
        self.assertEqual((um["Pedido"], um["Código no orçamento"], um["Valor (R$)"]), (sol.pk, "7.1 - Viagens", 10.05))
        self.assertEqual((um["Data da despesa"], um["Descrição"]), (datetime(2026, 11, 2), "almoço"))
        self.assertEqual((dois["Código no orçamento"], dois["Valor (R$)"]), ("Sem código", 20.05))

    def test_o_mesmo_codigo_em_dois_programas(self):
        for programa, descricao in (("Area A", "Passagens"), ("Area B", "Aluguel")):
            CentroCusto.objects.create(CODIGO="1.1", DESCRICAO=descricao, PROGRAMA=programa)
            self.pago("100.00" if programa == "Area A" else "900.00", itens=[("1.1", "100" if programa == "Area A" else "900")], centro_custo=programa)
        self.pago("30.00", itens=[("1.1", "30")], centro_custo="Area B - Filial - Sul")
        CentroCusto.objects.create(CODIGO="2.2", DESCRICAO="Hotel", PROGRAMA="Area A")
        self.pago("5.00", itens=[("1.1", "4"), ("2.2", "1")], centro_custo="Programa que saiu")
        CentroCusto.objects.create(CODIGO="", DESCRICAO="Linha em branco", PROGRAMA="Area A")
        self.pago("7.00", itens=[("", "7")], centro_custo="Area A")
        livro = self.livro()
        linhas = {l[0]: l[2] for l in livro["Por código"].iter_rows(min_row=2, max_row=6, values_only=True)}
        self.assertEqual(linhas, {
            "1.1": 4, "1.1 - Aluguel": 930, "1.1 - Passagens": 100, "2.2 - Hotel": 1, "Sem código": 7,
        })
        self.assertEqual([l["Código no orçamento"] for l in self.linhas(livro, "Lançamentos")],
                         ["1.1 - Passagens", "1.1 - Aluguel", "1.1 - Aluguel", "1.1", "2.2 - Hotel", "Sem código"])

    def test_soma_por_codigo_e_total(self):
        self.pago("30.00", itens=[("7.1", "10.10"), ("7.2", "19.90")])
        self.pago("5.05", itens=[("7.1", "5.05")])
        livro = self.livro()
        linhas = {l[0]: l[1:3] for l in livro["Por código"].iter_rows(min_row=2, max_row=3, values_only=True)}
        self.assertEqual(linhas, {"7.1": (2, 15.15), "7.2": (1, 19.9)})
        self.assertEqual(self.total(livro), 35.05)

    def test_so_entra_o_que_foi_pago(self):
        entram = {self.pago().pk, self.esperando_assinatura().pk}
        self.rejeitado()
        self.decidido()
        self.decidido(status=S.STATUS_AGUARDANDO_PAGAMENTO, status_gestor_admin=S.STATUS_APROVADO)
        self.decidido(status=S.STATUS_PAGAMENTO_AGENDADO, status_gestor_admin=S.STATUS_APROVADO)
        self.solicitacao(status=S.STATUS_RASCUNHO)
        self.assertEqual({l["Pedido"] for l in self.lancamentos()}, entram)

    def test_sem_datas_o_total_e_o_do_dashboard(self):
        self.pago("10.33")
        self.pago("99999.99", em=None)
        self.pago("7.77", itens=[("1", "7.00")])
        self.esperando_assinatura(valor="20.20")
        self.rejeitado(valor_total="500")
        self.decidido(valor_total="600")
        numeros = painel.calcular(Filtros())
        esperam = next(e["total"] for e in numeros["etapas"] if e["status"] == S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        esperado = round(numeros["numeros"]["total_concluido"] + esperam, 2)
        livro = self.livro()
        self.assertEqual(self.total(livro), esperado)
        soma = sum(Decimal(str(l["Valor (R$)"])) for l in self.linhas(livro, "Lançamentos"))
        self.assertEqual(soma, Decimal(str(esperado)))

    def test_pedido_que_nao_fecha_ganha_a_diferenca(self):
        self.pago("10.00", itens=[("1", "7.50")])
        self.pago("10.00", itens=[("1", "12.00")])
        self.pago("3.00", itens=[])
        diferencas = [l["Valor (R$)"] for l in self.lancamentos() if l["Descrição"] == contador.DIFERENCA]
        self.assertEqual(diferencas, [2.5, -2, 3])

    def test_periodo_e_o_do_pagamento_no_horario_daqui(self):
        self.pago(em=as_(2026, 10, 31, 23, 59))
        dentro = [self.pago(em=as_(2026, 11, 1, 0, 1)).pk, self.pago(em=as_(2026, 11, 30, 23, 59)).pk]
        self.pago(em=as_(2026, 12, 1, 0, 1))
        self.assertEqual([l["Pedido"] for l in self.lancamentos("2026-11-01", "2026-11-30")], dentro)
        self.assertEqual(self.lancamentos("2026-11-01", "2026-11-30")[1]["Data do pagamento"], datetime(2026, 11, 30))

    def test_pago_sem_data_e_dito(self):
        self.pago()
        self.pago(em=None)
        livro = self.livro("2026-11-01", "2026-11-30")
        self.assertEqual(len(self.linhas(livro, "Lançamentos")), 1)
        self.assertIn("1 pedido sem a data do pagamento ficou de fora.", self.notas(livro))
        for periodo in (("2026-11-01", ""), ("", "2026-11-30")):
            self.assertIn("ficou de fora", self.notas(self.livro(*periodo)), periodo)
        self.assertNotIn("de fora", self.notas(self.livro()))
        self.pago(em=None)
        self.assertIn("2 pedidos sem a data do pagamento ficaram de fora.", self.recusa("2020-01-01", "2020-01-31"))

    def agendado(self, dias):
        """Pagamento programado para tantos dias atrás, que o sistema ainda não registrou."""
        dia = localdate() - timedelta(days=dias)
        return self.aprovada(
            status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=dia, aprovado_por_gestor=self.chefe,
        ), str(dia)

    def test_programado_registrado_com_atraso_entra_no_dia_programado(self):
        sol, dia = self.agendado(40)
        self.assertEqual(
            self.recusa(dia, dia), "Nenhum pedido pago nesse período. 1 pagamento agendado para esse período ainda não "
            "foi registrado. Confira em Últimos reembolsos e exporte de novo.",
        )
        self.client.get(reverse("intra:ultimos_reembolsos"))
        [linha] = self.lancamentos(dia, dia)
        self.assertEqual((linha["Pedido"], str(linha["Data do pagamento"].date())), (sol.pk, dia))
        self.assertNotIn("agendado", self.notas(self.livro(dia, dia)))
        hoje = str(localdate())
        self.assertEqual(self.recusa(hoje, hoje), "Nenhum pedido pago nesse período.")

    def test_planilha_diz_os_agendados_que_faltam_registrar(self):
        self.pago(em=as_(2026, 11, 10))
        _, antes = self.agendado(40)
        self.agendado(40)
        _, hoje = self.agendado(0)
        self.agendado(-1)
        dois = "2 pagamentos agendados para esse período ainda não foram registrados."
        self.assertIn(dois, self.recusa(antes, antes))
        self.assertIn("1 pagamento agendado", self.recusa(hoje, hoje))
        self.assertIn("3 pagamentos agendados", self.notas(self.livro()))
        for dias in (41, 39):
            dia = str(localdate() - timedelta(days=dias))
            self.assertNotIn("agendado", self.recusa(dia, dia))

    def test_o_que_nao_da(self):
        self.pago()
        self.assertEqual(self.recusa("2026-12-01", "2026-11-01"), "A data inicial é depois da final.")
        self.assertEqual(self.recusa("2020-01-01", "2020-01-31"), "Nenhum pedido pago nesse período.")
        for errada in ("31/12/2026", "2026-02-30", "9" * 5000):
            self.assertEqual(self.recusa(errada, ""), "Data inválida.")
            self.assertEqual(self.recusa("", errada), "Data inválida.")
        for corpo in ("[]", "1", "{", "null"):
            resposta = self.entrar(self.financeiro).post(URL, corpo, content_type="application/json")
            self.assertEqual(resposta.status_code, 400, corpo)

    def test_texto_nao_vira_formula(self):
        self.pago()
        ItemReembolso.objects.update(descricao="=1+1", cod_despesa="=2+2")
        livro = self.livro()
        celulas = [c for aba in livro for linha in aba.iter_rows() for c in linha if str(c.value).startswith("=")]
        self.assertEqual({c.data_type for c in celulas}, {"s"})
        self.assertEqual(len(celulas), 3)

    def test_nao_leva_documento_nem_conta(self):
        self.pago(forma_pagamento="PIX", pix_chave="chave-pix-da-pessoa", pix_cpf="52998224725")
        texto = str([l for aba in self.livro() for l in aba.iter_rows(values_only=True)])
        self.assertNotIn("chave-pix-da-pessoa", texto)
        self.assertNotIn("52998224725", texto)

    def test_so_o_financeiro(self):
        self.pago()
        corpo = json.dumps({"inicio": "", "fim": ""})
        for user in (self.dono, self.chefe, self.colega):
            self.assertEqual(self.entrar(user).post(URL, corpo, content_type="application/json").status_code, 403)
        self.assertEqual(self.entrar(self.financeiro).get(URL).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(URL, corpo, content_type="application/json").status_code, 302)

    def test_consultas_nao_crescem_com_os_pedidos(self):
        self.pago()
        with self.assertNumQueries(5):
            contador.gerar()
        for _ in range(4):
            self.pago()
        with self.assertNumQueries(5):
            contador.gerar()

    def test_a_janela_abre_no_mes_passado(self):
        from unittest import mock
        for hoje, inicio, fim in ((date(2027, 1, 31), "2026-12-01", "2026-12-31"), (date(2028, 3, 1), "2028-02-01", "2028-02-29")):
            with mock.patch("intra.views.dashboard.localdate", return_value=hoje):
                tela = self.entrar(self.financeiro).get(reverse("intra:dashboard_gestor"))
            self.assertContains(tela, f'id="contador_inicio" value="{inicio}"')
            self.assertContains(tela, f'id="contador_fim" value="{fim}"')


for _nome in [n for n in dir(Relatorios) if n.startswith("test_")]:
    setattr(ContadorTest, _nome, None)
del Relatorios
