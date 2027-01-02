"""Comprovantes e documentos cifrados no disco e no S3; os antigos continuam abrindo."""
import hashlib
import os
import tempfile
import tracemalloc
from io import BytesIO, FileIO, StringIO, UnsupportedOperation
from unittest.mock import Mock, patch
from zipfile import ZipFile

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader, PdfWriter

from .. import arquivos, assinaturas, copia, privacidade, protecao
from ..models import DocumentoAssinatura, ItemReembolso, get_media_storage
from ..pdf_reembolso import gerar_pdf
from .base import PDF, BaseReembolso, S, fechar

NOVA = "outra chave dos testes de arquivo, sem valor"
ANTIGA = settings.DADOS_CHAVES_SECRETAS[0]


def chaves(*lista):
    return override_settings(DADOS_CHAVES_SECRETAS=list(lista))


def em_arquivo(gravado):
    destino = BytesIO()
    protecao.decifrar_em(BytesIO(gravado), destino)
    return destino.getvalue()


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

    def test_vazio_ou_cortado_dentro_da_marca_nao_passa_por_antigo(self):
        for ruim in (b"", protecao.MARCA_ARQUIVO[:1], protecao.MARCA_ARQUIVO[:-1], protecao.MARCA_ARQUIVO):
            for abrir in (protecao.recifrar_arquivo, protecao.decifrar_arquivo):
                with self.subTest(ruim, abrir=abrir.__name__), self.assertRaises(protecao.ChaveErrada):
                    abrir(ruim)
        self.assertEqual(protecao.decifrar_arquivo(protecao.cifrar_arquivo(b"")), b"")

    def test_trocar_a_chave(self):
        gravado = protecao.cifrar_arquivo(PDF)
        with chaves(NOVA, ANTIGA):
            novo = protecao.recifrar_arquivo(gravado)
            self.assertEqual(protecao.recifrar_arquivo(novo), novo)  # repetir não regrava
        with chaves(NOVA):
            self.assertEqual(protecao.decifrar_arquivo(novo), PDF)
            self.assertEqual(protecao.decifrar_arquivo(protecao.recifrar_arquivo(PDF)), PDF)


    def test_cifrado_em_pedacos_e_o_mesmo_formato_de_antes(self):
        dados = os.urandom(200_000)
        chave = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"reembolsos:arquivos:1").derive(ANTIGA.encode())
        marca = b"REEFLUA-ARQUIVO-1\n"
        for tamanho in (1_000, 65_536, len(dados)):
            with self.subTest(tamanho):
                cifrado = BytesIO()
                protecao.cifrar_em((dados[i:i + tamanho] for i in range(0, len(dados), tamanho)), cifrado)
                gravado = cifrado.getvalue()
                self.assertEqual(len(gravado), len(dados) + protecao.A_MAIS)
                # Como a versão anterior abria.
                self.assertEqual(AESGCM(chave).decrypt(gravado[18:30], gravado[30:], marca), dados)
                self.assertEqual(protecao.decifrar_arquivo(gravado), dados)
        sorteio = os.urandom(12)  # e como ela gravava
        self.assertEqual(protecao.decifrar_arquivo(marca + sorteio + AESGCM(chave).encrypt(sorteio, dados, marca)), dados)

    def test_abrir_ocupa_so_o_conteudo_aberto(self):
        gravado = protecao.cifrar_arquivo(bytes(4_000_000))
        tracemalloc.start()
        try:
            protecao.decifrar_arquivo(gravado)
            pico = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(pico, 1.5 * len(gravado))

    def test_formato_gravado_continua_abrindo(self):
        """Se isto cair, os arquivos já gravados não abrem mais: mude o código, e não o teste."""
        gravado = bytes.fromhex(
            "524545464c55412d4152515549564f2d310a000102030405060708090a0b6f48d4c399ed179b82747171a1caa889038956c8a73f8798127979"
        )
        with chaves("chave fixa so do teste de formato, sem valor"):
            self.assertEqual(protecao.decifrar_arquivo(gravado), b"recibo de 1")
            self.assertEqual(em_arquivo(gravado), b"recibo de 1")

    def test_de_arquivo_para_arquivo_abre_o_mesmo(self):
        for tamanho in (0, 1, 15, 16, 17, *(protecao.PEDACO + n for n in range(-17, 18)), 3 * protecao.PEDACO + 5):
            dados = os.urandom(tamanho)
            gravado = protecao.cifrar_arquivo(dados)
            with self.subTest(tamanho), chaves(NOVA, ANTIGA):  # a primeira chave não é a dele
                self.assertEqual(em_arquivo(gravado), dados)
        antigo = PDF + os.urandom(2 * protecao.PEDACO)
        self.assertEqual(em_arquivo(antigo), antigo)
        self.assertEqual(em_arquivo(b"x"), b"x")

    def test_de_arquivo_para_arquivo_o_que_nao_confere_nao_deixa_nada(self):
        gravado = protecao.cifrar_arquivo(os.urandom(2 * protecao.PEDACO))
        marca = len(protecao.MARCA_ARQUIVO)

        def mudado(onde):
            return gravado[:onde] + bytes([gravado[onde] ^ 1]) + gravado[onde + 1:]

        fim = len(gravado) - 1
        for ruim in (
            b"", gravado[:1], gravado[:marca], gravado[:marca + 3], gravado[:marca + 12], gravado[:marca + 20], gravado[:-1],
            gravado + b"x", mudado(marca), mudado(marca + 12), mudado(fim - 16), mudado(fim),
        ):
            destino = BytesIO()
            with self.subTest(len(ruim)), self.assertRaises(protecao.ChaveErrada):
                protecao.decifrar_em(BytesIO(ruim), destino)
            self.assertEqual(destino.getvalue(), b"")


class TemporarioTest(SimpleTestCase):
    def test_so_tem_descritor_depois_de_passar_para_o_disco(self):
        with patch.object(tempfile, "TemporaryFile", wraps=tempfile.TemporaryFile) as no_disco:
            with arquivos.Temporario(max_size=10) as arquivo:
                arquivo.write(b"0123456789")
                arquivo.seek(0)
                self.assertRaises(UnsupportedOperation, arquivo.fileno)
                no_disco.assert_not_called()
                self.assertEqual(arquivo.read(), b"0123456789")
                arquivo.write(b"x")
                arquivo.seek(0)
                no_disco.assert_called_once()
                self.assertEqual(os.fstat(arquivo.fileno()).st_size, 11)
                self.assertEqual(arquivo.read(), b"0123456789x")


class GuardadoTest(BaseReembolso):
    def setUp(self):
        pasta = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # só os arquivos deste teste
        self.addCleanup(pasta.cleanup)
        ajuste = override_settings(MEDIA_ROOT=pasta.name)
        ajuste.enable()
        self.addCleanup(ajuste.disable)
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

    def rodar(self, comando="trocar_chave", **opcoes):
        saida = StringIO()
        with override_settings(TEM_DADOS_CHAVE=True):
            call_command(comando, stdout=saida, **opcoes)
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
        with assinaturas.ler_documento(DocumentoAssinatura.objects.get(pk=doc.pk)) as arquivo:
            self.assertTrue(arquivo.read().startswith(b"%PDF"))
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

    def test_servidor_sem_pasta_temporaria_nao_diz_que_o_comprovante_sumiu(self):
        sem_pasta = patch.object(tempfile, "TemporaryFile", side_effect=FileNotFoundError(2, "No usable temporary directory"))
        with sem_pasta, patch.object(arquivos, "NA_MEMORIA", 10), self.assertLogs("intra.views.anexos", "ERROR"):
            resposta = self.entrar(self.dono).get(self.url)
        self.assertContains(resposta, "Tente de novo em alguns minutos", status_code=503)
        self.assertEqual(self.abrir()[1], PDF)
        os.remove(self.item.anexo.path)
        with self.assertLogs("intra.views.anexos", "ERROR"):
            self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_trocar_chave_sem_pasta_temporaria_para_e_nao_conta_como_perdido(self):
        """No S3, é a leitura do que está guardado que usa a pasta."""
        do_s3 = File(Mock(**{"read.side_effect": FileNotFoundError(2, "No usable temporary directory")}))
        with patch.object(FileSystemStorage, "_open", return_value=do_s3):
            with self.assertRaisesMessage(CommandError, "SemPastaTemporaria"):
                self.rodar(aceitar_perdidos=9)

    def temporarios(self):
        """Os arquivos temporários criados daqui em diante."""
        criados, criar = [], arquivos.Temporario.__init__

        def anotar(novo, *args, **opcoes):
            criar(novo, *args, **opcoes)
            criados.append(novo)

        troca = patch.object(arquivos.Temporario, "__init__", anotar)
        troca.start()
        self.addCleanup(troca.stop)
        return criados

    def documento_grande(self):
        """Um documento que não cabe na memória reservada a cada arquivo."""
        escritor, saida = PdfWriter(clone_from=BytesIO(PDF)), BytesIO()
        escritor.add_attachment("x", os.urandom(arquivos.NA_MEMORIA + 1))
        escritor.write(saida)
        conteudo = saida.getvalue()
        doc = DocumentoAssinatura(solicitacao=self.sol, sha256=hashlib.sha256(conteudo).hexdigest())
        doc.arquivo.save("doc.pdf", ContentFile(conteudo))
        return doc, conteudo

    def test_documento_entregue_de_um_arquivo_que_some_com_a_resposta(self):
        doc, conteudo = self.documento_grande()
        url = reverse("intra:reembolso_pdf", args=[self.sol.pk])
        criados = self.temporarios()
        for dados, nome in (({}, f"reembolso_{self.sol.pk}"), ({"original": doc.sha256}, f"reembolso_{self.sol.pk}_original")):
            resposta = self.entrar(self.dono).get(url, dados)
            self.assertEqual(
                [resposta[c] for c in ("Content-Type", "Content-Length", "Content-Disposition", "X-Frame-Options")],
                ["application/pdf", str(len(conteudo)), f'inline; filename="{nome}.pdf"', "SAMEORIGIN"],
            )
            # O gunicorn manda o arquivo direto do disco, a partir de onde ele está parado.
            self.assertEqual(os.lseek(criados[-1].fileno(), 0, os.SEEK_CUR), 0)
            self.assertFalse(all(t.closed for t in criados))
            self.assertEqual(resposta.getvalue(), conteudo)
            self.assertTrue(all(t.closed for t in criados))
        self.assertEqual(len(criados), 2)

    def enviar(self, url, metodo="get"):
        """A resposta como o gunicorn a manda: pergunta pelo descritor e, sem ele, lê aos pedaços."""
        criados = self.temporarios()
        resposta = getattr(self.entrar(self.dono), metodo)(url)
        self.assertEqual(resposta.status_code, 200)
        [arquivo] = [t for t in criados if not t.closed]
        try:
            descritor = arquivo.fileno()
        except OSError:
            conteudo, do_disco = resposta.getvalue(), False
        else:
            self.assertEqual(os.lseek(descritor, 0, os.SEEK_CUR), 0)  # ele manda a partir daqui
            with open(os.dup(descritor), "rb") as direto:
                conteudo, do_disco = direto.read(), True
            fechar(resposta)
        self.assertEqual(len(conteudo), int(resposta["Content-Length"]))
        return conteudo, do_disco

    def test_resposta_pequena_sai_da_memoria_mesmo_com_o_disco_cheio(self):
        doc = assinaturas.preparar(self.sol)
        do_pedido = reverse("intra:reembolso_pdf", args=[self.sol.pk])
        cheio = patch.object(tempfile, "TemporaryFile", side_effect=OSError(28, "disco cheio"))
        with cheio as no_disco:
            self.assertEqual(self.enviar(self.url), (PDF, False))
            original = self.enviar(f"{do_pedido}?original={doc.sha256}")
            self.assertEqual((hashlib.sha256(original[0]).hexdigest(), original[1]), (doc.sha256, False))
            assinaturas.assinar(self.sol, self.dono, doc.sha256, "", "")
            assinado, do_disco = self.enviar(do_pedido)
            self.assertFalse(do_disco)
            self.assertEqual(len(PdfReader(BytesIO(assinado)).pages), len(PdfReader(BytesIO(original[0])).pages) + 1)
            pacote, do_disco = self.enviar(reverse("intra:meus_dados_baixar"), "post")
            self.assertFalse(do_disco)
            self.assertIsNone(ZipFile(BytesIO(pacote)).testzip())
        no_disco.assert_not_called()

    def test_resposta_grande_sai_do_disco_desde_o_comeco(self):
        grande = PDF + os.urandom(arquivos.NA_MEMORIA)
        self.item.anexo.save("grande.pdf", ContentFile(grande))
        conteudo, do_disco = self.enviar(self.url)
        self.assertTrue(do_disco)
        self.assertEqual(hashlib.sha256(conteudo).digest(), hashlib.sha256(grande).digest())

    def test_resposta_grande_sem_lugar_no_disco_da_aviso(self):
        doc = self.documento_grande()[0]
        self.item.anexo.save("grande.pdf", ContentFile(PDF + os.urandom(arquivos.NA_MEMORIA)))
        do_pedido = reverse("intra:reembolso_pdf", args=[self.sol.pk])
        self.entrar(self.dono)
        for url, onde in (
            (self.url, "intra.views.anexos"), (do_pedido, "intra.assinaturas"),
            (f"{do_pedido}?original={doc.sha256}", "intra.assinaturas"),
        ):
            cheio = patch.object(tempfile, "TemporaryFile", side_effect=OSError(28, "disco cheio"))
            with self.subTest(url), cheio, self.assertLogs(onde, "ERROR"):
                self.assertContains(self.client.get(url), "Tente de novo", status_code=503)

    def test_copia_dos_dados_sem_lugar_no_disco_nao_sai_estragada(self):
        """O lugar pode voltar no meio, e o que já estava no pacote se perdeu."""
        for _ in range(2):
            ItemReembolso.objects.create(solicitacao=self.sol, valor=1).anexo.save("x.pdf", ContentFile(os.urandom(6_000_000)))
        falhas = [OSError(28, "disco cheio")]

        class DoPacote(FileIO):
            def write(self, dados):
                if falhas:
                    raise falhas.pop()
                return super().write(dados)

        do_pacote = DoPacote(os.path.join(settings.MEDIA_ROOT, "pacote"), "w+")
        self.addCleanup(do_pacote.close)
        com_lugar = [tempfile.TemporaryFile() for _ in range(2)]  # um para cada comprovante
        with patch.object(tempfile, "TemporaryFile", side_effect=[*com_lugar, do_pacote]), self.assertRaises(OSError):
            privacidade.copia(self.dono)
        self.assertEqual(falhas, [])

    def test_resposta_interrompida_tambem_apaga_o_arquivo(self):
        self.documento_grande()
        criados = self.temporarios()
        resposta = self.entrar(self.dono).get(reverse("intra:reembolso_pdf", args=[self.sol.pk]))
        next(iter(resposta.streaming_content))
        self.assertFalse(criados[0].closed)
        fechar(resposta)
        self.assertTrue(criados[0].closed)

    def test_duas_pessoas_abrem_o_mesmo_documento_ao_mesmo_tempo(self):
        conteudo = self.documento_grande()[1]
        url = reverse("intra:reembolso_pdf", args=[self.sol.pk])
        respostas = [self.entrar(pessoa).get(url) for pessoa in (self.dono, self.chefe)]
        juntos = zip(*(r.streaming_content for r in respostas), strict=True)
        self.assertEqual([b"".join(partes) for partes in zip(*juntos)], [conteudo, conteudo])

    def test_documento_que_nao_confere_nao_sai_nem_deixa_arquivo(self):
        doc = self.documento_grande()[0]
        nome, gravado = doc.arquivo.name, self.no_disco(doc.arquivo)
        url = reverse("intra:reembolso_pdf", args=[self.sol.pk])
        self.entrar(self.dono)
        outro = protecao.cifrar_arquivo(PDF)  # abre com a chave, mas não é o que se assinou
        for ruim in (gravado[:-1] + bytes([gravado[-1] ^ 1]), gravado[:-1], outro):
            self.guarda.substituir(nome, ruim)
            criados = self.temporarios()
            for dados in ({}, {"original": doc.sha256}):
                with self.subTest(len(ruim), **dados), self.assertLogs("intra.assinaturas", "ERROR"):
                    resposta = self.client.get(url, dados)
                    self.assertEqual(resposta.status_code, 503)
                    self.assertNotIn(b"%PDF", resposta.content)
            self.assertTrue(criados and all(t.closed for t in criados))
            with self.assertLogs("intra.assinaturas", "ERROR"), self.assertRaises(assinaturas.ErroAssinatura):
                assinaturas.assinar(self.sol, self.dono, doc.sha256, "", "")
        self.assertFalse(doc.assinaturas.exists())

    def test_erro_ao_montar_o_assinado_nao_deixa_arquivo(self):
        doc = self.documento_grande()[0]
        assinaturas.assinar(self.sol, self.dono, doc.sha256, "", "")
        doc = DocumentoAssinatura.objects.get(pk=doc.pk)
        criados = self.temporarios()
        with patch("intra.assinaturas.PdfWriter.write", side_effect=OSError(28, "disco cheio")), self.assertRaises(OSError):
            assinaturas.pdf_final(self.sol, doc)
        self.assertEqual([t.closed for t in criados], [True, True])
        assinaturas.pdf_final(self.sol, doc).close()
        self.assertEqual([t.closed for t in criados], [True] * 4)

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
            assinaturas.ler_documento(DocumentoAssinatura.objects.get(pk=doc.pk)).close()
        self.assertEqual([n for n in self.guarda.listdir("reembolsos/anexos")[1] if "troca" in n], [])

    def test_trocar_chave_diz_o_que_nao_abre_e_segue(self):
        outro = self.outro_item("outro.pdf")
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

    def outro_item(self, nome):
        item = ItemReembolso.objects.create(solicitacao=self.sol, tipo_despesa="X", descricao="b", valor=1)
        item.anexo.save(nome, ContentFile(PDF))
        return item

    def test_com_um_perdido_ou_danificado_a_chave_antiga_fica(self):
        self.outro_item("outro.pdf")
        nome = self.item.anexo.name
        for estragar, motivo in (
            (lambda: self.guarda.substituir(nome, b""), "1 não abrem com DADOS_CHAVE"),
            (lambda: self.guarda.delete(nome), f"Não achei 1: {ItemReembolso._meta.verbose_name} {self.item.pk}."),
        ):
            estragar()
            with self.subTest(motivo):
                with self.assertRaises(CommandError) as erro:
                    self.rodar()
                self.assertIn(motivo, str(erro.exception))
                self.assertIn("--aceitar-perdidos 1", str(erro.exception))
                self.assertNotIn("já podem sair", str(erro.exception))
                self.assertIn("já podem sair", self.rodar(aceitar_perdidos=1))
        self.guarda.gravar_como_esta(nome, protecao.MARCA_ARQUIVO[:5])
        with self.assertRaisesMessage(CommandError, "1 não abrem com DADOS_CHAVE"):
            self.rodar("decifrar_arquivos")
        self.guarda.delete(nome)
        with self.assertRaisesMessage(CommandError, "--aceitar-perdidos 1"):
            self.rodar("decifrar_arquivos")
        self.assertIn("Publique agora a versão anterior", self.rodar("decifrar_arquivos", aceitar_perdidos=1))

    def test_erro_ao_gravar_nao_vira_arquivo_perdido(self):
        self.guarda.substituir(self.item.anexo.name, PDF)
        with patch.object(arquivos.NoDisco, "substituir", side_effect=FileNotFoundError(2, "sem pasta")):
            with self.assertRaisesMessage(CommandError, "pararam no meio"):
                self.rodar(aceitar_perdidos=9)

    def test_disco_cheio_na_troca_nao_deixa_pedaco(self):
        self.guarda.substituir(self.item.anexo.name, PDF)
        gravar = arquivos.NoDisco.gravar_como_esta

        def pela_metade(guarda, nome, dados):
            gravar(guarda, nome, dados[:10])
            raise OSError(28, "disco cheio")

        with patch.object(arquivos.NoDisco, "gravar_como_esta", pela_metade):
            with self.assertRaisesMessage(CommandError, "disco cheio"):
                self.rodar()
        self.assertEqual(self.no_disco(), PDF)
        self.assertEqual([n for n in self.guarda.listdir("reembolsos/anexos")[1] if "troca" in n], [])

    def test_gravacao_que_para_no_meio_nao_deixa_pedaco_nem_mexe_em_outro_arquivo(self):
        nome, antes = self.item.anexo.name, self.no_disco()

        class Cheio(FileIO):
            def write(self, dados):
                super().write(dados[:10])
                raise OSError(28, "disco cheio")

        livre, primeira = self.guarda.get_available_name, [nome]
        # Outra pessoa gravou com o mesmo nome entre a escolha dele e a gravação.
        juntos = patch.object(
            arquivos.NoDisco, "get_available_name", lambda guarda, *a, **k: primeira.pop() if primeira else livre(*a, **k),
        )
        with juntos, patch.object(arquivos, "open", Cheio, create=True), self.assertRaisesMessage(OSError, "disco cheio"):
            self.guarda.save(nome, ContentFile(b"novo"))
        self.assertEqual(primeira, [])
        self.assertEqual(self.guarda.listdir("reembolsos/anexos")[1], [os.path.basename(nome)])
        self.assertEqual(self.no_disco(), antes)
        primeira.append(nome)
        with juntos:
            outro = self.guarda.save(nome, ContentFile(b"novo"))
        self.assertNotEqual(outro, nome)
        self.assertEqual((self.guarda.open(outro).read(), self.no_disco()), (b"novo", antes))

    def test_fechar_solta_a_memoria_e_reabrir_funciona(self):
        item = ItemReembolso.objects.get(pk=self.item.pk)
        with item.anexo.open("rb") as arquivo:
            self.assertEqual(arquivo.read(), PDF)
            dentro = arquivo.file.file
        self.assertTrue(dentro.closed)
        with item.anexo.open("rb") as arquivo:
            self.assertEqual(arquivo.read(), PDF)
            self.assertEqual(item.anexo.open().read(), PDF)  # ainda aberto: volta ao começo

    def test_meus_dados_nao_segura_os_comprovantes(self):
        grande = os.urandom(1024 * 1024)
        for numero in range(12):
            self.guarda.substituir(self.outro_item(f"{numero}.pdf").anexo.name, protecao.cifrar_arquivo(grande))
        tracemalloc.start()
        try:
            privacidade.copia(self.dono).close()
            pico = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(pico, 22 * 1024 * 1024)  # 10 MB são do pacote, que depois vai para o disco

    def test_sem_achar_nenhum_a_pasta_e_outra(self):
        self.outro_item("outro.pdf")
        with tempfile.TemporaryDirectory() as vazia, override_settings(MEDIA_ROOT=vazia):
            for comando in ("trocar_chave", "decifrar_arquivos"):
                with self.subTest(comando), self.assertRaisesMessage(CommandError, "mesma pasta ou o mesmo bucket"):
                    self.rodar(comando)

    def test_ruim_ou_perdido_antes_nao_impede_os_seguintes(self):
        for estragar in (lambda n: self.guarda.substituir(n, protecao.MARCA_ARQUIVO + b"x"), self.guarda.delete):
            with self.subTest(estragar):
                primeiro = self.outro_item("a.pdf")
                self.guarda.substituir(self.item.anexo.name, PDF)
                estragar(primeiro.anexo.name)
                try:
                    self.rodar()
                except CommandError:
                    pass
                self.assertTrue(self.no_disco().startswith(protecao.MARCA_ARQUIVO))
                self.guarda.delete(primeiro.anexo.name)
                primeiro.delete()

    def test_tambem_cifra_o_que_nenhum_pedido_usa(self):
        """Comprovante trocado que não saiu na hora, ou a sobra de uma queda no meio da troca."""
        nomes = "reembolsos/anexos/trocado.pdf", "reembolsos/assinaturas/0a1b.troca"
        for nome in nomes:
            self.guarda.gravar_como_esta(nome, PDF)
        self.assertIn("Comprovantes e documentos: 2.", self.rodar())
        for nome in nomes:
            self.assertTrue(self.guarda.gravado(nome).startswith(protecao.MARCA_ARQUIVO))
        self.guarda.substituir(nomes[0], protecao.MARCA_ARQUIVO)
        saida = self.rodar()  # não abre, mas não prende a troca
        self.assertIn("Outros 1 não abrem, e nenhum pedido usa. Se falta a chave deles, acrescente", saida)
        self.assertIn("As outras da lista já podem sair", saida)

    def test_banco_com_contas_e_sem_comprovante_nao_e_banco_vazio(self):
        for item in ItemReembolso.objects.all():
            item.anexo.delete()
        self.assertFalse(copia.arquivos_em_uso())
        self.guarda.gravar_como_esta("reembolsos/anexos/solto.pdf", protecao.MARCA_ARQUIVO)
        for comando in ("trocar_chave", "decifrar_arquivos"):
            self.assertIn("Outros 1 não abrem, e nenhum pedido usa", self.rodar(comando))

    def test_com_o_banco_ainda_vazio_nao_manda_apagar(self):
        """Antes de restaurar uma cópia, nenhum pedido existe, e todo arquivo parece sem uso."""
        S.objects.all().delete()
        for modelo in protecao.CAMPOS:
            apps.get_model("intra", modelo).objects.all().delete()
        get_user_model().objects.all().delete()
        self.assertFalse(copia.arquivos_em_uso())
        with chaves(NOVA):
            for comando in ("trocar_chave", "decifrar_arquivos"):
                with self.subTest(comando), self.assertRaises(CommandError) as erro:
                    self.rodar(comando)
                self.assertIn("Acrescente no fim da lista a chave", str(erro.exception))
                self.assertNotIn("limpar_dados", str(erro.exception))

    def test_nome_no_limite_do_disco(self):
        nome = f"reembolsos/anexos/{'a' * 251}.pdf"
        self.guarda.gravar_como_esta(nome, PDF)
        self.rodar()
        self.assertEqual(self.guarda.open(nome).read(), PDF)
        self.guarda.delete(nome)

    def test_queda_no_meio_da_troca_deixa_o_antigo_inteiro(self):
        antes = self.no_disco()
        with chaves(NOVA, ANTIGA), patch.object(arquivos.os, "replace", side_effect=OSError(5, "falhou", "recibo.pdf")):
            with self.assertRaises(CommandError) as erro:
                self.rodar()
        self.assertIn("Não tire nenhuma chave", str(erro.exception))
        self.assertIn(f"em {ItemReembolso._meta.verbose_name} {self.item.pk} (OSError", str(erro.exception))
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

        self.balde, self.gravar_de_verdade = {}, S3Boto3Storage._save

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

    def test_documento_em_arquivo_sobe_cifrado_e_inteiro(self):
        from storages.backends.s3boto3 import S3Boto3Storage

        grande, subiu = os.urandom(arquivos.NA_MEMORIA + 1), []

        class Objeto:
            def upload_fileobj(self, conteudo, **_):
                while pedaco := conteudo.read(1024 * 1024):
                    subiu.append(pedaco)
                conteudo.close()  # a biblioteca da Amazon fecha o que recebe

        balde = type("Balde", (), {"Object": lambda self, nome: Objeto()})()
        with patch.object(S3Boto3Storage, "_save", self.gravar_de_verdade), patch.object(S3Boto3Storage, "bucket", balde):
            with tempfile.TemporaryFile() as arquivo:
                arquivo.write(grande)
                self.assertEqual(self.guarda.save("a.pdf", File(arquivo)), "a.pdf")
                self.assertFalse(arquivo.closed)
        self.assertEqual(protecao.decifrar_arquivo(b"".join(subiu)), grande)

    def test_o_que_desce_do_bucket_espera_no_disco(self):
        from storages.backends.s3 import S3File
        from storages.backends.s3boto3 import S3Boto3Storage

        grande = os.urandom(arquivos.NA_MEMORIA + 1)
        gravado, desceu = protecao.cifrar_arquivo(grande), []

        class Objeto:
            def load(self, **_):
                pass

            def download_fileobj(self, destino, **_):
                destino.write(gravado)
                desceu.append(destino)

        balde = type("Balde", (), {"Object": lambda self, nome: Objeto()})()
        with patch.object(S3Boto3Storage, "_open", lambda guarda, nome, modo="rb": S3File(nome, modo, guarda)), \
                patch.object(S3Boto3Storage, "bucket", balde), self.guarda.open("a.pdf") as arquivo:
            self.assertEqual(arquivo.read(), grande)
        self.assertTrue(desceu[0]._rolled)
        self.assertTrue(desceu[0].closed)

    def test_dois_envios_com_o_mesmo_nome_nao_se_apagam(self):
        um, dois = (self.guarda.save("a.pdf", ContentFile(dados)) for dados in (b"um", b"dois"))
        self.assertEqual((self.guarda.open(um).read(), self.guarda.open(dois).read()), (b"um", b"dois"))
