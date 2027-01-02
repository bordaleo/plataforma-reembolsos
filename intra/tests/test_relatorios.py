"""Dashboard, listas, exportações e folha do pedido contam a mesma história."""
import base64
import json
from datetime import date, datetime, timedelta, timezone as dt_timezone
from io import BytesIO, StringIO
from threading import Event, Thread
from unittest import mock

from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localtime, make_aware
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

from intra import assinaturas, comprovantes, painel, privacidade
from intra.filtros import Filtros
from intra.models import HistoricoReembolso, ItemReembolso, PerfilSolicitante, Programa
from intra.pdf_folha import gerar_folha
from intra.textos import imprimivel

from .base import S, BaseReembolso

XLSX = "/dashboard/export-excel/"
PPTX = "/dashboard/export-pptx/"


def dia(ano, mes, numero=10):
    return make_aware(datetime(ano, mes, numero, 12))


class Relatorios(BaseReembolso):
    def decidido(self, criado_em=None, **campos):
        """Um pedido que o gestor aprovou."""
        campos = {"status_gestor": S.STATUS_APROVADO, "aprovado_por_gestor": self.chefe, **campos}
        sol = self.solicitacao(**campos)
        if criado_em:
            S.objects.filter(pk=sol.pk).update(criado_em=criado_em)
        return sol

    def concluido(self, **campos):
        return self.decidido(**{
            "status": S.STATUS_CONCLUIDO, "status_gestor_admin": S.STATUS_APROVADO,
            "pago": True, "concluido": True, "concluido_em": timezone.now(), **campos,
        })

    def rejeitado(self, **campos):
        return self.decidido(**{
            "status": S.STATUS_REJEITADO, "status_gestor_admin": S.STATUS_REJEITADO,
            "aprovado_em_gestor_admin": timezone.now(), **campos,
        })

    def exportar(self, url, dados):
        return self.entrar(self.financeiro).post(url, json.dumps(dados), content_type="application/json")

    def planilha(self, **filtros):
        resposta = self.exportar(XLSX, {"filtros": filtros})
        self.assertEqual(resposta.status_code, 200)
        return load_workbook(BytesIO(resposta.content))

    def linhas(self, livro, aba):
        cabecalho, *linhas = livro[aba].iter_rows(values_only=True)
        return [dict(zip(cabecalho, linha)) for linha in linhas]

    def janela(self, **busca):
        return self.entrar(self.financeiro).get(reverse("intra:dashboard_solicitacoes_json"), busca).json()


class NumerosTest(Relatorios):
    def test_lista_aberta_pelo_total_tem_os_pedidos_do_total(self):
        self.concluido()
        self.decidido()
        self.rejeitado()
        self.solicitacao()  # espera o gestor
        self.solicitacao(status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO)
        self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        for filtros, quantos in (({}, 3), ({"status": "concluido"}, 1), ({"status": S.STATUS_REJEITADO}, 1)):
            with self.subTest(filtros):
                numeros = painel.calcular(Filtros.de(filtros))["numeros"]
                self.assertEqual(numeros["total_geral_count"], quantos)
                self.assertEqual(self.janela(status_type="total", **filtros)["total"], quantos)
                for janela, numero in (
                    ("concluidos", "concluido"), ("em_processo", "em_processo"), ("rejeitados", "rejeitado"),
                ):
                    self.assertEqual(
                        self.janela(status_type=janela, **filtros)["total"], numeros[f"count_{numero}"], janela
                    )

    def test_lista_filtrada_por_tipo_mostra_o_valor_dos_itens_dele(self):
        sol = self.concluido(valor_total=40)
        for _ in range(2):
            ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="TAXI", descricao="t", valor=15)
        self.assertEqual(self.janela(status_type="total")["solicitacoes"][0]["valor_total"], 40)
        filtrada = self.janela(status_type="total", tipo_despesa="TAXI")["solicitacoes"]
        self.assertEqual([s["valor_total"] for s in filtrada], [30])

    def test_centros_de_custo_do_filtro_sao_os_da_empresa(self):
        Programa.objects.create(nome="Escola Aberta")
        Programa.objects.create(nome="Ainda sem pedido")
        antigo = self.concluido(centro_custo="Projeto encerrado")
        self.concluido(centro_custo="Escola Aberta")
        self.concluido(centro_custo="")
        self.solicitacao(centro_custo="Só no rascunho", status=S.STATUS_RASCUNHO)
        for url in ("/dashboard/", "/ultimos-reembolsos/"):
            with self.subTest(url):
                opcoes = self.entrar(self.financeiro).get(url).context["centros_custo"]
                self.assertIn("Ainda sem pedido", opcoes)
                self.assertNotIn("Só no rascunho", opcoes)
                self.assertEqual([o for o in opcoes if o in ("Escola Aberta", "Projeto encerrado", "")],
                                 ["Escola Aberta", "Projeto encerrado"])
        tela = self.client.get("/dashboard/", {"centro_custo": "Projeto encerrado"})
        self.assertContains(tela, '<option value="Projeto encerrado" selected>Projeto encerrado</option>', html=True)
        self.assertEqual(tela.context["total_geral_count"], 1)
        self.assertEqual(self.linhas(self.planilha(centro_custo="Projeto encerrado"), "Pedidos")[0]["Pedido"], antigo.pk)

    def test_area_com_espacos_no_nome(self):
        """O navegador junta os espaços do texto da opção: quem vale é o `value`."""
        for nome in ("Escola  Aberta", " Projeto antigo "):
            with self.subTest(nome):
                sol = self.concluido(centro_custo=nome)
                tela = self.entrar(self.financeiro).get("/dashboard/", {"centro_custo": nome})
                self.assertIn(f'<option value="{nome}" selected>', tela.content.decode())
                self.assertEqual(tela.context["total_geral_count"], 1)
                self.assertEqual([p["Pedido"] for p in self.linhas(self.planilha(centro_custo=nome), "Pedidos")], [sol.pk])

    def test_filtro_que_nao_vale_nao_aparece_como_aplicado(self):
        self.concluido()
        for campo, valor in (("id", "1e5"), ("status", "nao-existe"), ("data_fim", "2026-02-31")):
            for url in ("/dashboard/", "/ultimos-reembolsos/?tabela_atual=concluidos"):
                with self.subTest(campo, url=url):
                    tela = self.entrar(self.financeiro).get(url, {campo: valor, "tabela_atual": "concluidos"})
                    self.assertEqual((tela.context["active_filter_badges"], tela.context["filtros"][campo]), ([], ""))
                    self.assertEqual(len(tela.context.get("pedidos", [1])), 1)

    def test_area_sem_nome_e_total_exato(self):
        self.concluido(centro_custo="", valor_total="0.10")
        self.decidido(centro_custo="", valor_total="0.20")
        area = painel.calcular(Filtros())["areas"][0]
        self.assertEqual((area["centro_label"], area["total_geral"]), ("Sem centro de custo", 0.3))


class CenarioTest(Relatorios):
    """Um valor diferente para cada situação, área, mês e tipo: número trocado de lugar aparece."""

    def setUp(self):
        super().setUp()
        fim_de_marco = make_aware(datetime(2026, 3, 31, 23, 30))  # em Londres já é abril
        for nome, criar, area, quando, itens in (
            ("c1", self.concluido, "A", fim_de_marco, (("REFEICAO", 100), ("TAXI", 10), ("TAXI", 5))),
            ("c2", self.concluido, "B", dia(2026, 4), (("REFEICAO", 1000),)),
            ("e1", self.decidido, "A", dia(2026, 3), (("TAXI", 30),)),
            ("e2", self.decidido, "A", dia(2026, 5), (("REFEICAO", 7),)),
            ("r1", self.rejeitado, "A", dia(2026, 4), (("TAXI", 2),)),
            ("r2", self.rejeitado, "B", dia(2026, 5), (("TAXI", 400),)),
            ("r3", self.rejeitado, "B", dia(2026, 5), (("REFEICAO", 50),)),
        ):
            sol = criar(criado_em=quando, centro_custo=area, valor_total=sum(valor for _, valor in itens))
            sol.itens.all().delete()
            for tipo, valor in itens:
                ItemReembolso.objects.create(solicitacao=sol, tipo_despesa=tipo, descricao=nome, valor=valor)
            setattr(self, nome, sol)
        self.solicitacao(valor_total=9999, centro_custo="A")  # ainda com o gestor: não entra em nada

    def quadro(self, livro, aba):
        return [tuple(linha.values()) for linha in self.linhas(livro, aba)]

    def test_resumo_areas_e_meses(self):
        livro = self.planilha(data_inicio="2026-01-01")
        self.assertEqual(self.quadro(livro, "Resumo")[:4], [
            ("Total geral", 1604, 7, 100), ("Concluídos", 1115, 2, 28.57), ("Em processo", 37, 2, 28.57),
            ("Rejeitados", 452, 3, 42.86),
        ])
        self.assertEqual(list(self.linhas(livro, "Por área")[0]), [
            "Área", "Concluído (R$)", "Em processo (R$)", "Rejeitado (R$)", "Total (R$)", "Qtd. concluídos",
            "Qtd. em processo", "Qtd. rejeitados", "Qtd. total", "Taxa de aprovação", "Taxa de rejeição", "Taxa em processo",
        ])
        self.assertEqual(self.quadro(livro, "Por área"), [
            ("B", 1000, 0, 450, 1450, 1, 0, 2, 3, 33.33, 66.67, 0), ("A", 115, 37, 2, 154, 1, 2, 1, 4, 25, 25, 50),
        ])
        self.assertEqual(list(self.linhas(livro, "Por mês")[0]), ["Mês", "Concluído (R$)", "Em processo (R$)", "Rejeitado (R$)"])
        self.assertEqual(self.quadro(livro, "Por mês"), [("03/2026", 115, 30, 0), ("04/2026", 1000, 0, 2), ("05/2026", 0, 7, 450)])

    def test_tela_mostra_os_mesmos_numeros(self):
        tela = self.entrar(self.financeiro).get("/dashboard/")
        texto = " ".join(tela.content.decode().split())
        for nome, valor, resto in (
            ("Total geral", "1.604,00", "7 pedidos"), ("Concluídos", "1.115,00", "2 pedidos · 28,6%"),
            ("Em processo", "37,00", "2 pedidos · 28,6%"), ("Rejeitados", "452,00", "3 pedidos · 42,9%"),
        ):
            self.assertIn(f'<span class="kpi-nome">{nome}</span> <strong>R$ {valor}</strong> '
                          f'<span class="texto-suave">{resto}</span>', texto)
        self.assertEqual([a["centro_label"] for a in tela.context["areas_por_rejeicao"]], ["B", "A"])
        self.assertEqual(tela.context["area_mais_rejeitados"]["centro_label"], "B")

    def test_por_tipo_segue_todos_os_filtros(self):
        def tipos(**filtros):
            return {t["tipo"]: t["valor"] for t in painel.calcular(Filtros.de(filtros))["tipos"]}

        refeicao = next(iter(tipos(centro_custo="B")))
        for filtros, esperado in (
            ({}, {refeicao: 1100, "TAXI": 15}), ({"centro_custo": "B"}, {refeicao: 1000}),
            ({"data_fim": "2026-03-31"}, {refeicao: 100, "TAXI": 15}), ({"tipo_despesa": "TAXI"}, {"TAXI": 15}),
            ({"status": S.STATUS_REJEITADO}, {refeicao: 50, "TAXI": 402}), ({"status": "em_processo"}, {refeicao: 7, "TAXI": 30}),
            ({"id": str(self.c1.pk)}, {refeicao: 100, "TAXI": 15}),
        ):
            with self.subTest(filtros):
                self.assertEqual(tipos(**filtros), esperado)

    def test_filtro_de_tipo_conta_pedidos_e_nao_itens(self):
        livro = self.planilha(tipo_despesa="TAXI", data_inicio="2026-01-01")
        self.assertEqual([linha[1:3] for linha in self.quadro(livro, "Resumo")[:4]], [(447, 4), (15, 1), (30, 1), (402, 2)])
        esperados = {self.c1.pk, self.e1.pk, self.r1.pk, self.r2.pk}
        self.assertEqual({p["Pedido"] for p in self.linhas(livro, "Pedidos")}, esperados)
        self.assertEqual(sorted(i["Valor (R$)"] for i in self.linhas(livro, "Itens")), [2, 5, 10, 30, 400])
        janela = self.janela(status_type="total", tipo_despesa="TAXI")
        self.assertEqual({s["pk"]: s["valor_total"] for s in janela["solicitacoes"]},
                         {self.c1.pk: 15, self.e1.pk: 30, self.r1.pk: 2, self.r2.pk: 400})

    def test_linhas_dos_pedidos(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Fulana de Tal")
        S.objects.filter(pk=self.c1.pk).update(pago_em=dia(2026, 6), concluido_em=dia(2026, 7))
        pedidos = {p["Pedido"]: tuple(p.values())[1:10] for p in self.linhas(self.planilha(), "Pedidos")}
        self.assertEqual(pedidos[self.c1.pk], (
            "Fulana de Tal", "A", "Concluído", 115, "Sim", "Sim",
            datetime(2026, 3, 31, 23, 30), datetime(2026, 6, 10, 12), datetime(2026, 7, 10, 12),
        ))
        self.assertEqual(pedidos[self.e2.pk], (
            "Fulana de Tal", "A", "Aguarda financeiro", 7, "Não", "Não", datetime(2026, 5, 10, 12), None, None,
        ))
        self.assertEqual({s["nome_solicitante"] for s in self.janela()["solicitacoes"]}, {"Fulana de Tal"})

    def test_aguarda_financeiro_so_depois_do_gestor(self):
        self.solicitacao(status=S.STATUS_PAGAMENTO_AGENDADO)  # pedido antigo, agendado sem passar pelo gestor
        lista = self.entrar(self.financeiro).get("/ultimos-reembolsos/", {"status": "AGUARDANDO_GESTOR_ADMIN"})
        self.assertEqual({p.pk for p in lista.context["pedidos"]}, {self.e1.pk, self.e2.pk})


class MesesTest(Relatorios):
    def meses(self, **filtros):
        return [m["nome"] for m in painel.calcular(Filtros.de(filtros))["meses"]]

    def test_mes_sem_pedido_aparece_zerado(self):
        for mes in (1, 2, 6):
            self.concluido(criado_em=dia(2026, mes))
        meses = painel.calcular(Filtros(data_inicio="2026-01-01", data_fim="2026-06-30"))["meses"]
        self.assertEqual([m["nome"] for m in meses], [f"{n:02d}/2026" for n in range(1, 7)])
        self.assertEqual([m["concluido"] for m in meses], [10, 10, 0, 0, 0, 10])

    def test_virada_de_ano(self):
        self.concluido(criado_em=dia(2025, 11, 30))
        self.concluido(criado_em=dia(2026, 1, 1))
        self.assertEqual(self.meses(data_inicio="2025-01-01"), ["11/2025", "12/2025", "01/2026"])

    def test_sem_data_inicial_sao_doze_meses_inteiros(self):
        self.concluido(criado_em=dia(2025, 6, 30))
        self.concluido(criado_em=dia(2025, 7, 1))
        self.concluido(criado_em=dia(2026, 6, 10))
        self.assertEqual(self.meses(data_fim="2026-06-15")[0], "07/2025")
        self.assertEqual(len(self.meses(data_fim="2026-06-15")), 12)
        # Sem pedido no mês, ele aparece zerado: são sempre os doze do título.
        self.assertEqual([self.meses(data_fim="2025-06-30")[n] for n in (0, -1)], ["07/2024", "06/2025"])
        self.assertEqual(len(self.meses(data_fim="2025-06-30")), 12)
        self.assertEqual(self.meses(data_inicio="2025-01-01")[0], "06/2025")

    def test_data_no_limite_do_calendario(self):
        for fim in ("0001-01-01", "0001-12-31", "9999-12-31"):
            with self.subTest(fim):
                self.assertEqual(self.entrar(self.financeiro).get("/dashboard/", {"data_fim": fim}).status_code, 200)

    def test_so_conta_o_que_chegou_ao_financeiro(self):
        self.solicitacao()
        self.assertEqual(self.meses(), [])

    def test_titulos_dizem_o_que_o_grafico_conta(self):
        self.concluido()
        tela = self.entrar(self.financeiro).get("/dashboard/")
        self.assertContains(tela, "Por tipo de despesa (concluídos)", 2)
        self.assertContains(tela, "Valor total por tipo de despesa (concluídos)", 2)
        self.assertContains(tela, "Evolução mensal (12 últimos meses)", 2)
        tela = self.client.get("/dashboard/", {"status": "concluido", "data_inicio": "2020-01-01"})
        self.assertNotContains(tela, "(concluídos)")
        self.assertNotContains(tela, "(12 últimos meses)")


class ListasTest(Relatorios):
    GESTOR, FINANCEIRO = "/ultimos-reembolsos-gestor/", "/ultimos-reembolsos/"

    def lista(self, pessoa, url, **busca):
        return self.entrar(pessoa).get(url, busca).context["pedidos"]

    def test_recusado_pelo_financeiro_fica_em_rejeitados_para_o_gestor(self):
        ontem, hoje = timezone.now() - timedelta(days=1), timezone.now()
        do_financeiro = self.rejeitado(aprovado_em_gestor=ontem - timedelta(days=30), aprovado_em_gestor_admin=hoje)
        do_gestor = self.decidido(
            status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO, aprovado_em_gestor=ontem
        )
        rejeitados = self.lista(self.chefe, self.GESTOR, tabela_atual="rejeitados")
        self.assertEqual(rejeitados, [do_financeiro, do_gestor])
        self.assertEqual([r.data_da_lista for r in rejeitados], [hoje, ontem])
        self.assertEqual(self.lista(self.chefe, self.GESTOR), [])
        # O período vale para a data de quem recusou.
        desta_semana = f"{localtime(ontem - timedelta(days=5)):%Y-%m-%d}"
        self.assertEqual(
            self.lista(self.chefe, self.GESTOR, tabela_atual="rejeitados", data_inicio=desta_semana), rejeitados
        )
        self.assertEqual(self.lista(self.financeiro, self.FINANCEIRO, tabela_atual="rejeitados"), [do_financeiro])

    def test_pedido_antigo_sem_data_vai_para_o_fim(self):
        sem_data = self.rejeitado(aprovado_em_gestor_admin=None)
        com_data = self.rejeitado()
        self.assertEqual(
            self.lista(self.financeiro, self.FINANCEIRO, tabela_atual="rejeitados"), [com_data, sem_data]
        )
        self.assertEqual([s["pk"] for s in self.janela(status_type="rejeitados")["solicitacoes"]],
                         [com_data.pk, sem_data.pk])

    def test_filtra_quem_aguarda_o_financeiro(self):
        aguarda = self.decidido()
        pagar = self.decidido(status_gestor_admin=S.STATUS_APROVADO, status=S.STATUS_AGUARDANDO_PAGAMENTO)
        self.solicitacao()
        self.rejeitado()
        self.concluido(status_gestor_admin=S.STATUS_PENDENTE)  # pedido antigo, encerrado sem o financeiro
        for status, esperado in (("AGUARDANDO_GESTOR_ADMIN", aguarda), (S.STATUS_AGUARDANDO_PAGAMENTO, pagar)):
            with self.subTest(status):
                self.assertEqual(self.lista(self.financeiro, self.FINANCEIRO, status=status), [esperado])
                self.assertEqual(self.lista(self.chefe, self.GESTOR, status=status), [esperado])
                painel_ = self.entrar(self.financeiro).get("/dashboard/", {"status": status})
                self.assertEqual(painel_.context["count_em_processo"], 1)
                self.assertContains(painel_, "Aguarda financeiro")
                self.assertEqual([p["Pedido"] for p in self.linhas(self.planilha(status=status), "Pedidos")],
                                 [esperado.pk])

    def test_busca_por_nome_mostrado_e_por_codigo(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Fulana Beltrana")
        sol = self.solicitacao(cod_despesa="")
        sol.itens.update(cod_despesa="2.1.07")
        ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="X", cod_despesa="2.1.07", descricao="b", valor=1)
        self.solicitacao(user=self.colega, cod_despesa="")
        for busca in ("fulana", "BELTRANA", "2.1.07"):
            with self.subTest(busca):
                tela = self.entrar(self.chefe).get("/aprovar-reembolsos/", {"busca": busca})
                self.assertEqual(tela.context["solicitacoes"], [sol])
                self.assertEqual(tela.context["ids_aprovaveis"], [sol.pk])

    def test_numero_procura_o_pedido_e_o_codigo(self):
        do_item, do_pedido, outro = (self.solicitacao(cod_despesa=c) for c in ("", "2107", "21"))
        do_item.itens.update(cod_despesa="2107")
        achar = lambda busca: self.entrar(self.chefe).get("/aprovar-reembolsos/", {"busca": busca}).context  # noqa: E731
        self.assertEqual(set(achar("2107")["solicitacoes"]), {do_item, do_pedido})
        self.assertEqual(set(achar("2107")["ids_aprovaveis"]), {do_item.pk, do_pedido.pk})
        self.assertEqual(achar(str(outro.pk))["solicitacoes"], [outro])
        self.assertEqual(achar("9" * 30)["solicitacoes"], [])

    def test_gestor_nao_ve_correcao_ainda_nao_enviada(self):
        enviado = self.decidido(centro_custo="Do gestor")
        self.decidido(status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO, centro_custo="So no rascunho", valor_total=77)
        self.decidido(aprovado_por_gestor=self.outro_gestor, centro_custo="De outro gestor")
        for aba, esperados in (("em-processo", [enviado]), ("rejeitados", []), ("concluidos", [])):
            tela = self.entrar(self.chefe).get(self.GESTOR, {"tabela_atual": aba})
            self.assertEqual(tela.context["pedidos"], esperados)
            self.assertIn("Do gestor", tela.context["centros_custo"])
            for alheio in ("So no rascunho", "De outro gestor"):
                self.assertNotIn(alheio, tela.context["centros_custo"])
        do_financeiro = self.entrar(self.financeiro).get(self.FINANCEIRO).context["centros_custo"]
        self.assertIn("De outro gestor", do_financeiro)
        self.assertNotIn("So no rascunho", do_financeiro)

    def test_inicio_nao_faz_mais_consultas_com_mais_pedidos(self):
        def consultas():
            self.entrar(self.chefe)
            with CaptureQueriesContext(connection) as feitas:
                pendentes = self.client.get(reverse("intra:home")).context["para_assinar"]
            return len(pendentes), len(feitas)

        for user in (self.dono, self.colega):
            assinaturas.preparar(self.decidido(user=user, pago=True))
        consultas()  # a primeira do dia também confere os lembretes
        dois = consultas()
        for n in range(5):
            assinaturas.preparar(self.decidido(user=self.pessoa(f"p{n}"), pago=True))
        sete = consultas()
        self.assertEqual((dois[0], sete[0]), (2, 7))
        self.assertEqual(dois[1], sete[1])


class PlanilhaTest(Relatorios):
    def test_numeros_sao_os_dos_filtros_e_nao_os_que_a_tela_mandou(self):
        sol = self.concluido(valor_total=100)
        self.decidido(valor_total=40)
        resposta = self.exportar(XLSX, {"filtros": {"status": "concluido"}, "kpis": {"total_geral_valor": 999}})
        livro = load_workbook(BytesIO(resposta.content))
        resumo = self.linhas(livro, "Resumo")
        self.assertEqual([(r["Valor (R$)"], r["Quantidade"]) for r in resumo[:4]], [(100, 1), (100, 1), (0, 0), (0, 0)])
        self.assertIn("Filtro: Situação: Concluído", [r["Indicador"] for r in resumo])
        self.assertEqual([p["Pedido"] for p in self.linhas(livro, "Pedidos")], [sol.pk])

    def test_abas_dizem_o_recorte(self):
        self.concluido()
        self.assertEqual(self.planilha().sheetnames, [
            "Resumo", "Por área", "Por tipo (concluídos)", "Por mês (12 últimos meses)", "Pedidos", "Itens",
        ])
        filtrada = self.planilha(status="concluido", data_inicio="2020-01-01")
        self.assertEqual(filtrada.sheetnames[2:4], ["Por tipo", "Por mês"])

    def test_filtro_por_tipo_leva_so_os_itens_dele(self):
        sol = self.concluido(valor_total=40)
        ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="TAXI", descricao="corrida", valor=30)
        livro = self.planilha(tipo_despesa="TAXI")
        self.assertEqual([i["Descrição"] for i in self.linhas(livro, "Itens")], ["corrida"])
        self.assertEqual(self.linhas(livro, "Resumo")[0]["Valor (R$)"], 30)
        self.assertEqual(self.linhas(livro, "Pedidos")[0]["Valor (R$)"], 40)
        self.assertTrue(any("só os itens desse tipo" in (r["Indicador"] or "") for r in self.linhas(livro, "Resumo")))

    def test_texto_digitado_continua_texto(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="=1+1")
        sol = self.concluido(centro_custo="=HYPERLINK(1)")
        sol.itens.update(descricao="=SOMA(A1)\x0b\ufffe #N/A", tipo_despesa="=x")
        livro = self.planilha()
        self.assertEqual(self.linhas(livro, "Itens")[0]["Descrição"], "=SOMA(A1) #N/A")
        for aba in livro:
            for linha in aba.iter_rows():
                for celula in linha:
                    self.assertNotEqual(celula.data_type, "f", (aba.title, celula.coordinate))

    def test_nenhum_comeco_vira_formula(self):
        for comeco in ("=", "+", "-", "@", "\t=", "\n=", "\r="):
            with self.subTest(repr(comeco)):
                S.objects.all().delete()
                texto = comeco + "1+1"
                PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante=texto)
                self.concluido(centro_custo=texto).itens.update(descricao=texto, cod_despesa=texto, tipo_despesa=texto)
                livro = self.planilha()
                achados = 0
                for aba in livro:
                    for linha in aba.iter_rows():
                        for celula in linha:
                            if isinstance(celula.value, str) and celula.value.endswith("1+1"):
                                achados += 1
                                self.assertEqual(celula.data_type, "s", (aba.title, celula.coordinate))
                self.assertGreaterEqual(achados, 4)

    def test_valores_e_datas_tem_formato(self):
        self.concluido(valor_total="1234.56", criado_em=make_aware(datetime(2026, 3, 1, 23, 30)))
        self.concluido()
        ItemReembolso.objects.update(data_despesa=date(2026, 2, 28), km="12.50")
        livro = self.planilha()
        pedidos, itens = livro["Pedidos"], livro["Itens"]
        self.assertEqual(self.linhas(livro, "Pedidos")[1]["Pedido em"], datetime(2026, 3, 1, 23, 30))
        self.assertEqual(self.linhas(livro, "Itens")[1]["Data da despesa"], datetime(2026, 2, 28))
        for linha in (2, 3):
            self.assertEqual(pedidos.cell(linha, 5).number_format, '"R$" #,##0.00')
            self.assertEqual(pedidos.cell(linha, 8).number_format, "dd/mm/yyyy hh:mm")
            self.assertEqual(itens.cell(linha, 7).number_format, "dd/mm/yyyy")
            self.assertFalse(pedidos.cell(linha, 1).font.bold)
        self.assertTrue(pedidos.cell(1, 1).font.bold)
        self.assertEqual(len(pedidos.tables), 1)

    def test_sem_pedidos(self):
        livro = self.planilha()
        self.assertEqual(self.linhas(livro, "Pedidos"), [])
        self.assertEqual(self.linhas(livro, "Resumo")[0]["% dos pedidos"], 0)
        self.assertEqual(len(livro["Pedidos"].tables), 0)  # o Excel reclama de tabela sem linhas

    def test_consultas_nao_crescem_com_os_pedidos(self):
        self.concluido()
        self.planilha()

        def consultas():
            with CaptureQueriesContext(connection) as feitas:
                self.planilha()
            return len(feitas)

        uma = consultas()
        for n in range(5):
            self.concluido(user=self.pessoa(f"p{n}"))
        self.assertEqual(consultas(), uma)


def png(tamanho=(4, 3)):
    saida = BytesIO()
    Image.new("1" if tamanho[0] > 999 else "RGB", tamanho).save(saida, "PNG")
    return "data:image/png;base64," + base64.b64encode(saida.getvalue()).decode()


class ApresentacaoTest(Relatorios):
    def dados(self, **troca):
        grafico = {"title": "Por situação\x0b", "image_data_url": png()}
        return {"titulo_capa": "Título", "subtitulo_capa": "Desde 01/01/2026", "charts": [grafico], **troca}

    def test_capa_e_um_slide_por_grafico(self):
        resposta = self.exportar(PPTX, self.dados())
        slides = Presentation(BytesIO(resposta.content)).slides
        textos = [[f.text_frame.text for f in s.shapes if f.has_text_frame] for s in slides]
        self.assertEqual(textos, [["Título", "Desde 01/01/2026"], ["Por situação"]])
        self.assertIn(".pptx", resposta["Content-Disposition"])

    def test_grafico_cabe_no_slide(self):
        for tamanho in ((800, 300), (300, 300), (300, 900)):
            with self.subTest(tamanho):
                grafico = {"title": "x", "image_data_url": png(tamanho)}
                apresentacao = Presentation(BytesIO(self.exportar(PPTX, self.dados(charts=[grafico])).content))
                figura = apresentacao.slides[1].shapes[-1]
                self.assertLessEqual(figura.top + figura.height, apresentacao.slide_height)
                self.assertLessEqual(figura.left + figura.width, apresentacao.slide_width)
                self.assertAlmostEqual(figura.width / figura.height, tamanho[0] / tamanho[1], 2)

    def test_imagem_gigante_e_recusada(self):
        grafico = {"title": "x", "image_data_url": png((20000, 10000))}
        self.assertEqual(self.exportar(PPTX, self.dados(charts=[grafico])).status_code, 400)

    def test_capa_descreve_os_filtros_aplicados(self):
        self.entrar(self.financeiro)
        self.assertEqual(self.client.get("/dashboard/").context["tela"]["descricao"], "Todos os pedidos")
        tela = self.client.get("/dashboard/", {"status": "concluido", "id": "7"}).context["tela"]
        self.assertEqual(tela["descricao"], "Situação: Concluído | Pedido #7")

    def test_conteudo_estranho_e_recusado(self):
        sem_png = {"title": "x", "image_data_url": "data:image/svg+xml,<svg/>"}
        quebrada = {"title": "x", "image_data_url": "data:image/png;base64,AAAA"}
        for url, dados in (
            (PPTX, []), (PPTX, {}), (PPTX, None), (PPTX, self.dados(charts=[1])), (PPTX, self.dados(charts=[sem_png])),
            (PPTX, self.dados(charts=[quebrada])), (PPTX, self.dados(titulo_capa=5)),
            (XLSX, []), (XLSX, {}), (XLSX, {"filtros": 3}),
        ):
            with self.subTest(url=url, dados=str(dados)[:60]):
                self.assertEqual(self.exportar(url, dados).status_code, 400)
        resposta = self.client.post(XLSX, b"\xff{", content_type="application/json")
        self.assertEqual(resposta.status_code, 400)

    def test_formulario_no_lugar_do_conteudo_da_tela_e_recusado(self):
        self.concluido(pago_em=timezone.now(), centro_custo="Escola Aberta")
        navegador = Client(enforce_csrf_checks=True)
        navegador.force_login(self.financeiro)
        navegador.get("/dashboard/")
        confere = {"headers": {"X-CSRFToken": navegador.cookies["csrftoken"].value}}
        hoje = f"{localtime():%Y-%m-%d}"
        for url, dados in (
            (PPTX, self.dados()), (XLSX, {"filtros": {}}), ("/dashboard/contador/", {"inicio": hoje, "fim": hoje}),
            ("/dashboard/relatorio/", {"filtros": {"centro_custo": "Escola Aberta"}}),
        ):
            with self.subTest(url):
                self.assertEqual(navegador.post(url, {"filtros": "{}"}, **confere).status_code, 400)
                certa = navegador.post(url, json.dumps(dados), content_type="application/json", **confere)
                self.assertEqual(certa.status_code, 200, certa.content[:200])
                self.assertIn("attachment", certa["Content-Disposition"])

    def test_so_o_financeiro_exporta(self):
        for url, dados in ((PPTX, self.dados()), (XLSX, {"filtros": {}})):
            corpo = json.dumps(dados)
            for pessoa, codigo in ((self.dono, 403), (self.chefe, 403), (self.financeiro, 200)):
                with self.subTest(url=url, pessoa=pessoa.username):
                    resposta = self.entrar(pessoa).post(url, corpo, content_type="application/json")
                    self.assertEqual(resposta.status_code, codigo)
            self.assertEqual(self.client.get(url).status_code, 405)
            self.client.logout()
            self.assertEqual(self.client.post(url, corpo, content_type="application/json").status_code, 302)


class FolhaTest(Relatorios):
    def texto(self, sol):
        return "\n".join(p.extract_text() for p in PdfReader(BytesIO(gerar_folha(S.objects.get(pk=sol.pk)))).pages)

    def test_nome_comprido_nao_invade_a_assinatura_ao_lado(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(
            nome_solicitante="Maria Aparecida dos Santos Oliveira de Albuquerque"
        )
        sol, achados = self.decidido(), []
        pagina = PdfReader(BytesIO(gerar_folha(S.objects.get(pk=sol.pk)))).pages[-1]
        pagina.extract_text(visitor_text=lambda t, cm, tm, fonte, tamanho: achados.append((t.strip(), tm[4], tm[5])))
        comeco = next(a for a in achados if a[0].startswith("Assinatura — Maria"))
        gestor = next(a for a in achados if a[0].startswith("Assinatura — Chefe"))
        resto = next(a for a in achados if a[0].endswith("Albuquerque") and a[2] < 40 * mm)
        self.assertEqual(comeco[2], gestor[2])
        self.assertLess(resto[2], comeco[2])

    def test_letras_que_a_fonte_nao_tem(self):
        self.assertEqual(imprimivel("Táxi 🚕 até Łódź – “ç” €"), "Táxi ? até Lódz – “ç” €")
        self.assertEqual(imprimivel("Łukasz Đorđe"), "Lukasz Dorde")
        self.assertEqual(imprimivel("José ação ﬁm"), "José ação fim")
        self.assertEqual(imprimivel("李"), "?")
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Łukasz Đorđe")
        sol = self.decidido()
        sol.itens.update(descricao="Táxi 🚕 até Łódź")
        texto = self.texto(sol)
        self.assertIn("Táxi ? até Lódz", texto)
        self.assertIn("Nome: Lukasz Dorde", texto)
        self.assertNotIn("■", texto)
        S.objects.filter(pk=sol.pk).update(pago=True)
        sol = S.objects.get(pk=sol.pk)
        comprovante = PdfReader(BytesIO(assinaturas._comprovante(sol, assinaturas.preparar(sol))))
        self.assertIn("Aguardando a assinatura de Lukasz Dorde.", comprovante.pages[0].extract_text())


    def test_o_que_a_fonte_nao_tem_continua_dizendo_o_mesmo(self):
        for digitado, impresso in {
            "ana\u2011lima@example.test": "ana-lima@example.test", "\u221250": "-50",
            "1\u20442": "1/2", "2\u2153": "2 1/3", "\xb9\u2044\u2083": "1/3", "2\xbd": "2\xbd",
            "10\u2074": "10^4", "10\u207b\u2074": "10^-4", "10\xb9\u2074": "10^14", "10\u20745": "10^4 5", "m\xb2": "m\xb2",
            "H\u2082O": "H_2O", "\uff11\uff12": "12", "\u2460 \u3251": "\u2460 (21)",
            "\u226e": "?", "5\u03360": "5?0", "a\ue000b": "a?b",
            "\u2260 \u2265 \u2192 \u2713": "\u2260 \u2265 \u2192 \u2713",
            "Σωκρατης Παπας": "Σωκρατης Παπας", "Σωκράτης": "Σωκρατης",
            "a\xadb\u200bc\u2009d": "abc d", "": "", None: "",
        }.items():
            with self.subTest(ascii(digitado)):
                self.assertEqual(imprimivel(digitado), impresso)
                self.assertEqual(imprimivel(impresso), impresso)

    def test_nome_em_grego_no_pedido_e_nas_assinaturas(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Σωκρατης <b>& Cia")
        sol = S.objects.get(pk=self.decidido(pago=True).pk)
        comprovante = PdfReader(BytesIO(assinaturas._comprovante(sol, assinaturas.preparar(sol)))).pages[0]
        for texto in (self.texto(sol), comprovante.extract_text()):
            self.assertIn("Σωκρατης <b>& Cia", texto)

    def test_nome_do_anexo(self):
        for pagina in (comprovantes._paginas_das_imagens(base64.b64decode(png().partition(",")[2]), "Łódź.png"), comprovantes.aviso_em_pdf("Łódź.png", "x")):
            pagina = pagina if isinstance(pagina, bytes) else pagina.getvalue()
            self.assertIn("Anexo: Lódz.png", PdfReader(BytesIO(pagina)).pages[0].extract_text())

    def test_nome_comprido_cabe_no_bloco_do_deposito(self):
        nome = " ".join(["Associação"] * 14)
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante=nome, tipo_pessoa="PJ", cnpj="1")
        achados, escrever = [], Canvas.drawString

        def anotar(c, x, y, texto, *args, **kwargs):
            achados.append((texto, x, y))
            return escrever(c, x, y, texto, *args, **kwargs)

        with mock.patch.object(Canvas, "drawString", anotar):
            gerar_folha(S.objects.get(pk=self.decidido(pix_chave="chave").pk))  # relido: o cadastro mudou agora
        comeco = next(n for n, a in enumerate(achados) if a[0].startswith("Razão Social"))
        linhas = achados[comeco:comeco + 4]
        self.assertEqual([a[0].split()[0] for a in linhas], ["Razão", "Associação", "CNPJ:", "PIX:"])
        for (texto, x, y), (_, _, abaixo) in zip(linhas, linhas[1:]):
            self.assertLessEqual(x + stringWidth(texto, "Helvetica", 9), 190 * mm + 1, texto)
            self.assertAlmostEqual(y - abaixo, 5 * mm, 1)
        self.assertIn(nome, " ".join(self.texto(S.objects.first()).split()))


class LimpezaTest(Relatorios):
    def vencido(self):
        return self.concluido(concluido_em=timezone.now() - timedelta(days=366 * 6))

    def test_pedido_reaberto_durante_a_limpeza_fica(self):
        primeiro, segundo = self.vencido(), self.vencido()
        apagar = privacidade.apagar_pedido

        def reabrir_o_outro(sol, **opcoes):
            outro = segundo if sol.pk == primeiro.pk else primeiro
            S.objects.filter(pk=outro.pk).update(concluido=False, concluido_em=None)
            apagar(sol, **opcoes)

        with mock.patch.object(privacidade, "apagar_pedido", reabrir_o_outro):
            self.assertEqual(privacidade.limpar_vencidos()[0], 1)
        self.assertEqual(S.objects.filter(pk__in=[primeiro.pk, segundo.pk]).count(), 1)


@skipUnlessDBFeature("has_select_for_update")
class LimpezaAoMesmoTempoTest(TransactionTestCase):
    setUp = BaseReembolso.setUp
    pessoa, solicitacao = BaseReembolso.pessoa, BaseReembolso.solicitacao

    def test_espera_quem_esta_reabrindo(self):
        sol = self.solicitacao(
            status_gestor=S.STATUS_APROVADO, pago=True, concluido=True, status=S.STATUS_CONCLUIDO,
            concluido_em=timezone.now() - timedelta(days=366 * 6),
        )
        travou, resultado = Event(), []

        def limpar():
            travou.wait(10)
            try:
                resultado.append(privacidade.limpar_vencidos()[0])
            finally:
                connection.close()

        linha = Thread(target=limpar)
        linha.start()
        with transaction.atomic():
            S.objects.select_for_update().get(pk=sol.pk)
            travou.set()
            linha.join(1.5)
            self.assertTrue(linha.is_alive())
            S.objects.filter(pk=sol.pk).update(concluido=False, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        linha.join(10)
        self.assertEqual(resultado, [0])
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())


@override_settings(DEMO=True)
class DemonstracaoTest(TestCase):
    def test_despesa_nao_e_depois_do_pedido(self):
        de_noite = make_aware(datetime(2026, 6, 10, 22)).astimezone(dt_timezone.utc)  # já é dia 11 no servidor
        with mock.patch.dict("os.environ", {"DEMO_SENHA": "senha-de-teste-9"}), \
                mock.patch.object(timezone, "now", return_value=de_noite):
            call_command("semear_demo", stdout=StringIO())
        for item in ItemReembolso.objects.select_related("solicitacao"):
            self.assertEqual(item.data_despesa, localtime(item.solicitacao.criado_em).date())

    def test_tipos_e_datas_conferem(self):
        with mock.patch.dict("os.environ", {"DEMO_SENHA": "senha-de-teste-9"}):
            call_command("semear_demo", stdout=StringIO())
        dados = painel.calcular(Filtros(status="", data_inicio="2020-01-01"))
        self.assertEqual({t["tipo"] for t in dados["tipos"]}, {"Refeição", "Outros", "Locomoção", "Hospedagem"})
        for sol in S.objects.filter(concluido=True):
            self.assertEqual(
                set(HistoricoReembolso.objects.filter(solicitacao=sol).values_list("criado_em", flat=True)),
                {sol.criado_em},
            )
            self.assertEqual([d.criado_em for d in sol.documentos_assinatura.all()], [sol.criado_em])
