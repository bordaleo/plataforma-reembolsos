"""O PDF enviado é lido com um teto para o arquivo inteiro, e o PDF comum passa longe dele."""
import zlib
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from pypdf import PdfReader, PdfWriter

from base import settings
from intra import comprovantes, leitura_pdf

CATALOGO = b"<</Type/Catalog/Pages 2 0 R>>"
PAGINA = b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R%s>>"
DESENHO = b"0 0 9 9 re f"


def fluxo(dicionario, dados):
    return b"<<%s/Length %d>>\nstream\n%s\nendstream" % (dicionario, len(dados), dados)


def paginas(quantas=1, herdado=b""):
    return b"<</Type/Pages%s/Kids[%s]/Count %d>>" % (herdado, b"3 0 R " * quantas, quantas)


def montar(objetos, em_grupo=()):
    """Um PDF 1.5. `objetos` são os números 1, 2, 3...; os de `em_grupo` vêm depois, num grupo comprimido."""
    saida, entradas = BytesIO(), [(0, 0, 0)]
    saida.write(b"%PDF-1.5\n")
    grupo = len(objetos) + len(em_grupo) + 1
    if em_grupo:
        cabecalho, corpo = b"", b""
        for i, membro in enumerate(em_grupo):
            cabecalho += b"%d %d " % (len(objetos) + 1 + i, len(corpo))
            corpo += membro + b" "
        dados = zlib.compress(cabecalho + corpo)
        dic = b"/Type/ObjStm/N %d/First %d/Filter/FlateDecode" % (len(em_grupo), len(cabecalho))
    for numero, objeto in enumerate(objetos, 1):
        entradas.append((1, saida.tell(), 0))
        saida.write(b"%d 0 obj\n%s\nendobj\n" % (numero, objeto))
    if em_grupo:
        entradas += [(2, grupo, i) for i in range(len(em_grupo))]
        entradas.append((1, saida.tell(), 0))
        saida.write(b"%d 0 obj\n%s\nendobj\n" % (grupo, fluxo(dic, dados)))
    tabela = b"".join(bytes([a]) + b.to_bytes(4, "big") + c.to_bytes(2, "big") for a, b, c in entradas)
    inicio = saida.tell()
    dic = b"/Type/XRef/W[1 4 2]/Size %d/Root 1 0 R" % len(entradas)
    saida.write(b"%d 0 obj\n%s\nendobj\nstartxref\n%d\n%%%%EOF" % (len(entradas), fluxo(dic, tabela), inicio))
    return saida.getvalue()


def lista(quantos):
    return b"[" + b"0 " * quantos + b"]"


class ValoresTest(SimpleTestCase):
    def test_teto_de_verdade_deixa_passar_o_relatorio_e_para_o_abuso(self):
        objetos = [CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)]
        self.assertTrue(comprovantes._paginas_do_pdf(montar(objetos, [b"[" + lista(90_000) * 4 + b"]"]), no_envio=True))
        # Sem o relógio, quem para o abuso é a contagem.
        with patch.object(leitura_pdf, "SEGUNDOS_NO_ENVIO", 600):
            with self.assertRaisesMessage(comprovantes.Recusado, comprovantes.PDF_PESADO):
                comprovantes._paginas_do_pdf(montar(objetos, [b"[" + lista(90_000) * 20 + b"]"]), no_envio=True)


class TetoTest(SimpleTestCase):
    def setUp(self):
        self.enterContext(patch.object(leitura_pdf, "MAIOR_TRABALHO", 60_000))

    def recusa(self, conteudo):
        for no_envio in (True, False):
            with self.assertRaisesMessage(comprovantes.Recusado, comprovantes.PDF_PESADO):
                comprovantes._paginas_do_pdf(conteudo, no_envio)

    def test_pdf_comum_passa(self):
        folha = PAGINA % b"/Resources<</X 5 0 R>>"
        solto = montar([CATALOGO, paginas(3), folha, fluxo(b"", DESENHO), lista(50)])
        em_grupo = montar([CATALOGO, paginas(3), folha, fluxo(b"", DESENHO)], [lista(50)])
        for conteudo in (solto, em_grupo):
            prontas = PdfReader(BytesIO(comprovantes._paginas_do_pdf(conteudo))).pages
            self.assertEqual(len(prontas), 3)
            self.assertEqual(prontas[2]["/Contents"].get_data(), DESENHO)
            self.assertEqual(len(prontas[2]["/Resources"]["/X"]), 50)

    def test_zero_e_vazio_num_grupo_nao_viram_nulo(self):
        usa = b"/Resources<</Zero 5 0 R/Lista 6 0 R/Dic 7 0 R>>"
        objetos = [CATALOGO, paginas(), PAGINA % usa, fluxo(b"", DESENHO)]
        pronta = comprovantes._paginas_do_pdf(montar(objetos, [b"0", b"[]", b"<<>>"]))
        recursos = PdfReader(BytesIO(pronta)).pages[0]["/Resources"]
        self.assertEqual([recursos["/Zero"], recursos["/Lista"], recursos["/Dic"]], [0, [], {}])

    def test_soma_das_listas(self):
        objetos = [CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)]
        muitas = b"[" + lista(5_000) * 10 + b"]"
        self.recusa(montar([*objetos, muitas]))
        self.recusa(montar(objetos, [muitas]))

    def test_objetos_de_um_grupo_um_por_cima_do_outro(self):
        """Cada objeto começa dentro do anterior: ler todos custa muito mais que o tamanho do grupo."""
        quantos = 60
        cabecalho = b"".join(b"%d %d " % (5 + i, i) for i in range(quantos))
        grupo = fluxo(
            b"/Type/ObjStm/N %d/First %d" % (quantos, len(cabecalho)),
            cabecalho + b"[" * quantos + b"0 " * 2_000 + b"]" * quantos,
        )
        usa = b"/Resources<</X[%s]>>" % b"".join(b"%d 0 R " % (5 + i) for i in range(quantos))
        conteudo = montar([CATALOGO, paginas(), PAGINA % usa, fluxo(b"", DESENHO)], [b"0"] * quantos)
        # O grupo novo entra no fim, e a tabela antiga continua apontando os objetos para o mesmo número de grupo.
        self.recusa(self._com_outro_grupo(conteudo, grupo, 5 + quantos))

    def _com_outro_grupo(self, conteudo, grupo, numero):
        base = conteudo + b"\n"
        lugar, tabela = len(base), int(conteudo.rsplit(b"startxref\n", 1)[1].split()[0])
        base += b"%d 0 obj\n%s\nendobj\n" % (numero, grupo)
        entrada = b"\x01" + lugar.to_bytes(4, "big") + b"\0\0"
        dic = b"/Type/XRef/W[1 4 2]/Index[%d 1]/Size %d/Root 1 0 R/Prev %d" % (numero, numero + 2, tabela)
        return base + b"%d 0 obj\n%s\nendobj\nstartxref\n%d\n%%%%EOF" % (numero + 1, fluxo(dic, entrada), len(base))

    def test_o_que_cada_pagina_repete(self):
        herdado = montar([CATALOGO, paginas(300, b"/Resources<</X %s>>" % lista(500)), PAGINA % b"", fluxo(b"", DESENHO)])
        self.recusa(herdado)
        texto = b"/Resources<</X<%s>>>" % (b"FF" * 2_000)
        self.recusa(montar([CATALOGO, paginas(300, texto), PAGINA % b"", fluxo(b"", DESENHO)]))
        for tipo in (b"Stamp", b"Link"):  # o link não vai para o documento, mas é lido em cada página
            self.recusa(montar([
                CATALOGO, paginas(300), PAGINA % b"/Annots 5 0 R", fluxo(b"", DESENHO),
                b"[" + b"6 0 R " * 500 + b"]", b"<</Subtype/%s/Rect[0 0 1 1]>>" % tipo,
            ]))

    def test_texto_custa_pelo_tamanho(self):
        objetos = [CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)]
        self.recusa(montar(objetos, [b"<" + b"FF" * 500_000 + b">"]))

    def test_fluxos_sobre_os_mesmos_bytes(self):
        quantos, dados = 40, b"x" * 100_000
        usa = b"/Resources<</X[%s]>>" % b"".join(b"%d 0 R " % (5 + i) for i in range(quantos))
        cabecas = [b"%d 0 obj\n<</Length %06d>>\nstream\n" % (5 + i, 0) for i in range(quantos)]
        saida = montar([CATALOGO, paginas(), PAGINA % usa, fluxo(b"", DESENHO)])
        base, tabela = saida + b"\n", int(saida.rsplit(b"startxref\n", 1)[1].split()[0])
        lugares, fim = [], len(base) + sum(map(len, cabecas)) + len(dados)
        for i in range(quantos):
            lugares.append(len(base))
            depois = len(base) + len(cabecas[i])
            base += b"%d 0 obj\n<</Length %06d>>\nstream\n" % (5 + i, fim - depois)
        base += dados + b"\nendstream\nendobj\n"
        entradas = b"".join(b"\x01" + x.to_bytes(4, "big") + b"\0\0" for x in lugares)
        dic = b"/Type/XRef/W[1 4 2]/Index[5 %d]/Size %d/Root 1 0 R/Prev %d" % (quantos, 6 + quantos, tabela)
        conteudo = base + b"%d 0 obj\n%s\nendobj\nstartxref\n%d\n%%%%EOF" % (5 + quantos, fluxo(dic, entradas), len(base))
        self.assertTrue(comprovantes._paginas_do_pdf(conteudo))
        with patch.object(leitura_pdf, "MAIOR_FLUXO", 300_000):  # 40 vezes 100 KB, num arquivo de 100 KB
            self.recusa(conteudo)

    def test_tabela_com_objetos_demais(self):
        conteudo = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)])
        with patch.object(leitura_pdf, "MAIS_OBJETOS", 3), self.assertRaises(comprovantes.Recusado):
            comprovantes._paginas_do_pdf(conteudo)

    def test_grupo_que_pede_a_si_mesmo(self):
        objetos = [CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)]
        volta = montar(objetos, [b"<</Length 6 0 R>>\nstream\nabc\nendstream", b"3"])
        with self.assertRaisesMessage(comprovantes.Recusado, comprovantes.PDF_COM_DEFEITO) as erro:
            comprovantes._paginas_do_pdf(volta)
        self.assertNotIsInstance(erro.exception.__cause__, RecursionError)

    def test_defeito_no_pdf_nao_enche_o_log(self):
        self.assertEqual(settings.LOGGING["loggers"]["pypdf"]["level"], "ERROR")  # o pypdf avisa a cada defeito

    def test_paginas_demais(self):
        with patch.object(comprovantes, "MAIS_PAGINAS_DE_PDF", 3):
            for quantas, passa in ((3, True), (4, False)):
                conteudo = montar([CATALOGO, paginas(quantas), PAGINA % b"", fluxo(b"", DESENHO)])
                self.assertTrue(comprovantes._paginas_do_pdf(conteudo))  # o que já estava guardado continua no documento
                if passa:
                    self.assertTrue(comprovantes._paginas_do_pdf(conteudo, no_envio=True))
                else:
                    with self.assertRaisesMessage(comprovantes.Recusado, "tem 4 páginas, e o limite é 3"):
                        comprovantes._paginas_do_pdf(conteudo, no_envio=True)

    def test_tempo_do_processador(self):
        conteudo = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)])
        with patch.object(leitura_pdf, "SEGUNDOS_NO_ENVIO", -1):
            self.assertEqual(comprovantes.erro_do_arquivo(SimpleUploadedFile("nota.pdf", conteudo)), comprovantes.PDF_PESADO)
            self.assertTrue(comprovantes.em_pdf(conteudo, "nota.pdf"))  # no documento, a folga de quem já foi aceito
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", -1), self.assertRaises(comprovantes.Recusado):
            comprovantes.em_pdf(conteudo, "nota.pdf")
        self.assertGreater(leitura_pdf.SEGUNDOS_NO_DOCUMENTO, 2 * leitura_pdf.SEGUNDOS_NO_ENVIO)

    def test_fluxo_que_abre_enorme(self):
        grupo = montar([CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)], [b" " * 50_000 + b"0"])
        self.assertTrue(comprovantes._paginas_do_pdf(grupo))
        with patch.dict(leitura_pdf.LIMITES, {"zlib_maximum_output_length": 20_000}):
            self.recusa(grupo)

    def test_pdf_cifrado_sem_senha_continua_abrindo(self):
        saida = PdfWriter(BytesIO(montar([CATALOGO, paginas(2), PAGINA % b"", fluxo(b"", DESENHO)])))
        saida.encrypt("", "dono", algorithm="AES-256")
        cifrado = BytesIO()
        saida.write(cifrado)
        prontas = PdfReader(BytesIO(comprovantes._paginas_do_pdf(cifrado.getvalue()))).pages
        self.assertEqual([p["/Contents"].get_data() for p in prontas], [DESENHO, DESENHO])
