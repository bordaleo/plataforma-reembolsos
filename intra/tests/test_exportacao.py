"""Exportação na saída do cliente: abre sem o sistema, não esquece tabela e não leva segredo."""
import tempfile
from datetime import date
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.db.models import TextField, Value
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from pypdf import PdfReader

from intra import assinaturas, copia, exportacao, privacidade, protecao, segundo_fator
from intra.models import Configuracao, ItemReembolso, PerfilSolicitante, PoliticaReembolso, SegundoFator, SolicitacaoReembolso

from .base import PDF, SENHA, BaseReembolso
from .test_assinatura import BaseAssinatura


class ExportacaoTest(TransactionTestCase):  # o comando abre a própria transação
    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada
    entrar, versoes = BaseReembolso.entrar, BaseReembolso.versoes
    pagar, assinar, url = BaseAssinatura.pagar, BaseAssinatura.assinar, BaseAssinatura.url

    def setUp(self):
        BaseReembolso.setUp(self)
        self.lugar = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # no Windows, a planilha parada fica aberta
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
        with assinaturas.ler_documento(assinaturas.documento_atual(sol)) as arquivo:
            original = arquivo.read()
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
                contas = sum(c.related_model is exportacao.User for c in modelo._meta.local_concrete_fields)
                self.assertEqual(aba.max_column, len(modelo._meta.local_concrete_fields) - fora + contas)

    def test_nao_leva_senha_nem_codigo_do_celular(self):
        segredo = segundo_fator.novo_segredo()
        SegundoFator.objects.create(user=self.dono, segredo=segredo)
        self.exportar()
        tudo = str([[list(linha) for linha in aba.values] for aba in load_workbook(self.pasta / "dados.xlsx")])
        for proibido in (segredo, self.dono.password, SENHA):
            self.assertNotIn(proibido, tudo)

    def test_marca_e_politica_saem_como_arquivo(self):
        Configuracao.objects.create(nome="Acme", logo=b"\x89PNG logo")
        PoliticaReembolso.objects.create(pk=1, arquivo=PDF, nome_arquivo="p.pdf", paginas=1)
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

    def test_arquivo_lido_e_fechado_mesmo_se_a_gravacao_falha(self):
        saida = exportacao._Pasta(Path(self.lugar.name))
        certo, sem_lugar = BytesIO(PDF), BytesIO(PDF)
        self.assertTrue(saida.gravar("a.pdf", lambda: certo, "a"))
        self.assertEqual((saida.raiz / "a.pdf").read_bytes(), PDF)
        with patch.object(exportacao.shutil, "copyfileobj", side_effect=OSError(28, "disco cheio")), self.assertRaises(OSError):
            saida.gravar("b.pdf", lambda: sem_lugar, "b")
        self.assertEqual([certo.closed, sem_lugar.closed], [True, True])

    def test_docusign_fora_desiste_e_lista_todos(self):
        for numero in range(5):
            self.solicitacao(envelope_id_docusign=f"env-{numero}")
        with patch.object(exportacao.docusign_integration, "baixar_pdf_assinado", side_effect=OSError) as baixar, \
                self.assertRaisesMessage(CommandError, "5 arquivo(s)"):
            self.exportar()
        self.assertEqual(baixar.call_count, exportacao.FALHAS_SEGUIDAS)

    def test_quem_e_quem_com_contas_excluidas_ou_email_repetido(self):
        for user, nome in ((self.dono, "Ana Lima"), (self.colega, "Beto Reis")):
            self.solicitacao(user=user, pago=True, concluido=True, pago_em=timezone.now())
            PerfilSolicitante.objects.filter(user=user).update(nome_solicitante=nome)
            privacidade.excluir(user, self.financeiro)
        exportacao.User.objects.filter(pk__in=[self.chefe.pk, self.financeiro.pk]).update(email="mesmo@example.test")
        for user in (self.chefe, self.financeiro):
            self.solicitacao(user=user)
        self.exportar()
        self.assertEqual([(p["User"], p["User - número da conta"]) for p in self.aba("Solicitações de reembolso")], [
            ("Ana Lima (conta excluída)", self.dono.pk), ("Beto Reis (conta excluída)", self.colega.pk),
            ("mesmo@example.test", self.chefe.pk), ("mesmo@example.test", self.financeiro.pk),
        ])

    def test_registro_do_painel_diz_o_tipo(self):
        LogEntry.objects.log_actions(self.financeiro.pk, [self.solicitacao()], 3, single_object=True)
        self.exportar()
        self.assertEqual(self.aba("Entradas de log")[0]["Tipo de conteúdo"], SolicitacaoReembolso._meta.verbose_name)

    def test_o_que_o_openpyxl_guarda_no_meio_fica_na_pasta(self):
        lugares, salvar = [], exportacao.Workbook.save

        def ver(livro, destino):
            lugares.append(tempfile.gettempdir())
            salvar(livro, destino)

        antes = tempfile.gettempdir()
        with patch.object(exportacao.Workbook, "save", ver):
            self.exportar()
        self.assertEqual((lugares, tempfile.gettempdir()), ([str(self.pasta.resolve()) + ".parcial"], antes))
        self.assertEqual({p.name for p in self.pasta.iterdir()}, {"dados.xlsx", "LEIA-ME.txt"})

    def test_envelope_que_nao_existe_nao_impede_os_outros(self):
        for numero in range(5):
            self.solicitacao(envelope_id_docusign=f"env-{numero}")

        def baixar(envelope):
            if envelope != "env-4":
                raise exportacao.docusign_integration.EnvelopeRecusado
            return PDF

        with patch.object(exportacao.docusign_integration, "baixar_pdf_assinado", side_effect=baixar), \
                self.assertRaisesMessage(CommandError, "4 arquivo(s)"):
            self.exportar()
        self.assertEqual(len(list((self.pasta / "documentos").iterdir())), 1)

    def test_resposta_do_docusign_diz_de_quem_e_o_problema(self):
        docusign = exportacao.docusign_integration
        for status, do_envelope in ((404, True), (400, True), (401, False), (500, False)):
            with self.subTest(status), patch.object(docusign, "gerar_token", return_value="t"), \
                    patch.object(docusign.requests, "get", return_value=Mock(status_code=status, text="x")), \
                    self.assertRaises(Exception) as erro:
                docusign.baixar_pdf_assinado("env")
            self.assertEqual(isinstance(erro.exception, docusign.EnvelopeRecusado), do_envelope)

    def test_documento_substituido_no_docusign_e_citado(self):
        sol = self.solicitacao(envelope_id_docusign="env-velho", status_docusign="completed")
        assinaturas.descartar(sol, self.financeiro)
        self.exportar()
        self.assertIn(f"pedido {sol.pk}, envelope env-velho", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))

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
                self.assertRaisesMessage(CommandError, "Nenhum dado pessoal cifrado abriu") as erro:
            self.exportar()
        # Com um dado só, pode ser ele que está danificado, e não a chave.
        self.assertRegex(str(erro.exception), r"danificado\. O primeiro: [\w ]+, número \d+, coluna \w")
        self.assertFalse(self.pasta.exists())

    def test_so_dado_cortado_nao_culpa_a_chave(self):
        sol = self.com_recibo()
        for modelo in (PerfilSolicitante, SolicitacaoReembolso):  # nenhum outro dado cifrado no banco
            modelo.objects.update(**{campo: "" for campo in protecao.CAMPOS[modelo.__name__]})
        cortado = Value(protecao.cifrar("x")[:-20], output_field=TextField())
        SolicitacaoReembolso.objects.filter(pk=sol.pk).update(pix_chave=cortado)
        with self.assertRaisesMessage(CommandError, "mas 1 dado(s) não abriram"):  # saiu, e diz o que faltou
            self.exportar()
        self.assertEqual([p["Chave pix"] for p in self.aba("Solicitações de reembolso")], ["não abriu"])

    def test_valores_que_o_excel_nao_aceita(self):
        sol = self.com_recibo()
        ItemReembolso.objects.filter(solicitacao=sol).update(data_despesa=date(206, 3, 2), descricao="a\x0bb" + "c" * 40_000)
        self.exportar()
        item, = self.aba("Itens de reembolso")
        self.assertEqual(item["Data da despesa"], "02/03/0206")
        nome = f"textos/itemreembolso-{item['Número']}-descricao.txt"
        self.assertEqual(item["Descricao"], f"Texto comprido, inteiro em {nome}")
        self.assertEqual((self.pasta / nome).read_text("utf-8-sig"), "ab" + "c" * 40_000)
        self.assertIn(f"número {item['Número']}, coluna Descricao: {nome}", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))

    def test_sinal_que_o_excel_conta_em_dobro(self):
        ItemReembolso.objects.filter(solicitacao=self.com_recibo()).update(descricao="\U0001F600" * 20_000)
        self.exportar()
        texto, = (self.pasta / "textos").iterdir()
        self.assertEqual(len(texto.read_text("utf-8-sig")), 20_000)

    def test_documento_que_nao_confere_sai_e_e_listado(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        doc = assinaturas.documento_atual(sol)
        doc.arquivo.storage.delete(doc.arquivo.name)
        doc.arquivo.save(doc.arquivo.name, ContentFile(PDF))
        with self.assertRaisesMessage(CommandError, "2 arquivo(s) não foram achados, não abriram ou não conferem"):  # e o assinado
            self.exportar()
        self.assertIn(f"documento {doc.pk}, pedido {sol.pk} (saiu, mas", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))
        self.assertEqual(next((self.pasta / "documentos").glob("*original*")).read_bytes(), PDF)

    def test_dado_danificado_e_dito_e_o_resto_sai(self):
        estragados, bom = [self.com_recibo(), self.com_recibo()], self.com_recibo()
        no_comeco = self.com_recibo()
        SolicitacaoReembolso.objects.filter(pk=no_comeco.pk).update(pix_chave=Value("c1:X" + protecao.cifrar("x")[4:], output_field=TextField()))
        cifrado = protecao.cifrar("x")
        for sol, gravado in zip(estragados, (cifrado[:-20], cifrado[:30] + "A" * 20 + cifrado[50:])):  # cortado e trocado
            SolicitacaoReembolso.objects.filter(pk=sol.pk).update(pix_chave=Value(gravado, output_field=TextField()))
        with self.assertRaisesMessage(CommandError, "mas 3 dado(s) não abriram"):
            self.exportar()
        self.assertEqual(
            {p["Número"]: p["Chave pix"] for p in self.aba("Solicitações de reembolso") if p["Número"] != no_comeco.pk},
            {**{sol.pk: "não abriu" for sol in estragados}, bom.pk: "chave-pix-da-ana"},
        )
        for sol in (*estragados, no_comeco):
            self.assertIn(f"Solicitações de reembolso, número {sol.pk}, coluna Chave pix", (self.pasta / "LEIA-ME.txt").read_text("utf-8-sig"))

    def test_erro_no_meio_nao_deixa_nada_aberto(self):
        """Uma aba aberta reclama quando o programa termina, em cima da mensagem que diz o que fazer."""
        self.com_recibo()
        livros, criar = [], exportacao.Workbook
        with patch.object(exportacao, "Workbook", side_effect=lambda **como: livros.append(criar(**como)) or livros[-1]), \
                patch.object(exportacao, "MAIS_LINHAS", 1), self.assertRaisesMessage(CommandError, "apague essa pasta"):
            self.exportar()
        self.assertEqual([aba.title for livro in livros for aba in livro.worksheets if not aba.closed], [])
        self.assertTrue(livros[0].worksheets)
        self.assertFalse(self.pasta.exists())

    def test_planilha_incompleta_ou_grande_demais_nao_passa(self):
        self.solicitacao()
        self.solicitacao()
        with patch.object(exportacao, "MAIS_LINHAS", 1), self.assertRaisesRegex(CommandError, "linhas demais.*apague essa pasta"):
            self.exportar()
        with self.assertRaisesMessage(CommandError, "exportação incompleta"):
            self.exportar()
        self.pasta = self.pasta.with_name("outra")
        with patch.object(exportacao, "_escrever", side_effect=lambda saida, _: {**exportacao._planilha(saida), "Usuários": 99}), \
                self.assertRaisesRegex(CommandError, "mesmas linhas.*apague essa pasta"):
            self.exportar()
        self.assertFalse(self.pasta.exists())

    def test_documento_substituido_nao_sai_como_assinado(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        assinaturas.descartar(sol, self.financeiro)
        self.exportar()
        self.assertFalse(list((self.pasta / "documentos").glob("*-assinado.pdf")))
        self.assertTrue(list((self.pasta / "documentos").glob("*original*")))

    def test_nome_de_arquivo_estranho(self):
        for nome, esperado in (("../../x.pdf", "x.pdf"), ("a b:c?.PDF", "a_b_c.pdf"), ("nota" * 50 + ".jpeg", "nota" * 15 + ".jpeg"), ("...", "")):
            with self.subTest(nome):
                self.assertEqual(exportacao._nome(nome), esperado)
