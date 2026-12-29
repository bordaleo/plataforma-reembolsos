"""Política de reembolso: o financeiro troca o PDF pela tela e todos passam a ver o novo."""
import re
import threading
from io import BytesIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, connections, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

from intra import empresa
from intra.models import Configuracao, MudancaRegra, PoliticaReembolso, RegraUsuario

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
        dados = {"politica": SimpleUploadedFile(nome, conteudo), "versao": self.versao()}
        return self.client.post(TROCAR, dados, follow=True)

    def versao(self):
        gravada = PoliticaReembolso.objects.first()
        return gravada.versao if gravada else ""

    def recusa(self, conteudo, motivo, **outros):
        self.assertContains(self.enviar(conteudo, **outros), motivo)

    def test_todos_veem_a_nova(self):
        primeira, segunda = pdf(1), pdf(3)
        for conteudo, aviso in ((primeira, "Política enviada."), (segunda, "Política trocada.")):
            self.assertContains(self.enviar(conteudo), aviso)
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

    def test_nome_com_html(self):
        tela = self.enviar(pdf(), nome="<b>x<i>.pdf")
        self.assertNotContains(tela, "<b>x")
        self.assertContains(tela, "&lt;b&gt;x&lt;i&gt;.pdf", count=3)  # no link, na pergunta e nas trocas

    def test_nome_guardado(self):
        for enviado, guardado in (("---.", "politica.pdf"), ("a\u202efdp.pdf", "afdp.pdf"), ("a" * 230 + ".pdf", "a" * 200)):
            self.enviar(pdf(), nome=enviado)
            self.assertEqual(PoliticaReembolso.objects.get().nome_arquivo, guardado)

    def test_limite_que_a_tela_diz(self):
        self.entrar(self.financeiro)
        self.assertContains(self.client.get(CONFIGURAR), "Até 10 MB")
        self.recusa(pdf() + b"\n" * (10 * 1024 * 1024), "pode ter até 10 MB")

    def test_formularios_da_tela(self):
        tela = self.enviar(pdf())
        self.assertContains(tela, f'<form method="post" enctype="multipart/form-data" action="{TROCAR}">')
        self.assertContains(tela, f'<form method="post" id="tirar-politica" action="{TROCAR}" data-confirmar=')
        self.assertContains(tela, f'form="tirar-politica" name="tirar" value="{self.versao()}"')
        self.assertContains(tela, f'href="{VER}"')
        partes = [p for p in re.findall(r"<form.*?</form>", tela.content.decode(), re.S) if f'action="{TROCAR}"' in p]
        self.assertEqual(len(partes), 2)
        for parte in partes:
            self.assertIn("csrfmiddlewaretoken", parte)
        self.assertIn('type="file" name="politica"', partes[0])
        self.assertIn(f'name="versao" value="{self.versao()}"', partes[0])
        PoliticaReembolso.objects.all().delete()
        self.assertContains(self.client.get(CONFIGURAR), 'name="versao" value=""', count=2)  # as regras e a política

    def test_a_tela_mostra_qual_e_e_registra_quem_trocou(self):
        tela = self.enviar(pdf(2), nome="Política 2027.pdf")
        self.assertContains(tela, "Política 2027.pdf</a>")
        self.assertContains(tela, "2 páginas")
        troca = MudancaRegra.objects.get()
        self.assertEqual((troca.quem, troca.descricao), (self.financeiro, "Política de reembolso: enviado o arquivo Política 2027.pdf"))
        PoliticaReembolso.objects.update(enviado_em="2020-01-02T12:00Z")
        self.assertContains(self.enviar(pdf()), "1 página,")
        self.assertNotContains(self.client.get(CONFIGURAR), "02/01/2020")

    def test_recusa_o_que_nao_e_um_pdf_que_abre(self):
        self.enviar(pdf(2))
        antes = PoliticaReembolso.objects.values().get()
        self.recusa(b"<html><script>1</script></html>", "Envie a política em PDF.")
        self.recusa(b"%PDF-1.7 cortado", "o PDF está com defeito")
        self.recusa(pdf(senha="x"), "o PDF pede senha")
        self.recusa(pdf(0), "não tem nenhuma página")
        self.recusa(b"", "Envie a política em PDF.")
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
        versao = self.versao()
        self.assertContains(self.client.post(TROCAR, {"tirar": versao}, follow=True), "Política tirada")
        self.assertFalse(PoliticaReembolso.objects.exists())
        self.assertNotContains(self.client.get("/"), "Política de reembolso")
        self.client.post(TROCAR, {"tirar": versao})  # já não havia: nada a registrar
        self.assertEqual(MudancaRegra.objects.filter(descricao="Política de reembolso: tirado o arquivo politica.pdf").count(), 1)

    def test_a_tela_antiga_nao_tira_a_que_o_colega_enviou(self):
        self.enviar(pdf())
        da_tela = self.versao()
        self.enviar(pdf(2), nome="nova.pdf")
        for versao in (da_tela, "1", ""):
            self.assertContains(self.client.post(TROCAR, {"tirar": versao}, follow=True), "Nada foi gravado")
        self.assertEqual(PoliticaReembolso.objects.get().nome_arquivo, "nova.pdf")

    def test_a_tela_antiga_nao_troca_a_que_o_colega_enviou(self):
        self.entrar(self.financeiro)
        da_tela = ""  # aberta quando não havia nenhuma, e depois quando havia a primeira
        for vez in ("primeira.pdf", "segunda.pdf"):
            self.enviar(pdf(2), nome=vez)
            velha = {"politica": SimpleUploadedFile("velha.pdf", pdf()), "versao": da_tela}
            tela = self.client.post(TROCAR, velha, follow=True)
            self.assertContains(tela, "A política mudou enquanto esta tela estava aberta. Nada foi gravado")
            self.assertEqual(PoliticaReembolso.objects.get().nome_arquivo, vez)
            da_tela = self.versao()
        self.client.post(TROCAR, {"tirar": da_tela})
        velha = {"politica": SimpleUploadedFile("velha.pdf", pdf()), "versao": da_tela}
        self.assertContains(self.client.post(TROCAR, velha, follow=True), "Nada foi gravado")  # o colega tirou
        self.assertFalse(PoliticaReembolso.objects.exists())
        self.assertFalse(MudancaRegra.objects.filter(descricao__contains="velha").exists())

    def test_paginas_ligadas_umas_as_outras(self):
        saida, escrito = PdfWriter(), BytesIO()
        folhas = [saida.add_blank_page(200, 200) for _ in range(200)]
        for numero, folha in enumerate(folhas):
            folha[NameObject("/Annots")] = ArrayObject(
                DictionaryObject({
                    NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                    NameObject("/Rect"): ArrayObject(map(NumberObject, (0, 0, 50, 50))),
                    NameObject("/Dest"): ArrayObject([vizinha.indirect_reference, NameObject("/Fit")]),
                })
                for vizinha in folhas[max(numero - 1, 0):numero + 2]
            )
        saida.write(escrito)
        self.assertContains(self.enviar(escrito.getvalue()), "200 páginas")

    def test_so_tira_se_ficar_registrado(self):
        self.enviar(pdf())
        with mock.patch.object(empresa, "_registrar", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.client.post(TROCAR, {"tirar": self.versao()})
        self.assertTrue(PoliticaReembolso.objects.exists())

    def test_so_o_financeiro_troca_e_so_quem_entrou_ve(self):
        self.enviar(pdf())
        antes = PoliticaReembolso.objects.values().get()
        for pessoa in (self.dono, self.chefe, self.colega):
            for dados in ({"tirar": self.versao()}, {"politica": SimpleUploadedFile("x.pdf", pdf(5))}):
                self.entrar(pessoa)
                self.assertEqual(self.client.post(TROCAR, dados).status_code, 403)
            self.assertEqual(self.client.get(TROCAR).status_code, 403)
        self.client.logout()
        for resposta in (self.client.get(VER), self.client.post(TROCAR, {"tirar": self.versao()})):
            self.assertIn("/login/", resposta["Location"])
        self.assertEqual(PoliticaReembolso.objects.values().get(), antes)

    def test_abrir_o_endereco_nao_muda_nada(self):
        self.enviar(pdf())
        self.assertRedirects(self.client.get(TROCAR, {"tirar": self.versao()}), CONFIGURAR)
        self.assertTrue(PoliticaReembolso.objects.exists())

    def test_conta_desativada_no_meio_nao_troca(self):
        with mock.patch.object(empresa, "segurar", return_value=False):
            self.recusa(pdf(), "não está mais ativa")
            self.assertFalse(PoliticaReembolso.objects.exists())
            PoliticaReembolso.objects.create(pk=1, arquivo=b"x", nome_arquivo="x", paginas=1)
            self.assertContains(self.client.post(TROCAR, {"tirar": self.versao()}, follow=True), "não está mais ativa")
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


@override_settings(PERSONALIZACAO_ATIVA=True)
class DoisEnviosTest(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update", "test_db_allows_multiple_connections")
    def test_primeiro_envio_dos_dois_ao_mesmo_tempo(self):
        """Os dois veem que não há nenhuma antes de gravar: um grava, e o outro é avisado."""
        pessoas = [BaseReembolso.pessoa(self, nome, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO) for nome in ("um", "dois")]
        juntos, gravar, erros = threading.Barrier(2), PoliticaReembolso.save, {}

        def esperar_e_gravar(politica, **opcoes):
            juntos.wait(20)
            return gravar(politica, **opcoes)

        def enviar(pessoa):
            try:
                erros[pessoa.username] = empresa.trocar_politica(
                    SimpleUploadedFile(f"{pessoa.username}.pdf", pdf()), "", pessoa
                )
            finally:
                connections.close_all()

        with mock.patch.object(PoliticaReembolso, "save", esperar_e_gravar):
            linhas = [threading.Thread(target=enviar, args=[pessoa]) for pessoa in pessoas]
            for linha in linhas:
                linha.start()
            for linha in linhas:
                linha.join(30)
        self.assertEqual(sorted(erros.values()), ["", empresa.POLITICA_MUDOU])
        (gravou,) = [nome for nome, erro in erros.items() if not erro]
        self.assertEqual(PoliticaReembolso.objects.get().nome_arquivo, f"{gravou}.pdf")
        self.assertEqual(MudancaRegra.objects.get().quem.username, gravou)


class DesligadaTest(BaseReembolso):
    def test_segue_a_de_exemplo_e_a_tela_nao_existe(self):
        Configuracao.objects.create(nome="Acme")
        PoliticaReembolso.objects.create(pk=1, arquivo=pdf(), nome_arquivo="x", paginas=1)
        self.entrar(self.financeiro)
        self.assertContains(self.client.get("/"), EXEMPLO)
        self.assertEqual(self.client.get(VER).status_code, 404)
        versao = PoliticaReembolso.objects.get().versao
        self.assertEqual(self.client.post(TROCAR, {"tirar": versao}).status_code, 404)
        self.assertTrue(PoliticaReembolso.objects.exists())
