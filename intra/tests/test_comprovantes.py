"""Todo comprovante aceito aparece no documento, e o aviso de assinatura diz o que aconteceu."""
import time
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from PIL import Image
from pypdf import PdfReader

from intra import assinaturas, comprovantes, docusign_integration, situacao
from intra.models import RegraUsuario
from intra.pedido_assinatura import _get_status_assinatura_docusign_parallel, _guardar_status_docusign
from intra.pdf_reembolso import gerar_pdf

from .base import PDF, S, BaseReembolso, pdf
from .test_assinatura import BaseAssinatura
from .test_edicao_do_financeiro import Edicao

ENVIAR = "intra.pedido_assinatura.enviar_documento_para_assinatura"


def imagem(formato, modo="RGB", tamanho=(40, 30), cor=None, **opcoes):
    saida = BytesIO()
    Image.new(modo, tamanho, cor if cor is not None else 0).save(saida, formato, **opcoes)
    return saida.getvalue()


def paginas(conteudo):
    return PdfReader(BytesIO(conteudo)).pages


def pontos(pagina):
    """A imagem desenhada na página."""
    return pagina.images[0].image.convert("RGB")


class ArquivoTest(SimpleTestCase):
    def erro(self, conteudo, nome="nota"):
        return comprovantes.erro_do_arquivo(SimpleUploadedFile(nome, conteudo))

    def test_aceita_o_que_o_documento_mostra(self):
        casos = {f: imagem(f) for f in ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF")}
        casos["cinza de 16 bits"] = imagem("TIFF", "I;16")
        casos["foto de celular com duas imagens"] = imagem("MPO", save_all=True, append_images=[Image.new("RGB", (40, 30))])
        casos["CMYK"] = imagem("JPEG", "CMYK", cor=(0, 0, 0, 0))
        casos["PDF"] = pdf(2)
        for nome, conteudo in casos.items():
            with self.subTest(nome):
                self.assertEqual(self.erro(conteudo), "")
                self.assertEqual(len(paginas(comprovantes.em_pdf(conteudo, "nota"))), 2 if nome == "PDF" else 1)

    def test_recusa_o_que_nao_da_para_mostrar(self):
        casos = {
            "vazio": (b"", "vazio"),
            "svg": (b"<svg xmlns='http://www.w3.org/2000/svg'/>", "não é um comprovante"),
            "docx": (b"PK\x03\x04conteudo", "não é um comprovante"),
            "com senha": (pdf(senha="abc"), "pede senha"),
            "pdf cortado": (b"%PDF-1.4 cortado", "defeito"),
            "sem paginas": (pdf(0), "nenhuma página"),
            "foto cortada": (imagem("PNG", tamanho=(400, 400))[:60], ""),
        }
        for nome, (conteudo, motivo) in casos.items():
            with self.subTest(nome):
                erro = self.erro(conteudo, "nota.pdf")
                self.assertTrue(erro)
                self.assertIn(motivo, erro)

    def test_limites_de_tamanho(self):
        with patch.object(comprovantes, "MAIOR_ARQUIVO_MB", 0):
            self.assertIn("passa de", self.erro(PDF))
        with patch.object(comprovantes, "MAIOR_IMAGEM", 100):
            self.assertIn("grande demais", self.erro(imagem("PNG")))
        with patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            self.assertIn("grande demais", self.erro(imagem("PNG")))

    def test_conferir_nao_gasta_o_arquivo(self):
        arquivo = SimpleUploadedFile("nota.pdf", PDF)
        self.assertEqual(comprovantes.erro_do_arquivo(arquivo), "")
        self.assertEqual(arquivo.read(), PDF)

    def test_foto_sai_em_pe_e_transparente_sai_branca(self):
        deitada = Image.new("RGB", (40, 20), "red")
        exif = deitada.getexif()
        exif[274] = 6  # girar 90 graus para ver em pé
        saida = BytesIO()
        deitada.save(saida, "JPEG", exif=exif)
        foto = pontos(paginas(comprovantes.em_pdf(saida.getvalue(), "foto"))[0])
        self.assertEqual(foto.size, (20, 40))
        vazia = pontos(paginas(comprovantes.em_pdf(imagem("PNG", "RGBA", cor=(0, 0, 0, 0)), "logo"))[0])
        self.assertEqual(vazia.getpixel((5, 5)), (255, 255, 255))

    def test_cinza_de_16_bits_nao_sai_branco(self):
        meio = pontos(paginas(comprovantes.em_pdf(imagem("TIFF", "I;16", cor=32768), "scan"))[0])
        self.assertAlmostEqual(meio.getpixel((5, 5))[0], 128, delta=3)


class EnvioTest(BaseReembolso):
    def enviar(self, conteudo, nome="nota.webp", **campos):
        return self.entrar(self.dono).post("/reembolso/", {
            "centro_custo": "Comercial", "nome_gestor": self.chefe.email, "forma_pagamento": "PIX",
            "pix_chave": "chave", "tipo_despesa_0": "REFEICAO", "cod_despesa_0": "1",
            "data_despesa_0": "2026-12-01", "descricao_0": "almoço", "valor_0": "10,00",
            "anexo_0": SimpleUploadedFile(nome, conteudo), **campos,
        })

    def avisos(self, resposta):
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_foto_aceita_vira_pagina_do_documento(self):
        self.enviar(imagem("WEBP"))
        documento = paginas(gerar_pdf(S.objects.get()))
        self.assertEqual(len(documento), 2)
        self.assertEqual(len(documento[1].images), 1)

    def test_recusa_diz_o_item_e_devolve_o_que_foi_digitado(self):
        resposta = self.enviar(b"PK\x03\x04", "nota.docx")
        self.assertIn("Comprovante do item 1: o arquivo não é um comprovante", self.avisos(resposta))
        self.assertIn("escolha outra vez os comprovantes", self.avisos(resposta))
        item = resposta.context["tela"]["solicitacao"]["itens"][0]
        self.assertEqual(
            [item[c] for c in ("indice", "tipo_despesa", "cod_despesa", "data_despesa", "descricao", "valor", "anexo_url")],
            [0, "REFEICAO", "1", "2026-12-01", "almoço", 10.0, None],
        )
        self.assertFalse(S.objects.exists())

    def test_recusa_no_reenvio_mantem_cada_comprovante_no_seu_item(self):
        sol = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        sol.itens.all().delete()
        for nome in ("a", "b", "c"):
            sol.itens.create(tipo_despesa="REFEICAO", descricao=nome, valor=1).anexo.save(f"{nome}.pdf", ContentFile(PDF))
        a, b, c = sol.itens.all()
        # Tirou o primeiro item, trocou o comprovante do segundo e errou o centro de custo.
        dados = {"editar_id": sol.pk, "versao": situacao.versao(sol.pk), "centro_custo": "", "nome_gestor": self.chefe.email,
                 "forma_pagamento": "PIX", "pix_chave": "nova", "anexo_1": SimpleUploadedFile("novo.pdf", PDF)}
        for n, descricao in ((1, "b mudado"), (2, "c mudado")):
            dados |= {f"tipo_despesa_{n}": "REFEICAO", f"cod_despesa_{n}": "1", f"descricao_{n}": descricao,
                      f"valor_{n}": "5,00", f"data_despesa_{n}": "2026-12-01"}
        tela = self.entrar(self.dono).post("/reembolso/", dados).context["tela"]["solicitacao"]
        self.assertEqual(tela["pix_chave"], "nova")
        self.assertEqual(
            [(i["indice"], i["descricao"], i["anexo_url"]) for i in tela["itens"]],
            [(1, "b mudado", None), (2, "c mudado", reverse("intra:item_anexo", args=[c.pk]))],
        )
        self.assertEqual(sol.itens.count(), 3)

    def test_rascunho_guarda_o_resto_e_avisa(self):
        resposta = self.enviar(pdf(senha="abc"), "nota.pdf", acao="rascunho")
        sol = S.objects.get()
        self.assertEqual(sol.status, S.STATUS_RASCUNHO)
        self.assertEqual((sol.itens.get().descricao, bool(sol.itens.get().anexo)), ("almoço", False))
        resposta = self.client.get(resposta["Location"]) if resposta.status_code == 302 else resposta
        self.assertIn("Ele não foi guardado", self.avisos(resposta))

    def test_comprovante_antigo_que_nao_abre_vira_pagina_que_diz_isso(self):
        sol = self.solicitacao()
        sol.itens.get().anexo.save("contrato.docx", ContentFile(b"PK\x03\x04"))
        documento = paginas(gerar_pdf(sol, para_assinar=True))
        self.assertEqual(len(documento), 2)
        texto = documento[1].extract_text()
        self.assertIn("contrato", texto)
        self.assertIn("continua guardado na plataforma", texto)


class DocumentoCompletoTest(BaseAssinatura):
    def com_recibo(self):
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        sol.itens.get().anexo.save("r.png", ContentFile(imagem("PNG")))
        return sol

    def pagar_e_ver(self, sol):
        self.entrar(self.financeiro)
        resposta = self.client.post(f"/reembolso/{sol.pk}/marcar-pago/", {"versoes": self.versoes(sol)}, follow=True)
        sol.refresh_from_db()
        return " ".join(str(m) for m in resposta.context["messages"])

    def pedir(self, sol):
        self.entrar(self.financeiro)
        resposta = self.client.post(reverse("intra:reembolso_enviar_docusign", args=[sol.pk]), follow=True)
        sol.refresh_from_db()
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_armazenamento_fora_nao_gera_documento_incompleto(self):
        sol = self.com_recibo()
        with patch("django.core.files.storage.InMemoryStorage.open", side_effect=OSError), \
                patch("django.core.files.storage.FileSystemStorage.open", side_effect=OSError):
            aviso = self.pagar_e_ver(sol)
        self.assertTrue(sol.pago)
        self.assertIn("o comprovante do item 1 não abriu", aviso)
        self.assertIsNone(assinaturas.documento_atual(sol))
        self.assertTrue(sol.historico.filter(acao="Pedido de assinatura falhou").exists())
        self.assertIn("foi avisado", self.pedir(sol))
        self.assertEqual(len(paginas(assinaturas.ler_documento(assinaturas.documento_atual(sol)))), 2)

    def test_email_que_nao_saiu_e_dito(self):
        sol = self.com_recibo()
        with patch("intra.assinaturas.send_mail", side_effect=OSError):
            aviso = self.pagar_e_ver(sol)
        self.assertIn("o e-mail não saiu para Dono e Chefe", aviso)
        self.assertNotIn("foi avisado por e-mail", aviso)
        self.assertIsNotNone(assinaturas.documento_atual(sol))
        self.assertTrue(sol.historico.filter(acao="Aviso de assinatura não enviado").exists())
        with patch("intra.assinaturas.send_mail", side_effect=OSError):
            self.assertIn("o e-mail não saiu", self.pedir(sol))

    def test_quem_assina_le_o_documento_sem_o_papel_de_gestor(self):
        sol = self.com_recibo()
        RegraUsuario.objects.filter(user=self.chefe).delete()
        ver = f"/reembolso/{sol.pk}/pdf/"
        self.assertEqual(self.entrar(self.chefe).get(ver).status_code, 403)
        self.pagar_e_ver(sol)
        self.assertEqual(self.entrar(self.chefe).get(ver).status_code, 200)
        for user in (self.outro_gestor, self.colega):
            self.assertEqual(self.entrar(user).get(ver).status_code, 403)

    def test_endereco_registrado_guarda_o_fim(self):
        sol = self.pagar()
        self.entrar(self.dono)
        doc = assinaturas.documento_atual(sol)
        assinaturas.assinar(sol, self.dono, doc.sha256, "1.1.1.1, " * 40 + "203.0.113.7", "")
        self.assertTrue(doc.assinaturas.get().ip.endswith("203.0.113.7"))


@override_settings(ASSINATURA_PROVEDOR="docusign")
class EnvelopeTest(Edicao, DocumentoCompletoTest):
    """No DocuSign vale a mesma regra: mudou o pedido, assina de novo."""

    test_armazenamento_fora_nao_gera_documento_incompleto = None
    test_email_que_nao_saiu_e_dito = test_quem_assina_le_o_documento_sem_o_papel_de_gestor = None
    test_endereco_registrado_guarda_o_fim = None

    def url(self, sol):
        return reverse("intra:reembolso_admin_editar", args=[sol.pk])

    def setUp(self):
        super().setUp()
        self.enviar = self.trocar(ENVIAR, side_effect=[{"envelopeId": f"env-{n}", "status": "sent"} for n in range(1, 9)])
        self.cancelar = self.trocar("intra.assinaturas.cancelar_envelope")
        self.cancelar_no_envio = self.trocar("intra.pedido_assinatura.cancelar_envelope")
        self.trocar("intra.pedido_assinatura.consultar_status_envelope", side_effect=OSError)

    def trocar(self, alvo, **opcoes):
        troca = patch(alvo, **opcoes)
        self.addCleanup(troca.stop)
        return troca.start()

    def no_docusign(self, status="sent", **campos):
        sol = self.com_recibo()
        S.objects.filter(pk=sol.pk).update(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS,
                                           envelope_id_docusign="env-0", status_docusign=status, **campos)
        sol.refresh_from_db()
        return sol

    def editar(self, sol, **campos):
        self.entrar(self.financeiro)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.url(sol), self.tela(sol, **campos))
        sol.refresh_from_db()

    def test_valor_novo_cancela_o_envelope_e_manda_outro(self):
        sol = self.no_docusign()
        self.editar(sol, valor_0="8,00")
        self.assertEqual(sol.envelope_id_docusign, "env-1")
        self.cancelar.assert_called_once_with("env-0")
        self.assertIn("env-0", sol.historico.get(acao="Documento substituído").descricao)

    def test_concluido_que_mudou_volta_a_aguardar_e_o_assinado_nao_e_cancelado(self):
        sol = self.no_docusign("completed", concluido=True)
        S.objects.filter(pk=sol.pk).update(status=S.STATUS_CONCLUIDO)
        sol.refresh_from_db()
        self.editar(sol, valor_0="8,00")
        self.assertEqual((sol.concluido, sol.envelope_id_docusign), (False, "env-1"))
        self.cancelar.assert_not_called()

    def test_recusado_ou_cancelado_ganha_envelope_novo(self):
        for status in ("declined", "voided"):
            with self.subTest(status):
                sol = self.no_docusign(status)
                pedir = reverse("intra:reembolso_enviar_docusign", args=[sol.pk])
                self.assertContains(self.entrar(self.financeiro).get("/ultimos-reembolsos/"), pedir)
                self.pedir(sol)
                self.assertNotIn(sol.envelope_id_docusign, ("env-0", "", None))
                self.assertEqual(sol.status_docusign, "sent")

    def test_em_andamento_nao_ganha_outro(self):
        sol = self.no_docusign("delivered")
        self.assertIn("já possui", self.pedir(sol))
        self.enviar.assert_not_called()

    def test_pedido_que_muda_durante_o_envio_nao_fica_com_o_envelope_antigo(self):
        sol = self.com_recibo()

        def mudar(**dados):
            S.objects.filter(pk=sol.pk).update(valor_total=77)
            return {"envelopeId": "env-velho", "status": "sent"}

        self.enviar.side_effect = mudar
        self.assertIn("mudou durante o envio", self.pagar_e_ver(sol))
        self.assertFalse(sol.envelope_id_docusign)
        self.cancelar_no_envio.assert_called_once_with("env-velho")

    def test_resposta_do_envelope_antigo_nao_conclui_o_novo(self):
        sol = self.no_docusign()
        antigo = S.objects.get(pk=sol.pk)
        S.objects.filter(pk=sol.pk).update(envelope_id_docusign="env-novo")
        _guardar_status_docusign(antigo, "completed")
        sol.refresh_from_db()
        self.assertEqual((sol.status_docusign, sol.concluido), ("sent", False))

    def test_cancelamento_que_falha_nao_derruba_quem_chamou(self):
        for resposta in ({"side_effect": OSError}, {"return_value": Mock(status_code=400)}):
            with self.subTest(resposta), patch.object(docusign_integration, "gerar_token", return_value="t"), \
                    patch.object(docusign_integration.requests, "put", **resposta) as put:
                docusign_integration.cancelar_envelope("env-0")
                self.assertEqual(put.call_args.kwargs["json"]["status"], "voided")


@skipUnlessDBFeature("has_select_for_update")
class ConsultaDeVariosPedidosTest(TransactionTestCase):
    """A lista consulta o DocuSign de vários pedidos ao mesmo tempo, cada um com a sua conexão ao banco."""

    setUp, pessoa, solicitacao = BaseReembolso.setUp, BaseReembolso.pessoa, BaseReembolso.solicitacao

    def abertas(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
            return cursor.fetchone()[0]

    def test_as_conexoes_da_consulta_sao_fechadas(self):
        pedidos = [self.solicitacao(envelope_id_docusign=f"env-{n}", status_docusign="sent") for n in range(5)]
        antes, durante = self.abertas(), []

        def consultar(sol, use_cache=True):
            S.objects.filter(pk=sol.pk).exists()
            durante.append(self.abertas())

        with patch("intra.pedido_assinatura._get_status_assinatura_docusign", side_effect=consultar):
            _get_status_assinatura_docusign_parallel(pedidos)
        self.assertGreater(max(durante), antes)
        for _ in range(20):  # o servidor leva um instante para dar a conexão por encerrada
            if self.abertas() <= antes:
                break
            time.sleep(0.05)
        self.assertLessEqual(self.abertas(), antes)
