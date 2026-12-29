"""Comprovantes e documentos cifrados no disco e no S3; os antigos continuam abrindo."""
import os
from io import BytesIO, StringIO
from unittest.mock import patch

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from .. import arquivos, assinaturas, copia, privacidade, protecao
from ..models import DocumentoAssinatura, ItemReembolso, get_media_storage
from ..pdf_reembolso import gerar_pdf
from .base import PDF, BaseReembolso, S

NOVA = "outra chave dos testes de arquivo, sem valor"
ANTIGA = settings.DADOS_CHAVES_SECRETAS[0]


def chaves(*lista):
    return override_settings(DADOS_CHAVES_SECRETAS=list(lista))


class CifraTest(SimpleTestCase):
    def test_vai_e_volta_em_qualquer_tamanho(self):
        for dados in (b"", b"x", PDF, os.urandom(3 * 1024 * 1024)):
            gravado = protecao.cifrar_arquivo(dados)
            self.assertEqual(protecao.decifrar_arquivo(gravado), dados)
            if len(dados) > 1:
                self.assertNotIn(dados[:50], gravado)

    def test_o_mesmo_conteudo_nunca_sai_igual(self):
        self.assertNotEqual(protecao.cifrar_arquivo(PDF), protecao.cifrar_arquivo(PDF))

    def test_antigo_volta_como_esta(self):
        self.assertEqual(protecao.decifrar_arquivo(PDF), PDF)

    def test_cortado_mudado_ou_de_outra_chave_nao_abre(self):
        gravado = protecao.cifrar_arquivo(PDF)
        marca = len(protecao.MARCA_ARQUIVO)
        mudado = gravado[:-1] + bytes([gravado[-1] ^ 1])
        for ruim in (gravado[:marca], gravado[:marca + 3], gravado[:marca + 12], gravado[:-1], mudado, gravado + b"x"):
            with self.subTest(len(ruim)), self.assertRaises(protecao.ChaveErrada):
                protecao.decifrar_arquivo(ruim)
        with chaves(NOVA), self.assertRaises(protecao.ChaveErrada):
            protecao.decifrar_arquivo(gravado)

    def test_trocar_a_chave(self):
        gravado = protecao.cifrar_arquivo(PDF)
        with chaves(NOVA, ANTIGA):
            novo = protecao.recifrar_arquivo(gravado)
            self.assertEqual(protecao.recifrar_arquivo(novo), novo)  # repetir não regrava
        with chaves(NOVA):
            self.assertEqual(protecao.decifrar_arquivo(novo), PDF)
            self.assertEqual(protecao.decifrar_arquivo(protecao.recifrar_arquivo(PDF)), PDF)


class GuardadoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.sol = self.aprovada(
            pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.chefe,
        )
        self.item = self.sol.itens.get()
        self.item.anexo.save("recibo.pdf", ContentFile(PDF))
        self.guarda = get_media_storage()
        self.url = reverse("intra:item_anexo", args=[self.item.pk])

    def no_disco(self, campo=None):
        with open((campo or self.item.anexo).path, "rb") as arquivo:
            return arquivo.read()

    def abrir(self):
        resposta = self.entrar(self.dono).get(self.url)
        self.assertEqual(resposta.status_code, 200)
        return resposta, b"".join(resposta.streaming_content)

    def rodar(self, comando="trocar_chave"):
        saida = StringIO()
        with override_settings(TEM_DADOS_CHAVE=True):
            call_command(comando, stdout=saida)
        return saida.getvalue()

    def test_no_disco_fica_cifrado_e_a_tela_abre(self):
        self.assertTrue(self.no_disco().startswith(protecao.MARCA_ARQUIVO))
        self.assertNotIn(b"%PDF", self.no_disco())
        resposta, conteudo = self.abrir()
        self.assertEqual(conteudo, PDF)
        self.assertEqual((resposta["Content-Type"], resposta["Content-Length"]), ("application/pdf", str(len(PDF))))
        self.assertIn(os.path.basename(self.item.anexo.name), resposta["Content-Disposition"])

    def test_antigo_continua_abrindo_em_todo_lugar(self):
        self.guarda.substituir(self.item.anexo.name, PDF)
        self.assertEqual(self.no_disco(), PDF)
        self.assertEqual(self.abrir()[1], PDF)
        self.assertTrue(PdfReader(BytesIO(gerar_pdf(self.sol, para_assinar=True))).pages)
        with privacidade.copia(self.dono) as pacote:
            self.assertNotIn(b"LEIA-ME", pacote.read())

    def test_documento_para_assinar(self):
        doc = assinaturas.preparar(self.sol)
        self.assertTrue(self.no_disco(doc.arquivo).startswith(protecao.MARCA_ARQUIVO))
        self.assertTrue(assinaturas.ler_documento(DocumentoAssinatura.objects.get(pk=doc.pk)).startswith(b"%PDF"))
        with chaves(NOVA), self.assertLogs("intra.assinaturas", "ERROR"), self.assertRaises(assinaturas.ErroAssinatura):
            assinaturas.ler_documento(DocumentoAssinatura.objects.get(pk=doc.pk))

    def test_envio_grande_que_ja_esta_num_arquivo_temporario(self):
        with TemporaryUploadedFile("grande.pdf", "application/pdf", 0, None) as grande:
            grande.write(PDF)
            grande.read()  # quem confere o envio já o leu: a gravação começa do início
            self.item.anexo.save("grande.pdf", grande)
        self.assertTrue(self.no_disco().startswith(protecao.MARCA_ARQUIVO))
        self.assertEqual(self.abrir()[1], PDF)

    def test_que_nao_abre_da_aviso_e_nao_mostra_o_cifrado(self):
        self.guarda.substituir(self.item.anexo.name, self.no_disco()[:-1])
        with self.assertLogs("intra.views.anexos", "ERROR"):
            resposta = self.entrar(self.dono).get(self.url)
        self.assertContains(resposta, "não pôde ser aberto agora", status_code=503)

    def test_trocar_chave_cifra_o_antigo_e_a_antiga_pode_sair(self):
        doc = assinaturas.preparar(self.sol)
        self.guarda.substituir(self.item.anexo.name, PDF)
        nome = self.item.anexo.name
        with chaves(NOVA, ANTIGA):
            self.assertIn("Comprovantes e documentos: 2.", self.rodar())
            gravado = self.no_disco()
            self.assertIn("Comprovantes e documentos: 0.", self.rodar())
            self.assertEqual(self.no_disco(), gravado)
        self.item.refresh_from_db()
        self.assertEqual(self.item.anexo.name, nome)
        with chaves(NOVA):
            self.assertEqual(self.abrir()[1], PDF)
            assinaturas.ler_documento(DocumentoAssinatura.objects.get(pk=doc.pk))
        self.assertEqual([n for n in self.guarda.listdir("reembolsos/anexos")[1] if "troca" in n], [])

    def test_trocar_chave_diz_o_que_nao_abre_e_segue(self):
        outro = ItemReembolso.objects.create(solicitacao=self.sol, tipo_despesa="X", descricao="b", valor=1)
        outro.anexo.save("outro.pdf", ContentFile(PDF))
        self.guarda.substituir(self.item.anexo.name, protecao.MARCA_ARQUIVO + b"estragado")
        with chaves(NOVA, ANTIGA), self.assertRaises(CommandError) as erro:
            self.rodar()
        texto = str(erro.exception)
        self.assertIn("Comprovantes e documentos: 1.", texto)
        self.assertIn(f"1 não abrem com DADOS_CHAVE: {ItemReembolso._meta.verbose_name} {self.item.pk}.", texto)
        self.assertIn("Não tire nenhuma chave", texto)
        self.assertNotIn("recibo", texto)
        with chaves(NOVA):
            self.assertEqual(ItemReembolso.objects.get(pk=outro.pk).anexo.read(), PDF)

    def test_trocar_chave_com_arquivo_perdido_avisa_e_termina(self):
        self.guarda.delete(self.item.anexo.name)
        self.assertIn(f"Não achei 1: {ItemReembolso._meta.verbose_name} {self.item.pk}.", self.rodar())

    def test_queda_no_meio_da_troca_deixa_o_antigo_inteiro(self):
        antes = self.no_disco()
        with chaves(NOVA, ANTIGA), patch.object(arquivos.os, "replace", side_effect=OSError(5, "falhou", "recibo.pdf")):
            with self.assertRaises(CommandError) as erro:
                self.rodar()
        self.assertIn("Não tire nenhuma chave", str(erro.exception))
        self.assertNotIn("recibo", str(erro.exception))
        self.assertEqual(self.no_disco(), antes)
        self.assertEqual([n for n in self.guarda.listdir("reembolsos/anexos")[1] if "troca" in n], [])

    def test_decifrar_arquivos_para_voltar_de_versao(self):
        self.assertIn("Comprovantes e documentos: 1.", self.rodar("decifrar_arquivos"))
        self.assertEqual(self.no_disco(), PDF)
        with chaves(NOVA):
            self.guarda.substituir(self.item.anexo.name, protecao.cifrar_arquivo(PDF))
        with self.assertRaisesMessage(CommandError, "Não volte à versão anterior"):
            self.rodar("decifrar_arquivos")

    def test_todo_campo_de_arquivo_passa_pela_cifra(self):
        for modelo in copia._modelos():
            for campo in copia._campos(modelo):
                if hasattr(campo, "storage"):
                    self.assertIsInstance(campo.storage, arquivos.Cifrados)


@override_settings(AWS_ACCESS_KEY_ID="x", AWS_SECRET_ACCESS_KEY="x", AWS_STORAGE_BUCKET_NAME="balde")
class NoS3Test(SimpleTestCase):
    def setUp(self):
        from storages.backends.s3boto3 import S3Boto3Storage

        self.balde = {}

        def gravar(guarda, nome, conteudo):
            self.balde[nome] = conteudo.read()
            return nome

        for nome, falso in (
            ("_save", gravar), ("_open", lambda guarda, nome, modo="rb": BytesIO(self.balde[nome])),
            ("exists", lambda guarda, nome: nome in self.balde),
        ):
            troca = patch.object(S3Boto3Storage, nome, falso)
            troca.start()
            self.addCleanup(troca.stop)
        self.guarda = get_media_storage()

    def test_cifrado_no_bucket_e_trocado_no_mesmo_nome(self):
        nome = self.guarda.save("a.pdf", ContentFile(PDF))
        self.assertTrue(self.balde[nome].startswith(protecao.MARCA_ARQUIVO))
        self.assertEqual(self.guarda.open(nome).read(), PDF)
        with chaves(NOVA, ANTIGA):
            self.assertEqual(arquivos.regravar(self.guarda, [nome], protecao.recifrar_arquivo), (1, [], []))
        self.assertEqual(list(self.balde), [nome])
        with chaves(NOVA):
            self.assertEqual(self.guarda.open(nome).read(), PDF)
