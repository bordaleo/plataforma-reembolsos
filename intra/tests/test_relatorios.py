"""Dashboard, listas, exportações e folha do pedido contam a mesma história."""
import base64
import json
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
from threading import Event, Thread
from unittest import mock

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localtime, make_aware
from openpyxl import load_workbook
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
from reportlab.lib.units import mm

from intra import assinaturas, painel, privacidade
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
        for url in ("/dashboard/", "/ultimos-reembolsos/"):
            with self.subTest(url):
                opcoes = self.entrar(self.financeiro).get(url).context["centros_custo"]
                self.assertIn("Ainda sem pedido", opcoes)
                self.assertEqual([o for o in opcoes if o in ("Escola Aberta", "Projeto encerrado", "")],
                                 ["Escola Aberta", "Projeto encerrado"])
        tela = self.client.get("/dashboard/", {"centro_custo": "Projeto encerrado"})
        self.assertContains(tela, "<option selected>Projeto encerrado</option>", html=True)
        self.assertEqual(tela.context["total_geral_count"], 1)
        self.assertEqual(self.linhas(self.planilha(centro_custo="Projeto encerrado"), "Pedidos")[0]["Pedido"], antigo.pk)

    def test_area_sem_nome_e_total_exato(self):
        self.concluido(centro_custo="", valor_total="0.10")
        self.decidido(centro_custo="", valor_total="0.20")
        area = painel.calcular(Filtros())["areas"][0]
        self.assertEqual((area["centro_label"], area["total_geral"]), ("Sem centro de custo", 0.3))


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
        self.assertEqual(self.meses(data_fim="2025-06-30"), ["06/2025"])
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

    def test_inicio_nao_faz_mais_consultas_com_mais_pedidos(self):
        def consultas():
            self.entrar(self.chefe)
            with CaptureQueriesContext(connection) as feitas:
                pendentes = self.client.get(reverse("intra:home")).context["para_assinar"]
            return len(pendentes), len(feitas)

        for user in (self.dono, self.colega):
            assinaturas.preparar(self.decidido(user=user, pago=True))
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


def png():
    saida = BytesIO()
    Image.new("RGB", (4, 3)).save(saida, "PNG")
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
        self.assertEqual(imprimivel("Táxi 🚕 até Łódź – “ç” €"), "Táxi  até Lódz – “ç” €")
        self.assertEqual(imprimivel("Łukasz Đorđe"), "Lukasz Dorde")
        self.assertEqual(imprimivel("José ação ﬁm"), "José ação fim")
        self.assertEqual(imprimivel("李"), "?")
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Łukasz Đorđe")
        sol = self.decidido()
        sol.itens.update(descricao="Táxi 🚕 até Łódź")
        texto = self.texto(sol)
        self.assertIn("Táxi até Lódz", texto)
        self.assertIn("Nome: Lukasz Dorde", texto)
        self.assertNotIn("■", texto)
        S.objects.filter(pk=sol.pk).update(pago=True)
        sol = S.objects.get(pk=sol.pk)
        comprovante = PdfReader(BytesIO(assinaturas._comprovante(sol, assinaturas.preparar(sol))))
        self.assertIn("Aguardando a assinatura de Lukasz Dorde.", comprovante.pages[0].extract_text())


class LimpezaTest(Relatorios):
    def vencido(self):
        return self.concluido(concluido_em=timezone.now() - timedelta(days=366 * 6))

    def test_pedido_reaberto_durante_a_limpeza_fica(self):
        primeiro, segundo = self.vencido(), self.vencido()
        apagar = privacidade.apagar_pedido

        def reabrir_o_outro(sol):
            outro = segundo if sol.pk == primeiro.pk else primeiro
            S.objects.filter(pk=outro.pk).update(concluido=False, concluido_em=None)
            apagar(sol)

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
