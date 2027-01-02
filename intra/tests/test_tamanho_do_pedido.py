"""Os comprovantes de um pedido somados: o limite, e quanta memória o documento deles ocupa."""
import gc
import tracemalloc
from datetime import date
from io import BytesIO
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, StreamObject

from .. import arquivos, assinaturas, comprovantes, formulario
from ..models import ItemReembolso
from .base import S, fechar
from .test_formulario import PedidoPelaTela, URL

MB = 1024 ** 2


def foto(tamanho):
    saida = BytesIO()
    Image.new("RGB", (30, 30), "white").save(saida, "PNG")
    return saida.getvalue().ljust(tamanho, b"\0")  # depois do fim da imagem, nada mais é lido


def enviado(tamanho):
    return SimpleUploadedFile("nota.png", foto(tamanho))


def frase(mb):
    return f"Os comprovantes deste pedido podem somar até {mb} MB."


class ComTamanho(PedidoPelaTela):
    def setUp(self):
        super().setUp()
        menor = patch.object(comprovantes, "MAIOR_PEDIDO_MB", 1)
        menor.start()
        self.addCleanup(menor.stop)

    def linhas(self, *tamanhos):
        """Uma despesa para cada tamanho. Sem tamanho, a despesa vai sem arquivo novo."""
        campos = {}
        for i, tamanho in enumerate(tamanhos):
            campos |= {
                f"tipo_despesa_{i}": "PASSAGENS", f"cod_despesa_{i}": "1", f"data_despesa_{i}": "2026-12-01",
                f"descricao_{i}": f"gasto {i}", f"valor_{i}": "1,00", f"anexo_{i}": enviado(tamanho) if tamanho else None,
            }
        return campos

    def com_guardados(self, *tamanhos, **campos):
        sol = self.solicitacao(valor_total=len(tamanhos), centro_custo="Comercial", **campos)
        sol.itens.all().delete()
        for i, tamanho in enumerate(tamanhos):
            item = ItemReembolso(
                solicitacao=sol, tipo_despesa="PASSAGENS", cod_despesa="1", descricao=f"gasto {i}", valor=1,
                data_despesa=date(2026, 12, 1),
            )
            item.anexo.save(f"{i}.png", ContentFile(foto(tamanho)))
        return sol


class LimiteDoTamanhoTest(ComTamanho):
    def test_novos_somados_ate_o_limite_passam_e_um_byte_a_mais_volta(self):
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao):
                with patch("intra.comprovantes.erro_do_arquivo") as abrir:
                    resposta = self.enviar(acao=acao, **self.linhas(MB // 2, MB // 2 + 1))
                self.assertContains(resposta, frase(1))
                abrir.assert_not_called()
                digitados = resposta.context["tela"]["solicitacao"]["itens"]
                self.assertEqual([i["descricao"] for i in digitados], ["gasto 0", "gasto 1"])
                self.assertFalse(S.objects.exists())
                self.assertEqual(self.enviar(acao=acao, **self.linhas(MB // 2, MB // 2)).status_code, 302)
                S.objects.all().delete()

    def test_rascunho_em_etapas_conta_o_que_ja_estava_guardado(self):
        self.enviar(acao="rascunho", **self.linhas(MB // 2))
        sol = S.objects.get()
        campos = {"editar_id": sol.pk, "acao": "rascunho"}
        self.assertEqual(self.enviar(**campos, **self.linhas(None, MB // 2)).status_code, 302)
        for acao in ("rascunho", "enviar"):
            resposta = self.enviar(**campos | {"acao": acao}, **self.linhas(None, None, 2_000))
            self.assertContains(resposta, frase(1))
            self.assertEqual(sol.itens.count(), 2)
        # Tirar um deles abre lugar para outro do mesmo tamanho, na mesma despesa ou em outra.
        self.assertEqual(self.enviar(**campos, remover_anexo_1="1", **self.linhas(None, None, MB // 2)).status_code, 302)
        campos["acao"] = "enviar"
        self.enviar(**campos, **self.linhas(None, None, MB // 2))
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.itens.exclude(anexo="").count()), (S.STATUS_PENDENTE, 2))

    def test_pedido_antigo_acima_continua_editavel_e_so_nao_cresce(self):
        rejeitado = {"status": S.STATUS_REJEITADO, "status_gestor": S.STATUS_REJEITADO}
        for quem, acao, antes in (
            (self.dono, "enviar", rejeitado), (self.dono, "rascunho", rejeitado), (self.financeiro, "enviar", {}),
        ):
            with self.subTest(acao, quem=quem.username):
                sol = self.com_guardados(MB, MB, **antes)
                url = URL if quem == self.dono else reverse("intra:reembolso_admin_editar", args=[sol.pk])

                def salvar(*tamanhos, **campos):
                    return self.entrar(quem).post(url, self.dados(
                        editar_id=sol.pk, acao=acao, **self.linhas(*tamanhos) | campos,
                    ))

                self.assertContains(salvar(MB + 1, None), frase(2))
                self.assertContains(salvar(None, None, 2_000), frase(2))
                self.assertEqual(salvar(None, None, descricao_0="trocado").status_code, 302)
                self.assertEqual(sol.itens.first().descricao, "trocado")
                if quem == self.financeiro or acao == "rascunho":  # o reenviado já está com o gestor
                    self.assertEqual(salvar(MB, None, descricao_0="outro arquivo").status_code, 302)
                    self.assertEqual(sol.itens.first().descricao, "outro arquivo")

    def test_comprovante_que_nao_da_para_medir_nao_impede_o_envio(self):
        sol = self.com_guardados(MB // 2, MB // 2, MB // 2, status=S.STATUS_RASCUNHO)
        pergunta = arquivos.NoDisco.size
        for erro, perguntas, maior in ((OSError("fora do ar"), 1, 0), (FileNotFoundError("perdido"), 3, MB)):
            vezes = []

            def medir(guarda, nome):
                vezes.append(nome)
                if len(vezes) == 1:
                    raise erro
                return pergunta(guarda, nome)

            with self.subTest(erro), patch.object(arquivos.NoDisco, "size", medir), patch.object(formulario.logger, "exception"):
                self.assertEqual(sum(formulario._tamanhos_guardados(sol, arquivos.EmSequencia()).values()), maior)
                self.assertEqual(len(vezes), perguntas)
        with patch.object(arquivos.NoDisco, "size", side_effect=OSError("fora do ar")) as medir, \
                self.assertLogs("intra.formulario", "ERROR"):
            campos = {"editar_id": sol.pk, "acao": "enviar"}
            self.enviar(**campos, **self.linhas(None, None, None))
            medir.assert_not_called()  # sem arquivo novo, a soma não cresce
            S.objects.update(status=S.STATUS_RASCUNHO)
            self.enviar(**campos, **self.linhas(None, None, MB // 2))
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_PENDENTE)

    def test_repor_o_comprovante_que_nao_da_para_medir_nao_conta_no_limite(self):
        cada = MB * 3 // 10  # quatro passam do limite, e três não
        rascunho, rejeitado = {"status": S.STATUS_RASCUNHO}, {"status": S.STATUS_REJEITADO, "status_gestor": S.STATUS_REJEITADO}
        pergunta = arquivos.NoDisco.size
        for quem, acao, antes in (
            (self.dono, "rascunho", rascunho), (self.dono, "enviar", rascunho), (self.dono, "enviar", rejeitado),
            (self.financeiro, "enviar", {}),
        ):
            for erro in (FileNotFoundError("perdido"), OSError("fora do ar")):
                with self.subTest(acao, quem=quem.username, erro=erro, **antes):
                    sol = self.com_guardados(*[cada] * 4, **antes)
                    perdido = sol.itens.all()[1].anexo.name

                    def medir(guarda, nome):
                        if nome == perdido:
                            raise erro
                        return pergunta(guarda, nome)

                    def salvar(*tamanhos, **campos):
                        url = URL if quem == self.dono else reverse("intra:reembolso_admin_editar", args=[sol.pk])
                        with patch.object(arquivos.NoDisco, "size", medir), patch.object(formulario.logger, "exception"):
                            return self.entrar(quem).post(
                                url, self.dados(editar_id=sol.pk, acao=acao, **self.linhas(*tamanhos) | campos),
                            )

                    # Uma despesa a mais, ou outro arquivo no lugar de um que foi medido, conta inteira.
                    self.assertContains(salvar(None, cada, None, None, MB + 1), frase(1))
                    self.assertContains(salvar(MB + 1, None, None, None), frase(1))
                    outra_linha = {k.replace("_1", "_01"): v for k, v in self.linhas(None, MB + 1).items() if k.endswith("_1")}
                    self.assertContains(salvar(None, cada, None, None, **outra_linha), frase(1))
                    self.assertEqual(sol.itens.filter(anexo=perdido).count(), 1)
                    self.assertEqual(salvar(None, cada, None, None).status_code, 302)
                    self.assertEqual(sol.itens.exclude(anexo="").count(), 4)
                    self.assertFalse(sol.itens.filter(anexo=perdido).exists())

    def test_despesa_sem_comprovante_guardado_conta_no_limite(self):
        sol = self.com_guardados(MB // 2, status=S.STATUS_RASCUNHO)
        ItemReembolso.objects.create(
            solicitacao=sol, tipo_despesa="PASSAGENS", cod_despesa="1", descricao="sem arquivo", valor=1, data_despesa=date(2026, 12, 1),
        )
        resposta = self.enviar(editar_id=sol.pk, acao="rascunho", **self.linhas(None, MB // 2 + 1))
        self.assertContains(resposta, frase(1))

    def test_pedido_ja_acima_do_limite_e_pago_com_documento(self):
        sol = self.com_guardados(
            MB, MB, status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_APROVADO,
            status=S.STATUS_AGUARDANDO_PAGAMENTO, aprovado_por_gestor=self.chefe,
        )
        self.entrar(self.financeiro).post(reverse("intra:reembolso_marcar_pago", args=[sol.pk]), {"versoes": self.versoes(sol)})
        sol.refresh_from_db()
        self.assertTrue(sol.pago)
        with assinaturas.ler_documento(assinaturas.documento_atual(sol)) as documento:
            self.assertEqual(len(PdfReader(documento).pages), 3)


class TelaDoTamanhoTest(PedidoPelaTela):
    def test_a_tela_e_o_manual_dizem_o_limite(self):
        resposta = self.entrar(self.dono).get(URL)
        self.assertContains(resposta, "os do pedido podem ter até 60 MB")
        tela = resposta.context["tela"]
        self.assertEqual(tela["maiorEnvio"], 60 * MB)
        self.assertIn(frase(60), tela["avisoDoTamanho"])
        self.assertContains(self.client.get(reverse("intra:manual")), f"podem ter até {comprovantes.MAIOR_PEDIDO_MB} MB")

    def test_com_comprovante_guardado_a_soma_e_do_servidor(self):
        sol = self.solicitacao(status=S.STATUS_RASCUNHO)
        self.entrar(self.dono)
        self.assertEqual(self.client.get(f"{URL}?editar={sol.pk}").context["tela"]["maiorEnvio"], 60 * MB)
        sol.itens.get().anexo.save("a.png", ContentFile(foto(100)))
        self.assertIsNone(self.client.get(f"{URL}?editar={sol.pk}").context["tela"]["maiorEnvio"])


def pdf_de(tamanho):
    """Um PDF com uma imagem deste tamanho, sem compressão."""
    saida, escritor = BytesIO(), PdfWriter()
    pagina = escritor.add_blank_page(100, 100)
    desenho = StreamObject()
    desenho.set_data(b"%" + b"x" * tamanho + b"\n")
    pagina[NameObject("/Contents")] = escritor._add_object(desenho)
    escritor.write(saida)
    return saida.getvalue()


class DocumentoGrandeTest(ComTamanho):
    def pago(self, quantos, tamanho):
        sol = self.com_guardados(
            *[100] * quantos, status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_APROVADO, pago=True,
            pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.chefe,
        )
        for item in sol.itens.all():
            item.anexo.save("grande.pdf", ContentFile(pdf_de(tamanho)))
        return sol

    def test_gerar_e_guardar_o_documento_ocupa_pouco_mais_que_ele(self):
        sol = self.pago(8, 2 * MB)
        tracemalloc.start()
        try:
            antes = tracemalloc.get_traced_memory()[0]
            doc = assinaturas.preparar(sol)
            pico = tracemalloc.get_traced_memory()[1] - antes
        finally:
            tracemalloc.stop()
        with assinaturas.ler_documento(doc) as arquivo:
            documento = arquivo.read()
        self.assertEqual(len(PdfReader(BytesIO(documento)).pages), 9)
        self.assertGreater(len(documento), 16 * MB)
        self.assertLess(pico, 1.75 * len(documento))

    def medir(self, fazer):
        """O pico de memória, com o que `fazer` devolveu já fechado."""
        gc.collect()
        tracemalloc.start()
        try:
            fechar(fazer())
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    def test_abrir_e_assinar_nao_trazem_o_documento_para_a_memoria(self):
        sol = self.pago(8, 2 * MB)
        doc = assinaturas.preparar(sol)
        self.entrar(self.dono)
        url = reverse("intra:reembolso_pdf", args=[sol.pk])
        for nome, abrir in (
            ("documento", lambda: assinaturas.ler_documento(doc)),
            ("sem assinatura", lambda: assinaturas.pdf_final(sol, doc)),
            ("página", lambda: self.client.get(url)),
            ("original", lambda: self.client.get(url, {"original": doc.sha256})),
        ):
            with self.subTest(nome):
                self.assertLess(self.medir(abrir), 6 * MB)  # o documento tem 16
        assinaturas.assinar(sol, self.dono, doc.sha256, "", "")
        doc = assinaturas.documento_atual(S.objects.get(pk=sol.pk))
        self.assertLess(self.medir(lambda: assinaturas.pdf_final(sol, doc)), 1.5 * 16 * MB)
        gc.disable()  # o que sobra não pode esperar a limpeza do Python
        try:
            tracemalloc.start()
            assinaturas.pdf_final(sol, doc).close()
            self.assertLess(tracemalloc.get_traced_memory()[0], 4 * MB)
        finally:
            tracemalloc.stop()
            gc.enable()

    def test_so_a_demora_e_chamada_de_demora(self):
        sol = self.pago(1, 100)
        for parte in ("gerar_folha", "PdfWriter.write"):
            with self.subTest(parte), patch(f"intra.pdf_reembolso.{parte}", side_effect=MemoryError), \
                    self.assertLogs("intra.assinaturas", "ERROR"), \
                    self.assertRaisesMessage(assinaturas.ErroAssinatura, "Não foi possível gerar o documento agora"):
                assinaturas.preparar(sol)

    def test_documento_que_nao_pode_ser_gerado_vira_aviso_na_tela_de_assinar(self):
        sol = self.pago(1, 100)
        url = reverse("intra:reembolso_assinar", args=[sol.pk])
        for pessoa in (self.dono, self.chefe):
            with self.subTest(pessoa.username):
                self.entrar(pessoa)
                with patch("intra.assinaturas.gerar_pdf", side_effect=MemoryError), \
                        self.assertLogs("intra.assinaturas", "ERROR") as registro:
                    resposta = self.client.get(url, follow=True)
                self.assertEqual(resposta.status_code, 200)
                self.assertIn(f"solicitação #{sol.pk}", registro.output[0])
                self.assertIn("Não foi possível gerar o documento agora", " ".join(str(m) for m in resposta.context["messages"]))
                self.assertFalse(sol.documentos_assinatura.exists())
        self.assertContains(self.client.get(url), "senha")
        self.assertEqual(sol.documentos_assinatura.count(), 1)
