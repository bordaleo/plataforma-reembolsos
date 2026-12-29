"""Relatório de um projeto: a soma é a do dashboard e nenhum comprovante fica de fora."""
import json
import time
from io import BytesIO
from unittest import mock

from django.core.files.base import ContentFile
from django.urls import reverse
from PIL import Image
from pypdf import PdfReader

from intra import comprovantes, painel, relatorio_projeto
from intra.filtros import Filtros
from intra.models import CentroCusto, ItemReembolso, TipoDespesa
from intra.textos import moeda

from .base import S, pdf
from .test_relatorios import Relatorios, dia

URL = "/dashboard/relatorio/"
PROJETO = "Escola Aberta"


def foto():
    saida = BytesIO()
    Image.new("RGB", (60, 40), "navy").save(saida, "JPEG")
    return saida.getvalue()


class RelatorioDoProjetoTest(Relatorios):
    def com_notas(self, *paginas, pedido=None, **campos):
        """Um pedido do projeto com um item por comprovante, cada um com tantas páginas."""
        sol = pedido or self.concluido(centro_custo=PROJETO, **campos)
        sol.itens.all().delete()
        for numero, quantas in enumerate(paginas, 1):
            item = ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="TAXI", cod_despesa="2.1", descricao=f"corrida {numero}", valor=5)
            if quantas:
                item.anexo.save(f"n{numero}.pdf", ContentFile(pdf(quantas)))
        return sol

    def pedir(self, status=200, **dados):
        dados.setdefault("filtros", {"centro_custo": PROJETO})
        resposta = self.exportar(URL, dados)
        self.assertEqual(resposta.status_code, status, resposta.content[:200])
        return resposta

    def todas(self, **filtros):
        """As partes, pedidas como a tela pede."""
        partes, de, retrato = [], 0, ""
        while True:
            resposta = self.pedir(filtros={"centro_custo": PROJETO, **filtros}, parte=len(partes) + 1, de=de, retrato=retrato)
            partes.append(PdfReader(BytesIO(resposta.content)))
            if not resposta["X-Proximo"]:
                return partes
            self.assertGreater(int(resposta["X-Proximo"]), de)
            de, retrato = int(resposta["X-Proximo"]), resposta["X-Retrato"]

    def texto(self, leitor):
        return " ".join(" ".join(p.extract_text() for p in leitor.pages).split())

    def notas(self, leitor):
        """As páginas dos comprovantes de teste medem 100 por 100."""
        return sum(p.mediabox.width == 100 for p in leitor.pages)

    def test_soma_igual_a_do_dashboard_em_cada_filtro(self):
        self.concluido(centro_custo=PROJETO, valor_total=1234.5, criado_em=dia(2026, 3))
        self.decidido(centro_custo=PROJETO, valor_total=70)
        self.rejeitado(centro_custo=PROJETO, valor_total=33)
        self.solicitacao(centro_custo=PROJETO, valor_total=999)  # espera o gestor
        self.solicitacao(centro_custo=PROJETO, valor_total=888, status=S.STATUS_RASCUNHO)
        self.concluido(centro_custo="Outro", valor_total=777)
        com_tipo = self.concluido(centro_custo=PROJETO, valor_total=40)
        ItemReembolso.objects.create(solicitacao=com_tipo, tipo_despesa="TAXI", descricao="t", valor=15)
        for filtros in ({}, {"status": "concluido"}, {"status": S.STATUS_REJEITADO}, {"status": "em_processo"}, {"tipo_despesa": "TAXI"},
                        {"data_inicio": "2026-04-01"}, {"data_fim": "2026-03-31"}):
            with self.subTest(filtros):
                leitor, = self.todas(**filtros)
                texto, numeros = self.texto(leitor), painel.calcular(Filtros.de({"centro_custo": PROJETO, **filtros}))["numeros"]
                for nome, chave in (("Concluídos", "concluido"), ("Em processo", "em_processo"), ("Rejeitados", "rejeitado")):
                    self.assertIn(f"{nome} {numeros[f'count_{chave}']} {moeda(numeros[f'total_{chave}'])}", texto)
                self.assertIn(f"Total {numeros['total_geral_count']} {moeda(numeros['total_geral_valor'])}", texto)
                for alheio in (999, 888, 777):
                    self.assertNotIn(moeda(alheio), texto)

    def test_resumo_por_codigo_e_por_tipo(self):
        TipoDespesa.objects.update_or_create(codigo="TAXI", defaults={"nome": "Táxi"})
        CentroCusto.objects.create(PROGRAMA="Outro", CODIGO="2.1", DESCRICAO="Alimentação")  # o mesmo código em outro projeto
        CentroCusto.objects.create(PROGRAMA=PROJETO, CODIGO="2.1 ", DESCRICAO="Transporte")
        self.com_notas(0, 0, valor_total=10, pago_em=dia(2026, 4))
        self.com_notas(0, pedido=self.decidido(centro_custo=PROJETO, valor_total=5))
        texto = self.texto(self.todas()[0])
        self.assertIn("2.1 - Transporte R$ 10,00 R$ 5,00 R$ 0,00 R$ 15,00", texto)
        self.assertIn("Táxi R$ 10,00 R$ 5,00 R$ 0,00 R$ 15,00", texto)
        self.assertNotIn("Diferença", texto)
        self.assertIn("Pago em 10/04/2026.", texto)

    def test_maior_gasto_vem_primeiro_no_resumo(self):
        for codigo, valor in (("1.1", 5), ("9.9", 50)):
            sol = self.concluido(centro_custo=PROJETO, valor_total=valor)
            sol.itens.all().delete()
            ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="TAXI", cod_despesa=codigo, descricao="d", valor=valor)
        texto = self.texto(self.todas()[0])
        self.assertLess(texto.index("9.9 R$ 50,00"), texto.index("1.1 R$ 5,00"))

    def test_total_diferente_dos_itens_e_avisado(self):
        mais, menos = self.com_notas(0, valor_total=12), self.com_notas(0, valor_total=-2)  # as diferenças se anulam
        self.assertIn(f"Diferença: pedido {mais.pk}, R$ 7,00; pedido {menos.pk}, ", self.texto(self.todas()[0]))

    def test_cada_comprovante_vem_depois_da_folha_do_pedido(self):
        um, dois = self.com_notas(2, 0, 1), self.com_notas(3)
        leitor, = self.todas()
        de_que = ["nota" if p.mediabox.width == 100 else p.extract_text().split("\n")[1] for p in leitor.pages]
        self.assertEqual(de_que[1:], [f"Pedido {um.pk}", "nota", "nota", "nota", f"Pedido {dois.pk}", "nota", "nota", "nota"])
        folha = " ".join(leitor.pages[1].extract_text().split())
        for trecho in ("corrida 1 2 páginas", "corrida 2 sem comprovante", "corrida 3 1 página", "Dono"):
            self.assertIn(trecho, folha)
        marcadores = leitor.outline
        self.assertEqual([m.title for m in marcadores if not isinstance(m, list)], [f"Pedido {p.pk} - Dono" for p in (um, dois)])

    def test_foto_diz_de_que_item_e(self):
        sol = self.com_notas(0)
        sol.itens.get().anexo.save("recibo.jpg", ContentFile(foto()))
        self.assertIn(f"pedido {sol.pk}, item 1 -", self.texto(self.todas()[0]))

    def test_comprovante_que_nao_abre_vira_aviso_e_e_contado(self):
        sol = self.com_notas(1, 1, 1)
        primeiro, segundo, _ = sol.itens.all()
        primeiro.anexo.storage.delete(primeiro.anexo.name)
        segundo.anexo.save("ruim.pdf", ContentFile(b"%PDF-1.4 cortado"))
        with self.assertLogs("intra.relatorio_projeto", "ERROR"):
            resposta = self.pedir()
        self.assertEqual(resposta["X-Sem-Abrir"], "2")
        leitor = PdfReader(BytesIO(resposta.content))
        self.assertEqual(self.notas(leitor), 1)
        self.assertEqual(self.texto(leitor).count("Este comprovante não aparece aqui"), 2)

    def test_em_partes_nada_some_nem_se_repete(self):
        self.com_notas(1, 2, 1)
        self.concluido(centro_custo=PROJETO)  # sem comprovante
        self.com_notas(3, 1)
        inteiro = self.notas(self.todas()[0])
        self.assertEqual(inteiro, 8)
        for limite, valor, esperado in (
            ("SEGUNDOS_POR_PARTE", -1, [1, 2, 1, 0, 3, 1]),
            ("BYTES_POR_PARTE", 0, [1, 2, 1, 3, 1]), ("PAGINAS_POR_PARTE", 0, [1, 2, 1, 3, 1]),  # o pedido sem nota não pesa
        ):
            with self.subTest(limite), mock.patch.object(relatorio_projeto, limite, valor):
                partes = self.todas()
                self.assertEqual([self.notas(p) for p in partes], esperado)
                textos = [self.texto(p) for p in partes]
                self.assertEqual(["Por situação" in t for t in textos], [True] + [False] * (len(partes) - 1))
                self.assertIn("Continua na parte 2, a partir do pedido", textos[0])
                self.assertIn("corrida 2 em outra parte", textos[0])
                self.assertNotIn("Continua na parte", textos[-1])

    def test_pedido_que_muda_no_meio_para_o_relatorio(self):
        sol = self.com_notas(1, 1)
        with mock.patch.object(relatorio_projeto, "SEGUNDOS_POR_PARTE", -1):
            primeira = self.pedir()
            seguinte = {"parte": 2, "de": int(primeira["X-Proximo"]), "retrato": primeira["X-Retrato"]}
            self.pedir(**seguinte)
            for mudar in (
                lambda: sol.itens.filter(descricao="corrida 2").update(valor=6),
                lambda: S.objects.filter(pk=sol.pk).update(status_gestor_admin=S.STATUS_REJEITADO, concluido=False, status=S.STATUS_REJEITADO),
                lambda: self.com_notas(1),
            ):
                mudar()
                self.assertIn("mudaram", self.pedir(409, **seguinte).json()["erro"])
                seguinte["retrato"] = self.pedir()["X-Retrato"]

    def test_pedido_que_muda_durante_a_unica_parte_para_o_relatorio(self):
        sol, abrir = self.com_notas(1, 1), relatorio_projeto._comprovante

        def mudando(*args):
            sol.itens.filter(descricao="corrida 2").delete()
            return abrir(*args)

        with mock.patch.object(relatorio_projeto, "_comprovante", side_effect=mudando):
            self.assertIn("mudaram", self.pedir(409).json()["erro"])

    def test_sem_tempo_o_comprovante_vai_para_a_proxima_parte(self):
        self.com_notas(1, 2, 3)
        abrir, contas = comprovantes.em_pdf, []

        def lento(conteudo, nome, conta):
            contas.append(conta)
            if contas.count(conta) > 1:
                conta.demorou = True
                raise comprovantes.Demorou("demorou")
            return abrir(conteudo, nome, conta)

        with mock.patch.object(comprovantes, "em_pdf", side_effect=lento):
            self.assertEqual([self.notas(parte) for parte in self.todas()], [1, 2, 3])

    def test_o_tempo_do_resumo_sai_do_tempo_dos_comprovantes(self):
        self.com_notas(1, 1)
        antes, resumir, momentos = time.monotonic(), relatorio_projeto._resumo, []

        def resumindo(*args):
            momentos.append(time.monotonic())
            return resumir(*args)

        with mock.patch.object(relatorio_projeto, "_resumo", side_effect=resumindo), \
                mock.patch.object(comprovantes, "conta_do_documento", wraps=comprovantes.conta_do_documento) as conta:
            self.assertEqual(self.notas(self.todas()[0]), 2)
        (comeco,), _ = conta.call_args
        self.assertTrue(antes <= comeco <= momentos[0], (antes, comeco, momentos))

    def test_sem_projeto_ou_sem_pedido_explica(self):
        self.assertIn("Escolha um projeto", self.pedir(409, filtros={}).json()["erro"])
        self.assertIn("Nenhum pedido", self.pedir(409, filtros={"centro_custo": "Não existe"}).json()["erro"])

    def test_nao_leva_dados_de_pagamento(self):
        self.com_notas(1, pix_cpf="123.456.789-09")
        texto = self.texto(self.todas()[0])
        for dado in ("PIX-SECRETA", "123.456.789-09"):
            self.assertNotIn(dado, texto)

    def test_texto_estranho_nao_derruba(self):
        projeto = "A & B <b>x</b>"
        sol = self.concluido(centro_custo=projeto)
        sol.itens.update(descricao="<i>nota</i> & " + "x" * 9000)
        resposta = self.pedir(filtros={"centro_custo": projeto})
        texto = self.texto(PdfReader(BytesIO(resposta.content)))
        self.assertIn("A & B <b>x</b>", texto)
        self.assertIn("<i>nota</i> &", texto)
        self.assertEqual(resposta["Content-Disposition"], 'attachment; filename="relatorio_a-b-bxb.pdf"')

    def test_so_o_financeiro(self):
        self.com_notas(1)
        dados = json.dumps({"filtros": {"centro_custo": PROJETO}})
        for quem in (self.dono, self.chefe, self.colega):
            with self.subTest(quem.username):
                resposta = self.entrar(quem).post(URL, dados, content_type="application/json")
                self.assertEqual(resposta.status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.post(URL, dados, content_type="application/json").status_code, 302)

    def test_pedido_torto_e_recusado(self):
        self.com_notas(1)
        for dados in ({"de": "x"}, {"parte": [1]}, {"filtros": 3}, {"de": {"a": 1}}, {"de": float("inf")}, {"de": 1.5}):
            with self.subTest(dados):
                self.pedir(400, **dados)
        self.assertEqual(self.client.post(URL, "[" * 200_000, content_type="application/json").status_code, 400)
        for de in (-1, 99):
            self.pedir(409, de=de)

    def test_a_tela_oferece_o_relatorio(self):
        self.com_notas(1)
        tela = self.entrar(self.financeiro).get("/dashboard/", {"centro_custo": PROJETO})
        self.assertContains(tela, "btn-abrir-relatorio")
        self.assertContains(tela, "Período: qualquer data")
        filtrada = self.client.get("/dashboard/", {"data_inicio": "2026-03-01", "data_fim": "2026-03-31"})
        self.assertContains(filtrada, "Período: desde 01/03/2026, até 31/03/2026")
        self.assertEqual(tela.context["tela"]["urlRelatorio"], reverse("intra:dashboard_relatorio"))
