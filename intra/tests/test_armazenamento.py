"""O S3 que demora ou não responde: cada pergunta tem prazo, e a página não insiste com os outros arquivos."""
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, EndpointConnectionError
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from pypdf import PdfReader

from .. import arquivos, comprovantes, copia, formulario, leitura_pdf, privacidade, protecao, relatorio_projeto
from ..models import ItemReembolso, get_media_storage
from ..pdf_reembolso import ComprovanteIndisponivel, gerar_pdf
from .base import PDF, S
from .test_formulario import PedidoPelaTela

FORA = EndpointConnectionError(endpoint_url="https://balde.example.test")
NO_S3 = {"AWS_ACCESS_KEY_ID": "x", "AWS_SECRET_ACCESS_KEY": "x", "AWS_STORAGE_BUCKET_NAME": "balde", "AWS_S3_REGION_NAME": "us-east-2"}


def resposta(codigo):
    return ClientError({"Error": {}, "ResponseMetadata": {"HTTPStatusCode": codigo}}, "HeadObject")


class S3Falso(BaseHTTPRequestHandler):
    """`calado`: os métodos que ficam sem resposta. `pela_metade`: o arquivo para no meio."""

    def log_message(self, *args):
        pass

    def atender(self):
        servidor = self.server
        servidor.pedidos.append(self.command)
        if self.command in servidor.calado:
            servidor.soltar.wait(20)
            return
        self.send_response(servidor.codigo)
        self.send_header("Content-Length", str(len(PDF)))
        self.send_header("ETag", '"x"')
        self.send_header("Last-Modified", "Wed, 01 Jan 2020 00:00:00 GMT")
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(PDF[:20] if servidor.pela_metade else PDF)
            self.wfile.flush()
            if servidor.pela_metade:
                servidor.soltar.wait(20)

    do_HEAD = do_GET = atender


class PrazoDoS3Test(SimpleTestCase):
    def servidor(self, codigo=200, calado=(), pela_metade=False):
        servidor = ThreadingHTTPServer(("127.0.0.1", 0), S3Falso)
        servidor.daemon_threads, servidor.soltar, servidor.pedidos = True, threading.Event(), []
        servidor.codigo, servidor.calado, servidor.pela_metade = codigo, calado, pela_metade
        threading.Thread(target=servidor.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(servidor.server_close)
        self.addCleanup(servidor.shutdown)
        self.addCleanup(servidor.soltar.set)
        return servidor

    def test_cada_pergunta_tem_prazo_e_so_uma_segunda_tentativa(self):
        for caso, pedidos in (
            ({"calado": ("HEAD", "GET")}, ["HEAD"] * 2), ({"codigo": 503}, ["HEAD"] * 2),
            ({"calado": ("GET",)}, ["HEAD", "HEAD", "GET", "GET"]), ({"pela_metade": True}, ["HEAD", "HEAD", "GET"]),
        ):
            servidor = self.servidor(**caso)
            endereco = f"http://127.0.0.1:{servidor.server_port}"
            with self.subTest(caso), override_settings(**NO_S3, AWS_S3_ENDPOINT_URL=endereco), \
                    patch.object(arquivos, "PARA_RESPONDER", 0.3):
                comeco = time.monotonic()
                with self.assertRaises(Exception) as erro:
                    get_media_storage().open("a.pdf")
                self.assertLess(time.monotonic() - comeco, 10)
                self.assertTrue(arquivos.nao_respondeu(erro.exception), repr(erro.exception))
                self.assertEqual(servidor.pedidos, pedidos)

    def test_o_resto_da_configuracao_e_o_que_a_biblioteca_monta(self):
        from storages.backends.s3boto3 import S3Boto3Storage

        proxies = {"https": "http://proxy.example.test:3128"}
        with override_settings(
            **NO_S3, AWS_S3_SIGNATURE_VERSION="s3v4", AWS_S3_ADDRESSING_STYLE="path", AWS_S3_PROXIES=proxies,
            COPIA_DESTINO="s3://copias/acme",
        ):
            guarda, dela, da_copia = (g.client_config for g in (get_media_storage(), S3Boto3Storage(), copia.destino()))
        for config in (guarda, dela, da_copia):
            self.assertEqual((config.signature_version, config.s3, config.proxies), ("s3v4", {"addressing_style": "path"}, proxies))
        self.assertEqual((guarda.connect_timeout, guarda.read_timeout), (arquivos.PARA_CONECTAR, arquivos.PARA_RESPONDER))
        # A cópia de segurança sobe inteira fora das páginas: espera o que a biblioteca espera.
        self.assertEqual((da_copia.connect_timeout, da_copia.read_timeout), (dela.connect_timeout, dela.read_timeout))

    def test_uma_abertura_que_comeca_no_fim_do_prazo_cabe_no_tempo_do_servidor(self):
        uma = arquivos.TENTATIVAS * arquivos.PARA_RESPONDER + 1  # entre uma e outra, a biblioteca espera até um segundo
        self.assertLess(arquivos.ABRIR_ATE + uma, 60)

    def test_o_que_e_falta_de_resposta(self):
        for erro, fora in (
            (FORA, True), (resposta(503), True), (resposta(403), False), (FileNotFoundError(), False),
            (protecao.ChaveErrada(), False), (PermissionError(), False),
        ):
            with self.subTest(repr(erro)):
                self.assertEqual(arquivos.nao_respondeu(erro), fora)


class ComVarios(PedidoPelaTela):
    def setUp(self):
        super().setUp()
        self.abertos, self.apagados = [], []

    def com(self, quantos, **campos):
        sol = self.solicitacao(centro_custo="Comercial", valor_total=quantos, **campos)
        sol.itens.all().delete()
        for i in range(quantos):
            item = ItemReembolso(solicitacao=sol, tipo_despesa="PASSAGENS", cod_despesa="1", descricao=f"gasto {i}", valor=1)
            item.anexo.save(f"n{i}.pdf", ContentFile(PDF))
        return sol

    def aprovado(self, quantos, **campos):
        return self.com(
            quantos, status=S.STATUS_AGUARDANDO_PAGAMENTO, status_gestor=S.STATUS_APROVADO,
            status_gestor_admin=S.STATUS_APROVADO, aprovado_por_gestor=self.chefe, **campos,
        )

    def falhar(self, erros, metodo="gravado"):
        """`erros`: {ordem da chamada: erro}, ou um erro para todas. Devolve a lista das chamadas."""
        chamadas, antes = [], getattr(arquivos.NoDisco, metodo)

        def falso(guarda, nome):
            chamadas.append(nome)
            erro = erros.get(len(chamadas)) if isinstance(erros, dict) else erros
            if erro:
                raise erro
            return antes(guarda, nome)

        self.enterContext(patch.object(arquivos.NoDisco, metodo, falso))
        return chamadas

    def no_fim_do_tempo(self):
        self.enterContext(patch.object(arquivos.NoDisco, "remoto", True))
        self.enterContext(patch.object(arquivos, "ABRIR_ATE", -1))


def textos(conteudo):
    return [" ".join(pagina.extract_text().split()) for pagina in PdfReader(BytesIO(conteudo)).pages]


class DocumentoTest(ComVarios):
    def ver(self, sol):
        resposta = self.entrar(self.financeiro).get(reverse("intra:reembolso_pdf", args=[sol.pk]))
        self.assertEqual(resposta.status_code, 200)
        return textos(resposta.content)[1:]

    def test_depois_da_primeira_falta_de_resposta_os_outros_viram_aviso(self):
        sol = self.aprovado(5)
        chamadas = self.falhar({2: FORA})
        with self.assertLogs("intra.pdf_reembolso", "ERROR"):
            paginas = self.ver(sol)
        self.assertEqual(len(chamadas), 2)
        self.assertEqual([comprovantes.SEM_RESPOSTA in p for p in paginas], [False, True, True, True, True])

    def test_arquivo_que_falta_ou_nao_abre_nao_tira_os_outros(self):
        for erro in (FileNotFoundError(), protecao.ChaveErrada(), resposta(403)):
            with self.subTest(repr(erro)):
                sol = self.aprovado(3)
                chamadas = self.falhar({2: erro})
                with self.assertLogs("intra.pdf_reembolso", "ERROR"):
                    paginas = self.ver(sol)
                self.assertEqual(len(chamadas), 3)
                self.assertEqual(["o arquivo não abriu agora" in p for p in paginas], [False, True, False])

    def test_para_assinar_recusa_na_primeira_falha(self):
        sol = self.aprovado(3)
        for erro in (FORA, FileNotFoundError()):
            chamadas = self.falhar({2: erro})
            with self.subTest(repr(erro)), self.assertLogs("intra.pdf_reembolso", "ERROR"), \
                    self.assertRaisesMessage(ComprovanteIndisponivel, "do item 2 não abriu"):
                gerar_pdf(sol, para_assinar=True)
            self.assertEqual(len(chamadas), 2)

    def test_no_fim_do_tempo_nao_comeca_outra_abertura(self):
        sol, chamadas = self.aprovado(3), self.falhar({})
        self.no_fim_do_tempo()
        paginas = self.ver(sol)
        self.assertEqual(["demoraram demais para abrir" in p for p in paginas], [True] * 3)
        with self.assertRaisesMessage(ComprovanteIndisponivel, "o tempo acabou no do item 1"):
            gerar_pdf(sol, para_assinar=True)
        self.assertEqual(chamadas, [])
        with patch.object(arquivos.NoDisco, "remoto", False):  # no disco, abrir não espera
            self.assertEqual(self.ver(sol), [""] * 3)

    def test_o_tempo_conta_desde_o_comeco_da_requisicao(self):
        sol, chamadas = self.aprovado(1), self.falhar({})
        antes = time.monotonic() - arquivos.ABRIR_ATE - 1
        self.assertLess(arquivos.ABRIR_ATE + 1, leitura_pdf.SEGUNDOS_NO_DOCUMENTO)
        with patch.object(arquivos.NoDisco, "remoto", True), self.assertRaises(ComprovanteIndisponivel):
            gerar_pdf(sol, para_assinar=True, comeco=antes)
        self.assertEqual(chamadas, [])


class RelatorioTest(ComVarios):
    def pedir(self):
        return self.entrar(self.financeiro).post(
            reverse("intra:dashboard_relatorio"), {"filtros": {"centro_custo": "Comercial"}}, content_type="application/json",
        )

    def test_sem_resposta_sai_numa_parte_so_e_diz_quantos_faltam(self):
        self.aprovado(3)
        self.aprovado(3)
        chamadas = self.falhar({2: FORA})

        def relogio():  # a espera pela resposta passa do tempo de uma parte
            return time.monotonic() + (relatorio_projeto.SEGUNDOS_POR_PARTE + 1 if len(chamadas) > 1 else 0)

        with patch.object(relatorio_projeto, "monotonic", relogio), self.assertLogs("intra.relatorio_projeto", "ERROR"):
            resposta = self.pedir()
        self.assertEqual((len(chamadas), resposta["X-Sem-Abrir"], resposta["X-Proximo"]), (2, "5", ""))
        self.assertEqual(" ".join(textos(resposta.content)).count(comprovantes.SEM_RESPOSTA), 5)

    def test_sem_resposta_e_com_pedidos_demais_o_resto_fica_para_a_proxima_parte(self):
        self.aprovado(3)
        chamadas = self.falhar({2: FORA})

        def relogio():
            return time.monotonic() + (arquivos.ABRIR_ATE + 1 if len(chamadas) > 1 else 0)

        with patch.object(relatorio_projeto, "monotonic", relogio), self.assertLogs("intra.relatorio_projeto", "ERROR"):
            resposta = self.pedir()
        self.assertEqual((len(chamadas), resposta["X-Sem-Abrir"], resposta["X-Proximo"]), (2, "1", "2"))

    def test_arquivo_que_falta_nao_tira_os_outros(self):
        self.aprovado(3)
        chamadas = self.falhar({1: FileNotFoundError()})
        with self.assertLogs("intra.relatorio_projeto", "ERROR"):
            resposta = self.pedir()
        self.assertEqual((len(chamadas), resposta["X-Sem-Abrir"]), (3, "1"))


class MeusDadosTest(ComVarios):
    def baixar(self):
        resposta = self.entrar(self.dono).post(reverse("intra:meus_dados_baixar"))
        pacote = zipfile.ZipFile(BytesIO(b"".join(resposta.streaming_content)))
        aviso = pacote.read("LEIA-ME.txt").decode() if "LEIA-ME.txt" in pacote.namelist() else ""
        return sum(nome.startswith("comprovantes/") for nome in pacote.namelist()), aviso

    def test_sem_resposta_nao_insiste_e_lista_os_que_faltam(self):
        self.com(4)
        chamadas = self.falhar({2: FORA})
        with self.assertLogs("intra.privacidade", "ERROR"):
            foram, aviso = self.baixar()
        self.assertEqual((foram, len(chamadas), aviso.count("comprovantes/")), (1, 2, 3))
        self.assertIn("Baixe de novo mais tarde", aviso)

    def test_arquivo_que_falta_nao_tira_os_outros(self):
        self.com(3)
        self.falhar({2: FileNotFoundError()})
        with self.assertLogs("intra.privacidade", "ERROR"):
            foram, aviso = self.baixar()
        self.assertEqual((foram, aviso.count("comprovantes/")), (2, 1))

    def test_no_fim_do_tempo_entrega_o_que_deu(self):
        self.com(2)
        chamadas = self.falhar({})
        self.no_fim_do_tempo()
        foram, aviso = self.baixar()
        self.assertEqual((foram, chamadas, aviso.count("comprovantes/")), (0, [], 2))


class FormularioTest(ComVarios):
    def linhas(self, *arquivos_novos):
        campos = {}
        for i, novo in enumerate(arquivos_novos):
            campos |= {
                f"tipo_despesa_{i}": "PASSAGENS", f"cod_despesa_{i}": "1", f"data_despesa_{i}": "2026-12-01",
                f"descricao_{i}": f"gasto {i}", f"valor_{i}": "1,00",
                f"anexo_{i}": SimpleUploadedFile("novo.pdf", PDF) if novo else None,
            }
        return campos

    def salvar(self, sol, *novos):
        return self.enviar(editar_id=sol.pk, acao="rascunho", **self.linhas(*novos))

    def nada_mudou(self, sol, resposta, antes):
        self.assertContains(resposta, "Não foi possível guardar os comprovantes agora")
        self.assertEqual(list(sol.itens.values_list("anexo", flat=True)), antes)

    def test_sem_resposta_ao_guardar_nao_tenta_apagar_os_que_subiram(self):
        sol = self.com(3, status=S.STATUS_RASCUNHO)
        antes = list(sol.itens.values_list("anexo", flat=True))
        for erro, apagou in ((FORA, 0), (resposta(403), 2)):
            guardar, subiram = arquivos.NoDisco._save, []

            def terceiro_falha(guarda, nome, conteudo):
                subiram.append(nome)
                if len(subiram) == 3:
                    raise erro
                return guardar(guarda, nome, conteudo)

            with self.subTest(repr(erro)), patch.object(arquivos.NoDisco, "_save", terceiro_falha), \
                    patch.object(arquivos.NoDisco, "delete") as apagar, self.assertLogs("intra.formulario", "ERROR"):
                self.nada_mudou(sol, self.salvar(sol, True, True, True), antes)
            self.assertEqual(apagar.call_count, apagou)

    def test_ao_apagar_os_que_subiram_para_na_primeira_falta_de_resposta(self):
        sol = self.com(3, status=S.STATUS_RASCUNHO)
        guardar, subiram = arquivos.NoDisco._save, []

        def terceiro_falha(guarda, nome, conteudo):
            subiram.append(nome)
            if len(subiram) == 3:
                raise resposta(403)
            return guardar(guarda, nome, conteudo)

        with patch.object(arquivos.NoDisco, "_save", terceiro_falha), self.assertLogs("intra.formulario", "ERROR"), \
                patch.object(arquivos.NoDisco, "delete", side_effect=FORA) as apagar:
            self.salvar(sol, True, True, True)
        apagar.assert_called_once()

    def test_no_fim_do_tempo_nao_mede_nem_guarda(self):
        sol = self.com(2, status=S.STATUS_RASCUNHO)
        antes = list(sol.itens.values_list("anexo", flat=True))
        self.no_fim_do_tempo()
        with patch.object(arquivos.NoDisco, "size") as medir, patch.object(arquivos.NoDisco, "_save") as guardar, \
                self.assertLogs("intra.formulario", "ERROR"):
            self.nada_mudou(sol, self.salvar(sol, None, True), antes)
        medir.assert_not_called()
        guardar.assert_not_called()

    def test_o_tempo_conta_desde_a_leitura_do_formulario(self):
        """Conferir os comprovantes também gasta o tempo da página."""
        agora = [0]

        def conferir(*args):
            agora[0] = arquivos.ABRIR_ATE + 1
            return {}

        with patch.object(arquivos.time, "monotonic", side_effect=lambda: agora[0]), patch.object(arquivos.NoDisco, "remoto", True), \
                patch("intra.formulario._comprovantes_recusados", conferir), self.assertLogs("intra.formulario", "ERROR"):
            resposta = self.enviar()
        self.assertContains(resposta, "Não foi possível guardar os comprovantes agora")
        self.assertFalse(S.objects.exists())

    def test_se_a_medida_ficou_sem_resposta_os_guardados_nao_sao_abertos(self):
        sol = self.com(3, status=S.STATUS_RASCUNHO)
        medidas, abertos = self.falhar(FORA, "size"), self.falhar({})
        with patch.object(formulario, "DEMORADO", 0), self.assertLogs("intra.formulario", "ERROR"):
            self.salvar(sol, None, None, True)
        self.assertEqual((len(medidas), abertos), (1, []))
        self.assertEqual(sol.itens.filter(anexo__contains="novo").count(), 1)  # guardar ainda foi tentado, e deu certo

    def test_os_guardados_deixam_de_ser_abertos_na_primeira_falta_de_resposta(self):
        sol = self.com(3, status=S.STATUS_RASCUNHO)
        guardados = {i: item.anexo for i, item in enumerate(sol.itens.all())}
        itens = [{"idx": str(i), "numero": i + 1} for i in range(4)]
        for erro, quantos in ((FORA, 1), (FileNotFoundError(), 3)):
            request = Mock(spec=["FILES"], FILES={"anexo_3": SimpleUploadedFile("b.pdf", PDF)})
            chamadas = self.falhar(erro)
            with self.subTest(repr(erro)), patch.object(formulario, "DEMORADO", 0):
                self.assertEqual(formulario._comprovantes_recusados(request, itens, guardados), {})
            self.assertEqual(len(chamadas), quantos)


class ApagarTest(ComVarios):
    def setUp(self):
        super().setUp()
        self.tentou = self.enterContext(patch.object(arquivos.NoDisco, "delete", side_effect=FORA))

    def so_um(self, quem, url, dados=None):
        self.tentou.reset_mock()
        with self.assertLogs("intra.privacidade", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            self.entrar(quem).post(url, dados or {})
        self.tentou.assert_called_once()

    def test_ao_excluir_um_pedido(self):
        sol = self.com(3)
        self.so_um(self.financeiro, reverse("intra:reembolso_admin_excluir", args=[sol.pk]))
        self.assertFalse(S.objects.exists())

    def test_ao_tirar_itens_do_pedido(self):
        sol = self.com(3, status=S.STATUS_RASCUNHO)
        self.so_um(self.dono, "/reembolso/", self.dados(editar_id=sol.pk, acao="rascunho"))
        self.assertEqual(sol.itens.count(), 1)

    def test_no_painel_varios_pedidos_dividem_a_mesma_espera(self):
        admin = self.pessoa("admin")
        admin.is_staff = admin.is_superuser = True
        admin.save()
        pedidos = [self.com(2), self.com(2)]
        self.so_um(admin, reverse("admin:intra_solicitacaoreembolso_changelist"), {
            "action": "delete_selected", "_selected_action": [p.pk for p in pedidos], "post": "yes",
        })
        sol = self.com(2)
        self.so_um(admin, reverse("admin:intra_solicitacaoreembolso_delete", args=[sol.pk]), {"post": "yes"})
        self.assertFalse(S.objects.exists())
        for _ in range(2):
            self.com(2, status=S.STATUS_RASCUNHO)
        self.so_um(admin, reverse("admin:auth_user_delete", args=[self.dono.pk]), {"post": "yes"})
        self.assertFalse(S.objects.exists())

    def test_ao_excluir_a_pessoa(self):
        for _ in range(2):
            self.com(2, status=S.STATUS_RASCUNHO)
        with self.assertLogs("intra.privacidade", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            privacidade.excluir(self.dono, self.financeiro)
        self.tentou.assert_called_once()

    def test_na_limpeza_todos_sao_tentados(self):
        ficaram = []
        sol = self.com(3)
        with self.assertLogs("intra.privacidade", "ERROR"), self.captureOnCommitCallbacks(execute=True):
            privacidade.apagar_pedido(sol, ficaram=ficaram)
        self.assertEqual((self.tentou.call_count, len(ficaram)), (3, 3))
