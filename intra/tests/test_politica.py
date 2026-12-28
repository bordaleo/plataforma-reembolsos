"""Política de reembolso: o financeiro troca o PDF pela tela e todos passam a ver o novo."""
from io import BytesIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from pypdf import PdfWriter

from intra import empresa
from intra.models import Configuracao, MudancaRegra, PoliticaReembolso

from .base import BaseReembolso

TROCAR, VER, CONFIGURAR = reverse("intra:trocar_politica"), reverse("intra:politica"), reverse("intra:configuracao")
EXEMPLO = "pdfs/politica-de-reembolso.pdf"


def pdf(paginas=1, senha=""):
    saida, escrito = PdfWriter(), BytesIO()
    for _ in range(paginas):
        saida.add_blank_page(200, 200)
    if senha:
        saida.encrypt(senha, algorithm="RC4-128")
    saida.write(escrito)
    return escrito.getvalue()


@override_settings(PERSONALIZACAO_ATIVA=True)
class PoliticaTest(BaseReembolso):
    def enviar(self, conteudo, nome="politica.pdf", quem=None):
        self.entrar(quem or self.financeiro)
        return self.client.post(TROCAR, {"politica": SimpleUploadedFile(nome, conteudo)}, follow=True)

    def recusa(self, conteudo, motivo, **outros):
        self.assertContains(self.enviar(conteudo, **outros), motivo)

    def test_todos_veem_a_nova(self):
        primeira, segunda = pdf(1), pdf(3)
        for conteudo in (primeira, segunda):
            self.assertContains(self.enviar(conteudo), "Política trocada")
            for pessoa in (self.dono, self.chefe, self.colega, self.financeiro):
                with self.subTest(pessoa=pessoa):
                    self.entrar(pessoa)
                    inicio = self.client.get("/")
                    self.assertContains(inicio, f'href="{VER}"')
                    self.assertNotContains(inicio, EXEMPLO)
                    resposta = self.client.get(VER)
                    self.assertEqual(resposta.content, conteudo)
        self.assertEqual(PoliticaReembolso.objects.count(), 1)

    def test_abre_na_tela_como_pdf_e_nao_fica_guardada(self):
        self.enviar(pdf(), nome="<b>x</b>.html")
        resposta = self.client.get(VER)
        self.assertEqual(resposta["Content-Type"], "application/pdf")
        self.assertEqual(resposta["Content-Disposition"], 'inline; filename="politica-de-reembolso.pdf"')
        self.assertEqual(resposta["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resposta["Cache-Control"], "private, no-store")
        self.assertNotContains(self.client.get(CONFIGURAR), "<b>x</b>")

    def test_a_tela_mostra_qual_e_e_registra_quem_trocou(self):
        tela = self.enviar(pdf(2), nome="Política 2027.pdf")
        self.assertContains(tela, "Política 2027.pdf</a>")
        self.assertContains(tela, "2 páginas")
        troca = MudancaRegra.objects.get()
        self.assertEqual((troca.quem, troca.descricao), (self.financeiro, "Política de reembolso: enviado o arquivo Política 2027.pdf"))
        PoliticaReembolso.objects.update(enviado_em="2020-01-02T12:00Z")
        self.assertContains(self.enviar(pdf()), "1 página,")
        self.assertNotContains(self.client.get(CONFIGURAR), "02/01/2020")

    def test_nome_comprido_cabe(self):
        self.assertContains(self.enviar(pdf(), nome="a" * 400 + ".pdf"), "Política trocada")

    def test_recusa_o_que_nao_e_um_pdf_que_abre(self):
        self.enviar(pdf(2))
        antes = PoliticaReembolso.objects.values().get()
        self.recusa(b"<html><script>1</script></html>", "Envie a política em PDF.")
        self.recusa(b"%PDF-1.7 cortado", "o PDF está com defeito")
        self.recusa(pdf(senha="x"), "o PDF pede senha")
        self.recusa(pdf(0), "não tem nenhuma página")
        self.recusa(b"", "Envie a política em PDF.")
        with mock.patch.object(empresa, "POLITICA_MB", 0.0001):
            self.recusa(pdf(), "pode ter até")
        self.assertContains(self.client.post(TROCAR, follow=True), "Escolha o PDF da política.")
        self.assertEqual(PoliticaReembolso.objects.values().get(), antes)
        self.assertEqual(MudancaRegra.objects.count(), 1)

    def test_sem_enviar_a_de_exemplo_nao_aparece(self):
        self.entrar(self.dono)
        self.assertNotContains(self.client.get("/"), "Política de reembolso")
        self.assertEqual(self.client.get(VER).status_code, 404)
        self.entrar(self.financeiro)
        self.assertContains(self.client.get(CONFIGURAR), "Nenhuma enviada")
        self.assertNotContains(self.client.get(CONFIGURAR), 'name="tirar"')

    def test_tirar(self):
        self.enviar(pdf())
        tela = self.client.get(CONFIGURAR)
        self.assertContains(tela, 'form="tirar-politica" name="tirar" value="1"')
        self.assertContains(tela, f'id="tirar-politica" action="{TROCAR}" data-confirmar=')
        self.assertContains(self.client.post(TROCAR, {"tirar": "1"}, follow=True), "Política tirada")
        self.assertFalse(PoliticaReembolso.objects.exists())
        self.assertNotContains(self.client.get("/"), "Política de reembolso")
        self.client.post(TROCAR, {"tirar": "1"})  # já não havia: nada a registrar
        self.assertEqual(MudancaRegra.objects.filter(descricao="Política de reembolso: tirada").count(), 1)

    def test_so_o_financeiro_troca_e_so_quem_entrou_ve(self):
        self.enviar(pdf())
        antes = PoliticaReembolso.objects.values().get()
        for pessoa in (self.dono, self.chefe, self.colega):
            for dados in ({"tirar": "1"}, {"politica": SimpleUploadedFile("x.pdf", pdf(5))}):
                self.entrar(pessoa)
                self.assertEqual(self.client.post(TROCAR, dados).status_code, 403)
            self.assertEqual(self.client.get(TROCAR).status_code, 403)
        self.client.logout()
        for resposta in (self.client.get(VER), self.client.post(TROCAR, {"tirar": "1"})):
            self.assertIn("/login/", resposta["Location"])
        self.assertEqual(PoliticaReembolso.objects.values().get(), antes)

    def test_abrir_o_endereco_nao_muda_nada(self):
        self.enviar(pdf())
        self.assertRedirects(self.client.get(TROCAR, {"tirar": "1"}), CONFIGURAR)
        self.assertTrue(PoliticaReembolso.objects.exists())

    def test_conta_desativada_no_meio_nao_troca(self):
        with mock.patch.object(empresa, "segurar", return_value=False):
            self.recusa(pdf(), "não está mais ativa")
            self.assertFalse(PoliticaReembolso.objects.exists())
            PoliticaReembolso.objects.create(pk=1, arquivo=b"x", nome_arquivo="x", paginas=1)
            self.assertContains(self.client.post(TROCAR, {"tirar": "1"}, follow=True), "não está mais ativa")
        self.assertTrue(PoliticaReembolso.objects.exists())

    def test_so_troca_se_ficar_registrada(self):
        self.entrar(self.financeiro)
        with mock.patch.object(empresa, "_registrar", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.client.post(TROCAR, {"politica": SimpleUploadedFile("x.pdf", pdf())})
        self.assertFalse(PoliticaReembolso.objects.exists())

    def test_existe_no_maximo_uma(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PoliticaReembolso.objects.create(pk=2, arquivo=b"x", nome_arquivo="x", paginas=1)

    def test_o_pdf_so_e_lido_por_quem_abre(self):
        self.enviar(pdf())
        for tela in ("/", CONFIGURAR):
            with self.subTest(tela), CaptureQueriesContext(connection) as consultas:
                self.client.get(tela)
            self.assertFalse([c for c in consultas.captured_queries if '"arquivo"' in c["sql"] and "politica" in c["sql"]])


class DesligadaTest(BaseReembolso):
    def test_segue_a_de_exemplo_e_a_tela_nao_existe(self):
        Configuracao.objects.create(nome="Acme")
        PoliticaReembolso.objects.create(pk=1, arquivo=pdf(), nome_arquivo="x", paginas=1)
        self.entrar(self.financeiro)
        self.assertContains(self.client.get("/"), EXEMPLO)
        self.assertEqual(self.client.get(VER).status_code, 404)
        self.assertEqual(self.client.post(TROCAR, {"tirar": "1"}).status_code, 404)
        self.assertTrue(PoliticaReembolso.objects.exists())
