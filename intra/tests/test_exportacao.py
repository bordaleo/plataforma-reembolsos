"""Exportação na saída do cliente: abre sem o sistema, não esquece tabela e não leva segredo."""
import tempfile
from datetime import date
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import TransactionTestCase, override_settings
from openpyxl import load_workbook
from pypdf import PdfReader

from intra import assinaturas, copia, exportacao, segundo_fator
from intra.models import Configuracao, PoliticaReembolso, SegundoFator

from .base import PDF, SENHA, BaseReembolso
from .test_assinatura import BaseAssinatura


class ExportacaoTest(TransactionTestCase):  # o comando abre a própria transação
    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada
    entrar, versoes = BaseReembolso.entrar, BaseReembolso.versoes
    pagar, assinar, url = BaseAssinatura.pagar, BaseAssinatura.assinar, BaseAssinatura.url

    def setUp(self):
        BaseReembolso.setUp(self)
        self.lugar = tempfile.TemporaryDirectory()
        self.addCleanup(self.lugar.cleanup)
        self.pasta = Path(self.lugar.name) / "empresa"

    def exportar(self, *opcoes):
        call_command("exportar_dados", str(self.pasta), *opcoes, stdout=(saida := StringIO()), stderr=saida)
        return saida.getvalue()

    def aba(self, nome):
        livro = load_workbook(self.pasta / "dados.xlsx")
        titulos, *linhas = livro[nome].values
        return [dict(zip(titulos, linha)) for linha in linhas]

    def com_recibo(self, nome="Nota Fiscal nº 1.pdf"):
        sol = self.solicitacao(valor_total=12.5, pix_chave="chave-pix-da-ana", pix_cpf="529.982.247-25")
        item = sol.itens.get()
        item.descricao, item.data_despesa = "=1+1", date(2026, 3, 2)
        item.save()
        item.anexo.save(nome, ContentFile(PDF))
        return sol

    def test_planilha_e_arquivos_abrem_sem_o_sistema(self):
        sol = self.com_recibo()
        texto = self.exportar()
        self.assertIn("Exportado e conferido", texto)
        pedido, = self.aba("Solicitações de reembolso")
        self.assertEqual((pedido["Número"], pedido["Valor total"], pedido["User"]), (sol.pk, 12.5, "dono@example.test"))
        self.assertEqual((pedido["Chave pix"], pedido["Cpf/cnpj (pix)"]), ("chave-pix-da-ana", "529.982.247-25"))
        item, = self.aba("Itens de reembolso")
        self.assertEqual((item["Descricao"], item["Data da despesa"].date(), item["Solicitacao"]), ("=1+1", date(2026, 3, 2), sol.pk))
        self.assertEqual((self.pasta / item["Anexo"]).read_bytes(), PDF)  # aberto, e não cifrado
        self.assertIn("Solicitações de reembolso: 1", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))
        self.assertFalse(self.pasta.with_name("empresa.parcial").exists())
        self.assertEqual(load_workbook(self.pasta / "dados.xlsx")["Itens de reembolso"].cell(2, 6).data_type, "s")

    def test_documento_original_e_assinado(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.exportar()
        original = assinaturas.ler_documento(assinaturas.documento_atual(sol))
        guardado, = (self.pasta / "documentos").glob("*original*")
        self.assertEqual(guardado.read_bytes(), original)
        assinado = PdfReader(self.pasta / f"documentos/pedido-{sol.pk}-assinado.pdf")
        self.assertIn("Comprovante de assinaturas", assinado.pages[-1].extract_text())

    def test_nenhuma_tabela_ou_campo_fica_de_fora_sem_querer(self):
        self.exportar()
        livro = load_workbook(self.pasta / "dados.xlsx")
        self.assertEqual(
            set(copia._modelos()) - set(exportacao.tabelas()) - set(exportacao.NAO_SAEM),
            {m for m in copia._modelos() if m._meta.auto_created},
        )
        for modelo, aba in zip(exportacao.tabelas(), livro.worksheets, strict=True):
            fora = sum(m is modelo for m, _ in exportacao.CAMPOS_FORA)
            with self.subTest(aba.title):
                self.assertEqual(aba.max_column, len(modelo._meta.local_concrete_fields) - fora)

    def test_nao_leva_senha_nem_codigo_do_celular(self):
        segredo = segundo_fator.novo_segredo()
        SegundoFator.objects.create(user=self.dono, segredo=segredo)
        self.exportar()
        tudo = str([[list(linha) for linha in aba.values] for aba in load_workbook(self.pasta / "dados.xlsx")])
        for proibido in (segredo, self.dono.password, SENHA):
            self.assertNotIn(proibido, tudo)

    def test_marca_e_politica_saem_como_arquivo(self):
        Configuracao.objects.create(nome="Acme", logo=b"\x89PNG logo")
        PoliticaReembolso.objects.create(arquivo=PDF, nome_arquivo="p.pdf", paginas=1)
        self.exportar()
        self.assertEqual((self.pasta / "empresa/configuracao-logo.png").read_bytes(), b"\x89PNG logo")
        self.assertEqual((self.pasta / "empresa/politicareembolso-arquivo.pdf").read_bytes(), PDF)

    def test_arquivo_perdido_e_dito_e_o_resto_sai(self):
        perdido, bom = self.com_recibo(), self.com_recibo()
        anexo = perdido.itens.get().anexo
        anexo.storage.delete(anexo.name)
        with self.assertRaisesMessage(CommandError, "1 arquivo(s) não foram achados"):
            self.exportar()
        self.assertIn(f"pedido {perdido.pk}", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))
        self.assertEqual([i["Anexo"] == "não abriu" for i in self.aba("Itens de reembolso")], [True, False])
        self.assertTrue(list((self.pasta / f"comprovantes/pedido-{bom.pk}").iterdir()))

    def test_docusign_fora_desiste_e_lista_todos(self):
        for numero in range(5):
            self.solicitacao(envelope_id_docusign=f"env-{numero}")
        with patch.object(exportacao.docusign_integration, "baixar_pdf_assinado", side_effect=OSError) as baixar, \
                self.assertRaisesMessage(CommandError, "5 arquivo(s)"):
            self.exportar()
        self.assertEqual(baixar.call_count, exportacao.FALHAS_SEGUIDAS)

    def test_docusign_que_responde_entra(self):
        sol = self.solicitacao(envelope_id_docusign="env")
        with patch.object(exportacao.docusign_integration, "baixar_pdf_assinado", return_value=PDF):
            self.exportar()
        self.assertEqual((self.pasta / f"documentos/pedido-{sol.pk}-docusign.pdf").read_bytes(), PDF)

    def test_pasta_errada_e_recusada(self):
        self.exportar()
        for pasta, motivo in (
            (self.pasta, "já existe"), ("relativa", "caminho inteiro"), (self.pasta / "a" / "b", "não existe"),
            (Path(settings.BASE_DIR) / "saida", "dentro do sistema"),
        ):
            with self.subTest(motivo), self.assertRaisesMessage(CommandError, motivo):
                call_command("exportar_dados", str(pasta))

    def test_chave_errada_nao_sai_incompleta(self):
        self.com_recibo()
        with override_settings(DADOS_CHAVES_SECRETAS=["outra chave, sem valor, so do teste 123"]), \
                self.assertRaisesMessage(CommandError, "DADOS_CHAVE não abre"):
            self.exportar()
        self.assertFalse(self.pasta.exists())

    def test_nome_de_arquivo_estranho(self):
        for nome, esperado in (("../../x.pdf", "x.pdf"), ("a b:c?.PDF", "a_b_c.pdf"), ("nota" * 50 + ".jpeg", "nota" * 15 + ".jpeg"), ("...", "")):
            with self.subTest(nome):
                self.assertEqual(exportacao._nome(nome), esperado)
