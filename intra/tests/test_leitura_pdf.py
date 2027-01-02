"""O PDF enviado é lido com um teto para o arquivo inteiro, e o PDF comum passa longe dele."""
import zlib
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from pypdf import PdfReader, PdfWriter, filters
from pypdf.generic import NameObject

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

    def recusa(self, conteudo, motivo=comprovantes.PDF_PESADO):
        for no_envio in (True, False):
            with self.assertRaisesMessage(comprovantes.Recusado, motivo):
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
        with patch.object(leitura_pdf, "SOBRA_DE_LEITURA", 300_000):  # 40 vezes 100 KB, num arquivo de 100 KB
            self.recusa(conteudo, comprovantes.PDF_COM_DEFEITO)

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

    def test_o_pypdf_devolve_cada_nome_com_os_mesmos_bytes(self):
        """Se cair ao atualizar o pypdf, ele mudou por dentro: veja `_nome_como_veio`, ou há imagem que some do documento."""
        cru = bytes(set(range(0x80, 0x100)))
        for nome in (b"#%02X" % byte * 2 for byte in range(1, 0x100)):
            self.assertEqual(self.ida_e_volta(nome), NameObject.unnumber(nome))
        for nome in (cru, "Imç".encode(), b"Im#E7\xe7", b"F1", b"A#20B#23#2F"):
            self.assertEqual(self.ida_e_volta(nome), NameObject.unnumber(nome))

    def test_nome_com_acento_nao_e_escrito_letra_por_letra_pelo_pypdf(self):
        escrever = Mock(side_effect=leitura_pdf._nome_como_veio.__defaults__[0])
        pronto = leitura_pdf._nome_como_veio(NameObject("/" + "a\xe7 " * 1000 + "\u20ac"), escrever)
        self.assertEqual(pronto, b"/" + b"a#E7#20" * 1000 + b"#E2#82#AC")
        self.assertEqual(escrever.call_count, 2)  # a barra e a letra que não cabe num byte

    def ida_e_volta(self, nome):
        saida = BytesIO()
        NameObject.read_from_stream(BytesIO(b"/" + nome + b" "), None).write_to_stream(saida)
        self.assertTrue(saida.getvalue().isascii())
        self.assertEqual(saida.getvalue()[:1], b"/")
        return NameObject.unnumber(saida.getvalue()[1:])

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

    def test_tempo_de_cada_lado(self):
        conteudo = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)])
        with patch.object(leitura_pdf, "SEGUNDOS_NO_ENVIO", -1):
            self.assertEqual(comprovantes.erro_do_arquivo(SimpleUploadedFile("nota.pdf", conteudo)), comprovantes.PDF_DEMOROU)
            self.assertTrue(comprovantes.em_pdf(conteudo, "nota.pdf"))  # no documento, a folga de quem já foi aceito
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", -1), self.assertRaises(comprovantes.Demorou):
            comprovantes.em_pdf(conteudo, "nota.pdf")
        self.assertGreater(leitura_pdf.SEGUNDOS_NO_DOCUMENTO, 1.5 * leitura_pdf.SEGUNDOS_NO_ENVIO)
        self.assertLess(leitura_pdf.SEGUNDOS_PARA_JUNTAR, 60)  # o servidor derruba o pedido

    def test_o_tempo_e_um_so_e_o_resto_recomeca_a_cada_arquivo(self):
        folha = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)])
        pesada = montar([CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO), b"[" + lista(5_000) * 2 + b"]"])
        with patch.object(leitura_pdf.time, "monotonic", return_value=0) as relogio:
            conta = comprovantes.conta_do_envio()
            for _ in range(3):  # juntas passariam do trabalho de uma
                self.assertTrue(comprovantes._paginas_do_pdf(pesada, conta=conta))
            relogio.return_value = leitura_pdf.SEGUNDOS_NO_ENVIO + 1
            with patch.object(leitura_pdf, "Leitor", side_effect=AssertionError("abriu depois do tempo")):
                with self.assertRaises(comprovantes.Demorou):
                    comprovantes._paginas_do_pdf(folha, conta=conta)

    def relogio_que_para_na_primeira(self):
        """O tempo acaba enquanto o primeiro fluxo abre. Devolve a lista com um item para cada fluxo aberto."""
        relogio = self.enterContext(patch.object(leitura_pdf.time, "monotonic", return_value=0))
        abertos, abrir = [], filters.decompress

        def contar(dados):
            abertos.append(1)
            relogio.return_value = 1_000
            return abrir(dados)

        self.enterContext(patch.object(filters, "decompress", contar))
        return abertos

    def test_sem_tempo_nao_abre_o_grupo_seguinte_nem_ao_refazer_a_tabela(self):
        abertos = self.relogio_que_para_na_primeira()
        grupos = [fluxo(b"/Type/ObjStm/N 1/First 5/Filter/FlateDecode", zlib.compress(b"%d 0 9" % (90 + i))) for i in range(4)]
        inteiro = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO), *grupos])
        sem_tabela = inteiro[:inteiro.rindex(b"startxref")] + b"startxref\n7\n%%EOF"
        with self.assertRaises(comprovantes.Demorou):
            comprovantes._paginas_do_pdf(sem_tabela)
        self.assertEqual(len(abertos), 1)

    def test_escrever_tambem_olha_o_tempo(self):
        with patch.object(leitura_pdf.time, "monotonic", return_value=0) as relogio:
            saida = leitura_pdf.Saida(comprovantes.conta_do_envio())
            saida.write(b"x" * 20_000)
            relogio.return_value = 1_000
            with self.assertRaises(leitura_pdf.LimitReachedError):
                saida.write(b"x" * 20_000)
            with self.assertRaises(leitura_pdf.LimitReachedError):
                for _ in range(100):
                    saida.write(b"x")

    def test_limite_engolido_no_caminho_ainda_recusa(self):
        escrever = PdfWriter.write

        def engolir(quem, saida):
            escrever(quem, saida)
            try:
                saida.conta.gastar(10**9)
            except leitura_pdf.LimitReachedError:
                pass

        with patch.object(PdfWriter, "write", engolir):
            self.recusa(montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)]))

    def _grupo(self, dicionario, dados):
        """Um PDF em que o objeto 5 está no grupo dado."""
        conteudo = montar([CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO)], [b"0"])
        return self._com_outro_grupo(conteudo, fluxo(b"/Type/ObjStm" + dicionario, dados), 6)

    def test_preditor_repetido_ou_de_linha_estreita(self):
        def com_preditor(dados, colunas):
            linhas = [dados[i:i + colunas].ljust(colunas) for i in range(0, len(dados), colunas)]
            return zlib.compress(b"".join(b"\0" + linha for linha in linhas))

        um = b"<</Predictor 12/Columns %d>>"
        conteudo = self._grupo(b"/N 1/First 4/Filter/FlateDecode/DecodeParms" + um % 4, com_preditor(b"5 0 [7]", 4))
        pronta = PdfReader(BytesIO(comprovantes._paginas_do_pdf(conteudo))).pages[0]
        self.assertEqual(pronta["/Resources"]["/X"], [7])
        self.recusa(self._grupo(b"/N 1/First 4/Filter/FlateDecode/DecodeParms" + um % 1, com_preditor(b"5 0 [7]", 1)))
        base = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)]) + b"\n"
        tabela = int(base.rsplit(b"startxref\n", 1)[1].split()[0])
        for colunas, passa in ((7, True), (1, False)):  # a tabela do arquivo também
            dic = b"/Type/XRef/W[1 4 2]/Index[9 1]/Size 10/Root 1 0 R/Prev %d/Filter/FlateDecode/DecodeParms" % tabela + um % colunas
            nova = base + b"9 0 obj\n%s\nendobj\nstartxref\n%d\n%%%%EOF" % (
                fluxo(dic, com_preditor(b"\x01" + len(base).to_bytes(4, "big") + b"\0\0", colunas)), len(base),
            )
            self.assertTrue(comprovantes._paginas_do_pdf(nova)) if passa else self.recusa(nova)
        # Sem a tabela, o pypdf abre os grupos por conta própria para refazê-la.
        for colunas, passa in ((4, True), (1, False)):
            grupo = fluxo(b"/Type/ObjStm/N 1/First 4/Filter/FlateDecode/DecodeParms" + um % colunas, com_preditor(b"5 0 [7]", colunas))
            inteiro = montar([CATALOGO, paginas(), PAGINA % b"/Resources<</X 5 0 R>>", fluxo(b"", DESENHO), b"0", grupo])
            sem_tabela = inteiro[:inteiro.rindex(b"startxref")] + b"startxref\n7\n%%EOF"
            self.assertTrue(comprovantes._paginas_do_pdf(sem_tabela)) if passa else self.recusa(sem_tabela)
            with patch.object(filters, "decompress", side_effect=filters.decompress) as abrir:
                try:
                    comprovantes._paginas_do_pdf(sem_tabela)
                except comprovantes.Recusado:
                    pass
            self.assertEqual(abrir.called, passa)
        with patch.dict(leitura_pdf.LIMITES, {"zlib_maximum_output_length": 5}):  # o pypdf esconde este erro dentro de outro
            self.recusa(nova.replace(um % 1, um % 7))
        dois = b"/N 1/First 4/Filter[/FlateDecode/FlateDecode]/DecodeParms[%s%s]" % (um % 4, um % 4)
        self.recusa(self._grupo(dois, com_preditor(com_preditor(b"5 0 [7]", 4), 4)))

    def test_filtro_antigo_por_cima_de_outro_em_grupo(self):
        dados = zlib.compress(b"5 0 [7]")
        for nome, passa in ((b"/ASCIIHexDecode", True), (b"/LZWDecode", False), (b"/RunLengthDecode", False)):
            with self.subTest(nome):
                conteudo = self._grupo(b"/N 1/First 4/Filter[%s/FlateDecode]" % nome, dados.hex().encode() + b">")
                self.assertTrue(comprovantes._paginas_do_pdf(conteudo)) if passa else self.recusa(conteudo)

    def test_refazer_a_tabela_nao_cobra_cada_objeto_duas_vezes(self):
        inteiro = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO), *[b"[%s]" % (b"1 " * 50)] * 200])
        ler, sobra = leitura_pdf.read_object, []

        def mais_caro(stream, leitor):
            leitor.conta.gastar(20)
            leitor.conta.bytes -= 1_000
            return ler(stream, leitor)

        for espiar in (ler, mais_caro):
            conta = comprovantes.conta_do_envio()
            with patch.object(leitura_pdf, "read_object", side_effect=espiar) as lidos:
                comprovantes._paginas_do_pdf(inteiro[:inteiro.rindex(b"startxref")] + b"startxref\n7\n%%EOF", conta=conta)
            self.assertGreater(lidos.call_count, 200)
            sobra.append((conta.resta, conta.bytes))
        self.assertEqual(sobra[0], sobra[1])

    def test_soma_dos_grupos_abertos_e_o_que_fica_na_memoria(self):
        quantos, cheio = 8, b" " * 50_000
        grupos = [
            fluxo(b"/Type/ObjStm/N 1/First 5/Filter/FlateDecode", zlib.compress(b"%d 0 " % (20 + i) + b"9" + cheio)) for i in range(quantos)
        ]
        usa = b"/Resources<</X[%s]>>" % b"".join(b"%d 0 R " % (20 + i) for i in range(quantos))
        objetos = [CATALOGO, paginas(), PAGINA % usa, fluxo(b"", DESENHO), *grupos]
        base = montar(objetos) + b"\n"
        tabela = int(base.rsplit(b"startxref\n", 1)[1].split()[0])
        entradas = b"".join(b"\x02" + (5 + i).to_bytes(4, "big") + b"\0\0" for i in range(quantos))
        dic = b"/Type/XRef/W[1 4 2]/Index[20 %d]/Size 40/Root 1 0 R/Prev %d" % (quantos, tabela)
        conteudo = base + b"39 0 obj\n%s\nendobj\nstartxref\n%d\n%%%%EOF" % (fluxo(dic, entradas), len(base))
        with leitura_pdf.limites(), leitura_pdf.Leitor(conteudo, comprovantes.conta_do_envio()) as leitor:
            self.assertEqual([x.get_object() for x in leitor.pages[0]["/Resources"]["/X"]], [9] * quantos)
            self.assertEqual({leitor.get_object(5 + i).decoded_self for i in range(quantos)}, {None})
        with patch.object(leitura_pdf, "MAIOR_ABERTO", 300_000):  # cada um cabe, a soma não
            self.recusa(conteudo)

    def test_pdf_cortado_ou_estragado(self):
        inteiro = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", DESENHO)])
        self.recusa(inteiro[:len(inteiro) // 3], comprovantes.PDF_COM_DEFEITO)
        grande = montar([CATALOGO, paginas(), PAGINA % b"", fluxo(b"", b"x" * 300_000)]).replace(b"/Length 300000", b"/Length 200000")
        with patch.object(leitura_pdf, "SOBRA_DE_LEITURA", 200_000):  # dois defeitos: o tamanho errado e a tabela perdida
            self.assertTrue(comprovantes._paginas_do_pdf(grande[:grande.rindex(b"startxref")] + b"startxref\n7\n%%EOF"))
        ruim = b"\0" * 30_000  # não é um fluxo comprimido, e o pypdf tenta salvá-lo byte a byte
        with patch.dict(leitura_pdf.LIMITES, {"zlib_maximum_recovery_input_length": 20_000}):
            self.recusa(self._grupo(b"/N 1/First 4/Filter/FlateDecode", ruim))
        self.assertEqual(leitura_pdf.LIMITES["zlib_maximum_recovery_input_length"], 200_000)

    def test_cabecalho_do_grupo(self):
        zero = PdfReader(BytesIO(comprovantes._paginas_do_pdf(self._grupo(b"/N 1/First 4", b"5\x000\x00[7]")))).pages[0]
        self.assertEqual(zero["/Resources"]["/X"], [7])  # o byte zero também separa
        for quantos in (-1, leitura_pdf.MAIS_OBJETOS + 1):
            self.recusa(self._grupo(b"/N %d/First 4" % quantos, b"5 0 [7]"))
        lixo = b"5 0 " + b"x " * 5_000  # cortado antes do /N: não vira milhares de pedaços nem erro
        self.assertEqual(len(leitura_pdf.numeros_do_cabecalho(lixo, 1)), 3)
        sobra = comprovantes._paginas_do_pdf(self._grupo(b"/N 1/First %d" % len(lixo), lixo + b"[7]"))
        self.assertEqual(PdfReader(BytesIO(sobra)).pages[0]["/Resources"]["/X"], [7])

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
