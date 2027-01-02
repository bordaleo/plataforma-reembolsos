"""Todo comprovante aceito aparece no documento, e o aviso de assinatura diz o que aconteceu."""
import gc
import itertools
import re
import struct
import time
import warnings
from io import BytesIO
from unittest.mock import Mock, patch

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageChops
from PIL.TiffImagePlugin import TiffImageFile
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, RectangleObject, read_object,
)

from intra import assinaturas, comprovantes, docusign_integration, formulario, leitura_pdf, pedido_assinatura, protecao, situacao
from intra.models import ItemReembolso, RegraUsuario
from intra.pedido_assinatura import _get_status_assinatura_docusign_parallel, _guardar_status_docusign
from intra.pdf_reembolso import _juntar, ComprovanteIndisponivel, FALTOU_TEMPO, gerar_pdf

from .base import PDF, S, BaseReembolso, pdf
from .test_assinatura import BaseAssinatura
from .test_edicao_do_financeiro import Edicao

SO_O_UM = "No documento não aparece o comprovante do item 1."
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

    def test_pdf_com_as_paginas_ligadas_por_links_entra_inteiro(self):
        saida = PdfWriter()
        folhas = [saida.add_blank_page(200, 200) for _ in range(400)]
        for folha, outra in zip(folhas, folhas[1:] + folhas[:1]):
            alvo = ArrayObject([outra.indirect_reference, NameObject("/Fit")])
            folha[NameObject("/Annots")] = ArrayObject([
                saida._add_object(DictionaryObject({
                    NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                    NameObject("/P"): folha.indirect_reference, NameObject("/Dest"): alvo,
                }))
            ])
        com_links = BytesIO()
        saida.write(com_links)
        self.assertEqual(self.erro(com_links.getvalue()), "")
        prontas = paginas(comprovantes.em_pdf(com_links.getvalue(), "manual"))
        self.assertEqual(len(prontas), 400)
        self.assertNotIn("/Annots", prontas[0])

    def test_imagem_com_acento_no_nome_interno_aparece(self):
        saida = BytesIO()
        folha = comprovantes.canvas.Canvas(saida, pageCompression=0)
        folha.drawImage(comprovantes.ImageReader(BytesIO(imagem("PNG"))), 0, 0)
        folha.save()
        original = saida.getvalue()
        self.assertIn(b"/FormXob", original)
        for interno in (b"Zy\xe7#E7b", b"Zyx\xc3\xa7bb", b"Zyabcde"):  # do mesmo tamanho, para a tabela do PDF continuar certa
            with self.subTest(interno):
                pronto = comprovantes.em_pdf(original.replace(b"FormXob", interno), "nota")
                junto = _juntar([pronto], comprovantes.conta_do_documento())
                nomes = [NameObject.unnumber(nome) for nome in re.findall(rb"/(Zy[^\s/]+)", junto)]
                self.assertEqual(len(nomes), 2)  # na lista da página e no desenho dela
                self.assertEqual(nomes[0], nomes[1])

    def test_nome_comprido_quebra_em_linhas_e_a_foto_cede_altura(self):
        nome = "Comprovante de hospedagem do encontro regional " * 4 + "W" * 90 + " fim.png"
        alta, textos, fotos = imagem("PNG", tamanho=(60, 2000)), [], []
        escrever, desenhar = comprovantes.canvas.Canvas.drawString, comprovantes.canvas.Canvas.drawImage

        def texto(c, x, y, linha):
            textos.append((linha, y))
            self.assertLessEqual(x + c.stringWidth(linha), comprovantes.A4[0] - 20 * comprovantes.mm + 1, linha)
            escrever(c, x, y, linha)

        def foto(c, imagem, x, y, width, height):
            fotos.append((y, width, height))
            return desenhar(c, imagem, x, y, width=width, height=height)

        with patch.object(comprovantes.canvas.Canvas, "drawString", texto), \
                patch.object(comprovantes.canvas.Canvas, "drawImage", foto):
            comprovantes.em_pdf(alta, "curto.png")
            comprovantes.em_pdf(alta, nome)
            (curto, no_alto), *linhas = textos
            (base, _, altura), (base_do_longo, largura_do_longo, altura_do_longo) = fotos
            self.assertEqual((curto, no_alto), ("Anexo: curto.png", comprovantes.A4[1] - 20 * comprovantes.mm))
            self.assertGreater(len(linhas), 2)
            self.assertEqual("".join(linha for linha, _ in linhas).replace(" ", ""), f"Anexo:{nome}".replace(" ", ""))
            self.assertEqual(linhas[0][1], no_alto)
            self.assertTrue(all(de_cima - y > 10 for (_, de_cima), (_, y) in zip(linhas, linhas[1:])))  # uma abaixo da outra
            desceu = no_alto - linhas[-1][1]
            self.assertAlmostEqual(altura - altura_do_longo, desceu, 3)
            self.assertAlmostEqual(base_do_longo, base, 3)
            self.assertAlmostEqual(altura_do_longo / largura_do_longo, 2000 / 60, 3)
            textos.clear()
            comprovantes.aviso_em_pdf(nome, comprovantes.COM_DEFEITO)
        self.assertEqual(textos[:-2], linhas)
        self.assertLess(textos[-2][1], linhas[-1][1] - 20)
        self.assertLess(textos[-1][1], textos[-2][1] - 10)

    def test_carimbo_e_campo_preenchido_continuam_na_pagina(self):
        saida = PdfWriter()
        folha, outra = saida.add_blank_page(200, 200), saida.add_blank_page(200, 200)
        folha[NameObject("/Rotate")] = NumberObject(90)
        marcas = ArrayObject()
        for tipo in ("/Stamp", "/Widget"):
            desenho = DecodedStreamObject()
            desenho.set_data(b"0 0 9 9 re f % " + tipo.encode())
            desenho.update({NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): RectangleObject((0, 0, 9, 9))})
            marcas.append(saida._add_object(DictionaryObject({
                NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject(tipo),
                NameObject("/Rect"): RectangleObject((10, 10, 50, 50)), NameObject("/P"): outra.indirect_reference,
                NameObject("/AP"): DictionaryObject({NameObject("/N"): saida._add_object(desenho)}),
            })))
        folha[NameObject("/Annots")] = saida._add_object(marcas)  # a lista também pode vir por referência
        original = BytesIO()
        saida.write(original)
        pronta = paginas(comprovantes.em_pdf(original.getvalue(), "formulario"))[0]
        self.assertEqual(pronta.rotation, 90)
        prontas = [marca.get_object() for marca in pronta["/Annots"]]
        for marca, tipo in zip(prontas, (b"/Stamp", b"/Widget"), strict=True):
            self.assertEqual(marca["/Subtype"], "/Stamp")  # fora do formulário, o leitor não desenha o campo
            self.assertIn(tipo, marca["/AP"]["/N"].get_data())
            self.assertNotIn("/P", marca)

    def test_formulario_preenchido_mostra_o_valor(self):
        saida = BytesIO()
        folha = comprovantes.canvas.Canvas(saida)
        folha.acroForm.textfield(name="valor", value="R$ 1.234,56", x=100, y=500, width=200)
        folha.acroForm.checkbox(name="pago", checked=True, x=100, y=400)
        folha.showPage()
        folha.save()
        campo, caixa = (m.get_object() for m in paginas(comprovantes.em_pdf(saida.getvalue(), "recibo"))[0]["/Annots"])
        self.assertIn(b"1.234,56", campo["/AP"]["/N"].get_data())
        self.assertIn(caixa["/AS"], caixa["/AP"]["/N"])
        self.assertEqual((campo["/Subtype"], caixa["/Subtype"]), ("/Stamp", "/Stamp"))

    def test_campo_sem_desenho_para_o_estado_de_agora_sai(self):
        """Sem desenho, há leitor que põe um carimbo inventado no lugar."""
        casos = {
            "desmarcada": ("<</N<</Yes {}>>>>", "/Off", False), "marcada": ("<</N<</Yes {}>>>>", "/Yes", True),
            "sem estado": ("<</N<</Yes {}>>>>", None, False), "vazio": ("<<>>", None, False),
            "nulo": ("<</N null>>", None, False), "so ao apertar": ("<</D {}>>", None, False), "texto": ("<</N {}>>", None, True),
        }
        for nome, (forma, estado, fica) in casos.items():
            with self.subTest(nome):
                saida = PdfWriter()
                folha = saida.add_blank_page(200, 200)
                desenho = DecodedStreamObject()
                desenho.set_data(b"0 0 9 9 re f")
                desenho.update({NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): RectangleObject((0, 0, 9, 9))})
                ref = saida._add_object(desenho)
                marca = DictionaryObject({
                    NameObject("/Subtype"): NameObject("/Widget"), NameObject("/Rect"): RectangleObject((10, 10, 50, 50)),
                    NameObject("/AP"): read_object(BytesIO(forma.format(f"{ref.idnum} 0 R").encode()), saida),
                })
                if estado:  # num objeto à parte, como alguns programas escrevem
                    marca[NameObject("/AS")] = saida._add_object(NameObject(estado))
                folha[NameObject("/Annots")] = ArrayObject([saida._add_object(marca)])
                original = BytesIO()
                saida.write(original)
                pronta = paginas(comprovantes.em_pdf(original.getvalue(), "formulario"))[0]
                self.assertEqual("/Annots" in pronta, fica)

    def test_limites_de_tamanho(self):
        with patch.object(comprovantes, "MAIOR_ARQUIVO_MB", 0):
            self.assertIn("passa de", self.erro(PDF))
        with patch.object(comprovantes, "MAIOR_IMAGEM", 100):
            self.assertIn("grande demais", self.erro(imagem("PNG")))
            self.assertEqual(self.erro(imagem("JPEG")), "")  # a foto abre reduzida e tem o limite dela
        with patch.object(comprovantes, "MAIOR_FOTO", 100):
            self.assertIn("grande demais", self.erro(imagem("JPEG")))
        with patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            self.assertIn("grande demais", self.erro(imagem("PNG")))

    def test_limite_do_que_a_imagem_ocupa_aberta(self):
        uma_faixa = imagem("TIFF", compression="tiff_adobe_deflate", tiffinfo={278: 30})
        virada = imagem("TIFF", compression="tiff_adobe_deflate", tiffinfo={278: 1, 274: 6})
        casos = (  # o que passa e o que não passa em 6 mil bytes, com os mesmos 1.200 pontos
            ("PNG", imagem("PNG"), imagem("WEBP")), ("JPEG", imagem("JPEG"), imagem("JPEG", progressive=True)),
            ("TIFF", imagem("TIFF", compression="tiff_adobe_deflate", tiffinfo={278: 1}), uma_faixa),
            ("virada", imagem("TIFF", "L", tiffinfo={274: 6}), virada),
        )
        for nome, passa, nao_passa in casos:
            with self.subTest(nome), patch.object(comprovantes, "MAIOR_MEMORIA", 6_000):
                self.assertEqual(self.erro(passa), "")
                self.assertIn("grande demais", self.erro(nao_passa))
            self.assertEqual(self.erro(nao_passa), "")

    def test_soma_das_paginas_do_tiff_so_no_envio(self):
        folhas = [Image.new("L", (40, 30)) for _ in range(3)]
        folhas[0].save(saida := BytesIO(), "TIFF", save_all=True, append_images=folhas[1:])
        with patch.object(comprovantes, "MAIOR_TIFF", 3_000):
            self.assertEqual(self.erro(saida.getvalue()), comprovantes.TIFF_PESADO)
            self.assertEqual(len(paginas(comprovantes.em_pdf(saida.getvalue(), "x"))), 3)

    def test_fotos_tambem_olham_o_tempo_a_cada_pagina(self):
        folhas = [Image.new("L", (40, 30)) for _ in range(4)]
        folhas[0].save(saida := BytesIO(), "TIFF", save_all=True, append_images=folhas[1:])
        preparar = comprovantes._preparar
        for abrir in (comprovantes.conferir, lambda conteudo, conta: comprovantes.em_pdf(conteudo, "x", conta)):
            with patch.object(leitura_pdf.time, "monotonic", return_value=0) as relogio:
                def demora(*foto):
                    relogio.return_value += 15
                    return preparar(*foto)

                conta = leitura_pdf.Conta(20)
                with patch.object(comprovantes, "_preparar", side_effect=demora) as preparadas:
                    self.assertRaises(comprovantes.Demorou, abrir, saida.getvalue(), conta)
                    self.assertEqual(preparadas.call_count, 2)
                    self.assertRaises(comprovantes.Demorou, abrir, imagem("PNG"), conta)
                    self.assertEqual(preparadas.call_count, 2)

    def test_reduzir_em_faixas_da_a_mesma_imagem(self):
        ruido = Image.effect_noise((1200, 1700), 90)
        cores = Image.merge("RGB", (ruido, ruido.rotate(180), ruido.transpose(Image.Transpose.FLIP_LEFT_RIGHT)))
        inteira = (353, 500)
        with patch.object(comprovantes, "LADO_NO_DOCUMENTO", 500), patch.object(comprovantes, "FOLGA", None):
            for foto in (ruido, cores, cores.convert("CMYK")):
                with self.subTest(foto.mode):
                    pronta = comprovantes._reduzir(foto)
                    igual = foto.convert(pronta.mode).resize(inteira, Image.Resampling.BICUBIC)
                    self.assertEqual(pronta.size, inteira)
                    diferenca = ImageChops.difference(pronta, igual).convert("L").getextrema()[1]
                    self.assertLessEqual(diferenca, 2)
            for foto in (cores.convert("P"), ruido.convert("1")):  # cor de lista e preto e branco também são suavizados
                with self.subTest(foto.mode):
                    self.assertGreater(len(comprovantes._reduzir(foto).convert("L").getcolors()), 50)
        for foto in (ruido.crop((0, 0, 90, 400)), cores.crop((0, 0, 90, 400))):  # pequena, sai como entrou
            self.assertIsNone(ImageChops.difference(comprovantes._reduzir(foto), foto).getbbox())

    def test_documento_aceita_mais_que_o_envio(self):
        """O comprovante guardado antes de um limite novo continua no documento."""
        foto = imagem("PNG")
        with patch.object(comprovantes, "MAIOR_MEMORIA", 100):
            self.assertEqual(self.erro(foto), comprovantes.GRANDE_DEMAIS)
            self.assertEqual(len(paginas(comprovantes.em_pdf(foto, "x"))), 1)
            with patch.object(comprovantes, "MAIOR_MEMORIA_NO_DOCUMENTO", 100):
                self.assertRaises(comprovantes.Recusado, comprovantes.em_pdf, foto, "x")

    def test_tamanhos_comuns_cabem_no_envio(self):
        webp = Mock(format="WEBP", width=4608, height=3456, mode="RGB")
        folha = Mock(format="TIFF", width=4960, height=7016, mode="RGB", tag_v2={278: 7016})
        deitada = Mock(format="TIFF", width=4960, height=7016, mode="RGB", tag_v2={278: 8, 274: 6})
        for foto in (webp, folha, deitada):
            self.assertLess(comprovantes._ocupa(foto), comprovantes.MAIOR_MEMORIA)

    def test_bmp_comprimido_muito_largo(self):
        largura, altura, pontos_ = 700_000, 57, b"\0\2\0\0\0\xff"
        dados = (b"BM" + struct.pack("<IHHI", 1078 + len(pontos_), 0, 0, 1078)
                 + struct.pack("<IiiHHIIiiII", 40, largura, altura, 1, 8, 1, len(pontos_), 0, 0, 256, 0) + bytes(1024) + pontos_)
        with patch("PIL.BmpImagePlugin.BmpImageFile.load", side_effect=AssertionError):
            self.assertEqual(self.erro(dados), comprovantes.GRANDE_DEMAIS)

    def test_jpeg_com_passadas_demais(self):
        foto = imagem("JPEG", progressive=True)
        passadas = foto.count(b"\xff\xda")
        for limite, erro in ((passadas, ""), (passadas - 1, comprovantes.GRANDE_DEMAIS)):
            with patch.object(comprovantes, "MAIS_PASSADAS", limite):
                self.assertEqual(self.erro(foto), erro)

    def test_foto_com_video_no_fim(self):
        """A foto com movimento traz um vídeo depois dela, e a miniatura vem dentro de uma parte da foto."""
        por_dentro = imagem("JPEG", comment=b"\xff\xda" * 200)
        self.assertGreater(por_dentro.count(b"\xff\xda"), 200)
        for foto in (imagem("JPEG"), imagem("JPEG", progressive=True), por_dentro):
            self.assertEqual(self.erro(foto + b"\0\0\0\x18ftypmp42" + b"\xff\xda\0\x02" * 200), "")
        self.assertEqual(comprovantes._passadas(imagem("JPEG")), 1)
        self.assertGreater(comprovantes._passadas(b"\xff\xd8" + b"\xff\xe1\0\x02" * 6_000), comprovantes.MAIS_PASSADAS)

    def test_foto_preenchida_ate_o_fim(self):
        """Foto que não baixou inteira: o resto vem repetido. Procurar as marcas nela não pode custar mais que ler."""
        foto = imagem("JPEG")
        onde = foto.index(b"\xff\xda") + 14
        preenchida = foto[:onde] + b"\xff" * 1_000_000 + b"\0" + foto[onde:]
        antes = time.perf_counter()
        self.assertEqual(comprovantes._passadas(preenchida), 1)
        self.assertLess(time.perf_counter() - antes, 5)

    def test_soma_dos_rotulos_da_imagem(self):
        def tiff(rotulos, dados, ordem="<", grande=False):
            """Um ponto cinza. `rotulos`: (número, tipo, quantos), todos apontando para os mesmos `dados`."""
            um = [(256, 1), (257, 1), (258, 8), (259, 1), (262, 1), (273, 16), (277, 1), (278, 1), (279, 1)]
            inicio, entrada, conta, fim = ("HHHQ", "HHQQ", "Q", "Q") if grande else ("HI", "HHII", "H", "I")
            onde = 16 + len(dados)
            cabeca = struct.pack(ordem + inicio, *((43, 8, 0) if grande else (42,)), onde).ljust(14, b"\0")
            depois = struct.pack(ordem + entrada, 40000, 7, 90, 16) * 8  # fora da lista: não conta
            lista = [(numero, 16 if grande else 4, 1, valor) for numero, valor in um] + [(*rotulo, 16) for rotulo in rotulos]
            return ((b"II" if ordem == "<" else b"MM") + cabeca + dados + struct.pack(ordem + conta, len(lista))
                    + b"".join(struct.pack(ordem + entrada, *item) for item in lista)
                    + struct.pack(ordem + fim, 0).ljust(struct.calcsize(ordem + entrada), b"\0") + depois)

        casos = {
            "um só": ([(40000, 7, 90)], ""),
            "o mesmo pedaço em muitos": ([(40000 + n, 7, 90) for n in range(8)], comprovantes.ROTULOS_DEMAIS),
            "cada um é copiado ao abrir": ([(40000 + n, 7, 90) for n in range(5)], comprovantes.ROTULOS_DEMAIS),
            "números um por um": ([(40000, 3, 8)], comprovantes.ROTULOS_DEMAIS),
            "frações": ([(40000, 5, 6)], comprovantes.ROTULOS_DEMAIS),
            "menos números": ([(40000, 3, 6)], ""),
            "maior que o arquivo": ([(40000, 7, 10**9)], ""),
            "tipo que não existe": ([(40000, 99, 10**9)], ""),
        }
        lados = [("<", False), (">", False), ("<", True)]  # o Pillow não abre o arquivo grande com os bytes ao contrário
        for (ordem, grande), (nome, (rotulos, erro)) in itertools.product(lados, casos.items()):
            with self.subTest(nome, ordem=ordem, grande=grande), patch.object(comprovantes, "MAIOR_ROTULOS", 2_700), \
                    warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self.assertEqual(self.erro(tiff(rotulos, bytes(100), ordem, grande)), erro)
        for formato in ("JPEG", "PNG", "WEBP"):  # a foto do celular traz uma lista igual
            exif = b"Exif\0\0" + tiff([(40000 + n, 7, 90) for n in range(8)], bytes(100))
            foto = imagem(formato, exif=exif)
            self.assertEqual(self.erro(foto), "")
            with self.subTest(formato), patch.object(comprovantes, "MAIOR_ROTULOS", 2_000):
                self.assertEqual(self.erro(foto), comprovantes.ROTULOS_DEMAIS)

    def test_lista_com_rotulos_demais(self):
        """No formato grande, a contagem pode passar dos números que existem. Percorrer todos levaria muitos segundos."""
        lista = struct.pack("<HHQQ", 40000, 99, 1, 0)
        for quantos in (65_535, 65_536):
            dados = b"II" + struct.pack("<HHHQQ", 43, 8, 0, 16, quantos) + lista * quantos + bytes(8)
            erro = comprovantes.NAO_MOSTRA if quantos == 65_535 else comprovantes.ROTULOS_DEMAIS
            self.assertEqual(self.erro(dados), erro)  # a primeira nem tem imagem, mas foi lida

    def test_rotulo_com_posicao_impossivel_nao_encerra_a_soma(self):
        for posicao, erro in ((2**63, comprovantes.ROTULOS_DEMAIS), (2**63 - 1, comprovantes.NAO_MOSTRA)):
            lista = struct.pack("<HHQQ", 40000, 7, 90, posicao) + struct.pack("<HHQQ", 40001, 7, 90, 16) * 8
            dados = b"II" + struct.pack("<HHHQ", 43, 8, 0, 116) + bytes(100) + struct.pack("<Q", 9) + lista + bytes(8)
            with self.subTest(posicao), patch.object(comprovantes, "MAIOR_ROTULOS", 2_000), warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self.assertEqual(self.erro(dados), erro)

    def test_rotulo_do_tamanho_do_maior_arquivo_cabe(self):
        """O Photoshop guarda as camadas num rótulo só."""
        maior = comprovantes.MAIOR_ARQUIVO_MB * 1024 * 1024
        self.assertLessEqual(3 * maior, comprovantes.MAIOR_ROTULOS)

    def test_rotulos_da_segunda_pagina_tambem_contam(self):
        um, outro = Image.new("L", (4, 4)), Image.new("L", (4, 600))
        um.save(saida := BytesIO(), "TIFF", save_all=True, append_images=[outro], tiffinfo={278: 1})
        self.assertEqual(self.erro(saida.getvalue()), "")
        with patch.object(comprovantes, "MAIOR_ROTULOS", 20_000):
            self.assertEqual(self.erro(saida.getvalue()), comprovantes.ROTULOS_DEMAIS)

    def test_folha_com_uma_linha_em_cada_faixa_cabe(self):
        folha = Image.new("1", (8, 7016))
        folha.save(saida := BytesIO(), "TIFF", tiffinfo={278: 1})
        self.assertEqual(len(Image.open(BytesIO(saida.getvalue())).tag_v2[273]), 7016)
        self.assertEqual(self.erro(saida.getvalue()), "")

    def test_paginas_do_tiff_sao_abertas_uma_a_uma(self):
        um, *outros = [Image.new("L", (40, 30)) for _ in range(8)]
        um.save(saida := BytesIO(), "TIFF", save_all=True, append_images=outros)
        ir, idas = TiffImageFile.seek, []
        with patch.object(comprovantes, "MAIS_PAGINAS", 3), \
                patch.object(TiffImageFile, "seek", lambda foto, n: idas.append(n) or ir(foto, n)):
            self.assertIn("passa de 3 páginas", self.erro(saida.getvalue()))
        self.assertEqual(max(idas), 3)

    def test_tiff_de_32_bits_e_recusado_com_o_motivo(self):
        for modo in ("I", "F"):
            with self.subTest(modo):
                self.assertIn("32 bits por ponto", self.erro(imagem("TIFF", modo=modo)))

    def test_tiff_entra_com_todas_as_paginas(self):
        def folhas(*tamanhos):
            um, *outros = [Image.new("RGB", tamanho, "red") for tamanho in tamanhos]
            saida = BytesIO()
            um.save(saida, "TIFF", save_all=True, append_images=outros)
            return saida.getvalue()

        tres = folhas((40, 30), (3000, 60), (20, 50))
        self.assertEqual(self.erro(tres), "")
        self.assertEqual([pontos(p).size for p in paginas(comprovantes.em_pdf(tres, "x"))], [(40, 30), (2500, 50), (20, 50)])
        with patch.object(comprovantes, "MAIS_PAGINAS", 2):
            self.assertIn("passa de 2 páginas, o limite para TIFF", self.erro(tres))
        with patch.object(comprovantes, "MAIOR_IMAGEM", 2000):
            self.assertIn("grande demais", self.erro(tres))
        cortado = folhas((40, 30), (40, 30))
        self.assertIn("defeito", self.erro(cortado[:len(cortado) // 2 + 200]))

    def test_paginas_do_tiff_nao_ficam_juntas_na_memoria(self):
        um, *outros = [Image.new("RGB", (60, 40), (tom, 0, 0)) for tom in range(8)]
        um.save(saida := BytesIO(), "TIFF", save_all=True, append_images=outros)
        vivas, preparar = [], comprovantes._preparar

        def contando(*foto):
            vivas.append(sum(isinstance(objeto, Image.Image) for objeto in gc.get_objects()))
            return preparar(*foto)

        gc.collect()
        gc.disable()  # senão o Python poderia limpar por conta própria no meio do teste
        try:
            with patch.object(comprovantes, "_preparar", side_effect=contando):
                comprovantes.em_pdf(saida.getvalue(), "x.tif")
        finally:
            gc.enable()
        self.assertEqual(len(vivas), 8)
        self.assertLessEqual(vivas[-1], vivas[1] + 1)

    def test_foto_grande_entra_leve(self):
        foto = Image.effect_noise((3000, 4000), 40).convert("RGB")
        saida = BytesIO()
        foto.save(saida, "JPEG", quality=95)
        documento = comprovantes.em_pdf(saida.getvalue(), "foto")
        self.assertEqual(pontos(paginas(documento)[0]).size, (1875, 2500))
        self.assertLess(len(documento), len(saida.getvalue()))
        self.assertIn(b"/DCTDecode", documento)
        self.assertNotIn(b"/ASCII85Decode", documento)

    def test_conferir_o_envio_nao_monta_o_documento(self):
        with patch.object(comprovantes.canvas, "Canvas", side_effect=AssertionError):
            self.assertEqual(self.erro(imagem("PNG")), "")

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
        for modo in ("I;16", "I;16B"):
            meio = pontos(paginas(comprovantes.em_pdf(imagem("TIFF", modo, cor=32768), "scan"))[0])
            self.assertAlmostEqual(meio.getpixel((5, 5))[0], 128, delta=3)


class EnvioTest(BaseReembolso):
    def enviar(self, conteudo, nome="nota.webp", **campos):
        return self.entrar(self.dono).post("/reembolso/", {
            "centro_custo": "Comercial", "nome_gestor": self.chefe.email, "forma_pagamento": "PIX",
            "pix_chave": "chave", "pix_banco": "Banco", "pix_cpf": "52998224725", "tipo_despesa_0": "REFEICAO", "cod_despesa_0": "1",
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

    def test_pdf_pesado_e_recusado_com_o_item(self):
        with patch.object(leitura_pdf, "MAIOR_TRABALHO", 10):
            resposta = self.enviar(PDF, "nota.pdf")
        self.assertIn(f"Comprovante do item 1: {comprovantes.PDF_PESADO}", self.avisos(resposta))
        self.assertFalse(S.objects.exists())

    def test_um_tempo_so_para_todos_os_comprovantes_do_envio(self):
        contas = []

        def ver(arquivo, conta):
            contas.append(conta)
            return ""

        with patch.object(comprovantes, "erro_do_arquivo", ver):
            self.enviar(PDF, "a.pdf", tipo_despesa_1="REFEICAO", cod_despesa_1="1", data_despesa_1="2026-12-01", descricao_1="x",
                        valor_1="5,00", anexo_1=SimpleUploadedFile("b.pdf", PDF))
        self.assertEqual((len(contas), len(set(map(id, contas)))), (2, 1))

    def test_comprovante_demorado_conta_tambem_os_que_ja_estavam(self):
        """Montado em mais de um envio, o pedido passaria em cada um, e o documento não ficaria pronto."""
        self.enviar(PDF, "a.pdf", acao="rascunho")
        sol = S.objects.get()
        segundo = {
            "tipo_despesa_1": "REFEICAO", "cod_despesa_1": "1", "data_despesa_1": "2026-12-01", "descricao_1": "x", "valor_1": "5,00",
        }
        abrir = comprovantes._paginas_do_pdf
        for demora, abertos, recusa in ((1, 1, False), (8, 2, False), (12, 2, True)):
            with self.subTest(demora), patch("time.monotonic", return_value=0) as relogio:
                def lento(*args, **kwargs):
                    relogio.return_value += demora
                    return abrir(*args, **kwargs)

                with patch.object(comprovantes, "_paginas_do_pdf", side_effect=lento) as aberto:
                    erros = formulario._comprovantes_recusados(
                        Mock(FILES={"anexo_1": SimpleUploadedFile("b.pdf", PDF)}), [{"idx": "0", "numero": 1}, {"idx": "1", "numero": 2}],
                        {1: sol.itens.get().anexo, 0: sol.itens.get().anexo},  # o do item 2 está sendo trocado
                    )
                self.assertEqual(aberto.call_count, abertos)
                self.assertEqual(erros, {"anexo_1": f"Comprovante do item 2: {comprovantes.PDF_DEMOROU}"} if recusa else {})
        guardado = sol.itens.get().anexo
        falta = Mock(open=Mock(side_effect=OSError))
        for guardados, conferidos in (({7: guardado}, 0), ({0: falta}, 0), ({0: guardado}, 1)):
            # O 7 saiu da tela e não vai no pedido. O que sumiu do armazenamento não impede o envio.
            with patch.object(formulario, "DEMORADO", 0), patch.object(comprovantes, "conferir") as conferir:
                self.assertEqual(formulario._comprovantes_recusados(
                    Mock(FILES={"anexo_1": SimpleUploadedFile("b.pdf", PDF)}),
                    [{"idx": "0", "numero": 1}, {"idx": "1", "numero": 2}], guardados,
                ), {})
            self.assertEqual(conferir.call_count, conferidos + 1)
        with patch("intra.formulario._comprovantes_recusados", return_value={}) as conferir, \
                patch("intra.views.reembolso._comprovantes_recusados", conferir):
            for acao in ("rascunho", "enviar"):
                self.enviar(PDF, "b.pdf", editar_id=sol.pk, versao=situacao.versao(sol.pk), acao=acao, **segundo)
        self.assertEqual([list(chamada.args[2]) for chamada in conferir.call_args_list], [[0], [0]])

    def test_varios_envios_somados_nao_passam_do_tempo_pelas_telas(self):
        segundo = {"tipo_despesa_1": "REFEICAO", "cod_despesa_1": "1", "data_despesa_1": "2026-12-01", "descricao_1": "x", "valor_1": "5,00"}
        terceiro = {campo.replace("1", "2", 1): valor for campo, valor in segundo.items()}
        abrir = comprovantes._paginas_do_pdf
        for demora, erro in ((3, ""), (8, comprovantes.PDF_DEMOROU)):
            S.objects.all().delete()
            self.enviar(PDF, "a.pdf", acao="rascunho")
            sol = S.objects.get()
            with self.subTest(demora), patch.object(leitura_pdf.time, "monotonic", return_value=0) as relogio:
                def lento(*args, **kwargs):
                    relogio.return_value += demora + aberto.call_count  # cada um demora mais que o anterior
                    return abrir(*args, **kwargs)

                with patch.object(comprovantes, "_paginas_do_pdf", side_effect=lento) as aberto:
                    resposta = self.enviar(
                        PDF, "x.pdf", anexo_0="", editar_id=sol.pk, versao=situacao.versao(sol.pk), **segundo, **terceiro,
                        anexo_1=SimpleUploadedFile("b.pdf", PDF), anexo_2=SimpleUploadedFile("c.pdf", PDF),
                    )
                self.assertEqual(aberto.call_count, 3)  # os dois novos, juntos, já pedem conferir o guardado
            sol.refresh_from_db()
            self.assertEqual(sol.status == S.STATUS_RASCUNHO, bool(erro))
            if erro:  # aponta o mais demorado dos que vieram agora
                self.assertIn(f"Comprovante do item 3: {erro}", self.avisos(resposta))

    def test_marca_dos_arquivos_cifrados_e_recusada_no_envio(self):
        resposta = self.enviar(protecao.MARCA_ARQUIVO + PDF, "nota.pdf")
        self.assertIn("Comprovante do item 1: o arquivo não é um comprovante", self.avisos(resposta))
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


class ComRecibo(BaseAssinatura):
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

    def com_docx(self, **campos):
        sol = self.aprovada(aprovado_por_gestor=self.chefe, **campos)
        sol.itens.get().anexo.save("x.docx", ContentFile(b"PK\x03\x04"))
        return sol


class AvisoDoComprovanteTest(ComRecibo):
    def test_comprovante_fora_e_dito_ao_pedir_assinatura_e_ao_modificar(self):
        sol = self.com_docx()
        with patch("intra.assinaturas.gerar_pdf", side_effect=OSError):
            self.assertNotIn("não aparece", self.pagar_e_ver(sol))
        self.assertIn(f"#{sol.pk}: {SO_O_UM}", self.pedir(sol))
        tela = {**Edicao.tela(self, sol), "descricao_0": "outra"}
        resposta = self.client.post(reverse("intra:reembolso_admin_editar", args=[sol.pk]), tela, follow=True)
        self.assertIn(f"#{sol.pk}: {SO_O_UM}", " ".join(str(m) for m in resposta.context["messages"]))
        self.assertEqual(sol.historico.filter(acao="Comprovante fora do documento").count(), 2)

    def test_comprovante_fora_e_dito_no_lote_e_nos_agendados(self):
        self.entrar(self.financeiro)
        sol = self.com_docx(status_gestor_admin=S.STATUS_PENDENTE, status=S.STATUS_PENDENTE)
        resposta = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "marcar_como_pago": "on", "ids": [sol.pk], "versoes": self.versoes(sol)}, follow=True)
        self.assertIn(f"#{sol.pk}: {SO_O_UM}", " ".join(str(m) for m in resposta.context["messages"]))
        cache.clear()
        agendada = self.com_docx(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=timezone.localdate())
        resposta = self.client.get(reverse("intra:ultimos_reembolsos"))
        self.assertIn(f"#{agendada.pk}: {SO_O_UM}", " ".join(str(m) for m in resposta.context["messages"]))

    def test_documento_que_nasce_na_tela_de_assinar_tambem_registra(self):
        sol = self.com_docx(pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.entrar(self.dono).get(reverse("intra:reembolso_assinar", args=[sol.pk]))
        self.assertEqual(sol.historico.get(acao="Comprovante fora do documento").descricao, SO_O_UM)

    def test_documento_que_nao_pode_ser_guardado_vira_aviso_e_nada_fica_gravado(self):
        sol = self.com_docx(pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        url = reverse("intra:reembolso_assinar", args=[sol.pk])
        for pessoa in (self.dono, self.chefe):
            with self.subTest(pessoa.username):
                self.entrar(pessoa)
                with patch("intra.arquivos.Cifrados._save", side_effect=OSError(28, "disco cheio")), \
                        self.assertLogs("intra.assinaturas", "ERROR") as registro:
                    resposta = self.client.get(url, follow=True)
                self.assertEqual(resposta.status_code, 200)
                self.assertIn(f"solicitação #{sol.pk}", registro.output[0])
                aviso = " ".join(str(m) for m in resposta.context["messages"])
                self.assertIn("Não foi possível guardar o documento agora", aviso)
                self.assertNotIn("disco", aviso)
                self.assertFalse(sol.documentos_assinatura.exists())
                self.assertFalse(sol.historico.exists())
        self.assertContains(self.client.get(url), "senha")
        self.assertEqual(sol.documentos_assinatura.count(), 1)

    def test_falha_ao_guardar_entra_no_meio_da_frase(self):
        sol = self.com_recibo()
        with patch("intra.arquivos.Cifrados._save", side_effect=OSError), self.assertLogs("intra.assinaturas", "ERROR"):
            aviso = self.pagar_e_ver(sol)
        frase = "não foi possível guardar o documento agora. Tente de novo em alguns minutos"
        self.assertIn(f"o pedido de assinatura falhou: {frase}.", aviso)
        descricao = sol.historico.get(acao="Pedido de assinatura falhou").descricao
        self.assertEqual(descricao, f"As assinaturas não foram pedidas: {frase}")

    def test_email_que_falha_nao_se_mistura_com_o_comprovante_que_falta(self):
        sol = self.com_docx()
        with patch("intra.assinaturas.send_mail", side_effect=OSError):
            aviso = self.pagar_e_ver(sol)
        self.assertIn("o e-mail não saiu para Dono e Chefe. Peça que entre", aviso)
        self.assertEqual(aviso.count(SO_O_UM), 1)
        self.assertNotIn("comprovante", sol.historico.get(acao="Aviso de assinatura não enviado").descricao)

    def test_juntar_solta_cada_parte_e_nao_pesa_o_que_o_sistema_escreveu(self):
        leitores = []

        class Anotado(leitura_pdf.Leitor):
            def __init__(leitor, *args):
                self.assertTrue(all(outro.stream.closed for outro in leitores))
                super().__init__(*args)
                leitores.append(leitor)

        conta = comprovantes.conta_do_documento()
        with patch.object(leitura_pdf, "Leitor", Anotado), patch.object(leitura_pdf, "MAIOR_TRABALHO", 1), \
                patch.object(leitura_pdf, "SOBRA_DE_LEITURA", -10**9):
            junto = _juntar([PDF, PDF, PDF], conta)
        self.assertEqual((len(leitores), len(paginas(junto))), (3, 3 * len(paginas(PDF))))
        for acaba in (0, 3):  # ao ler e ao escrever
            partes, vezes = [PDF, PDF], []
            with patch.object(leitura_pdf.Conta, "acabou", lambda c: vezes.append(1) or len(vezes) > acaba):
                self.assertRaises(leitura_pdf.LimitReachedError, _juntar, partes, conta)

    def test_tempo_que_acaba_ao_escrever_para_tambem_em_arquivo(self):
        escrever, folhas = PdfWriter.write, pdf(60)
        for em_arquivo in (False, True):
            conta, comecou = comprovantes.conta_do_documento(), []

            def no_fim_do_tempo(saida, final):
                comecou.append(1)
                conta.ate = 0
                return escrever(saida, final)

            with self.subTest(em_arquivo=em_arquivo), patch.object(PdfWriter, "write", no_fim_do_tempo):
                self.assertRaises(leitura_pdf.LimitReachedError, _juntar, [folhas], conta, em_arquivo)
                self.assertEqual((comecou, conta.demorou), ([1], True))

    def test_em_arquivo_sai_o_mesmo_documento(self):
        for maior in (leitura_pdf.NA_MEMORIA, 10):  # na memória e no disco
            with patch.object(leitura_pdf, "NA_MEMORIA", maior):
                with _juntar([PDF, PDF], comprovantes.conta_do_documento(), em_arquivo=True) as arquivo:
                    self.assertEqual(arquivo.read(), _juntar([PDF, PDF], comprovantes.conta_do_documento()))


class DocumentoCompletoTest(ComRecibo):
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
        with assinaturas.ler_documento(assinaturas.documento_atual(sol)) as documento:
            self.assertEqual(len(PdfReader(documento).pages), 2)

    def test_tempo_que_acaba_nao_vira_pagina_no_documento_que_sera_assinado(self):
        sol = self.com_recibo()
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", -1), self.assertRaisesMessage(ComprovanteIndisponivel, "do item 1"):
            gerar_pdf(sol, para_assinar=True)  # as fotos também levam tempo
        sol.itens.get().anexo.save("r.pdf", ContentFile(PDF))
        contas, abrir = [], comprovantes.em_pdf
        with patch.object(comprovantes, "em_pdf", side_effect=lambda c, n, conta=None: contas.append(conta) or abrir(c, n, conta)):
            gerar_pdf(sol)
        self.assertIsInstance(contas[0], leitura_pdf.Conta)  # a do documento, e não uma nova para cada arquivo
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", -1):
            self.assertIn("demoraram demais para abrir, e o tempo acabou no do item 1", self.pagar_e_ver(sol))
            self.assertIsNone(assinaturas.documento_atual(sol))
            for texto in paginas(gerar_pdf(sol))[1:]:  # só para ver, a página diz o que houve
                self.assertIn("demoraram demais", texto.extract_text())
        with patch.object(leitura_pdf, "SEGUNDOS_PARA_JUNTAR", -1):
            self.assertIn("demoraram demais para juntar", self.pedir(sol))
            self.assertIsNone(assinaturas.documento_atual(sol))
            resposta = self.client.get(reverse("intra:reembolso_pdf", args=[sol.pk]))
            self.assertContains(resposta, "demoraram demais para juntar", status_code=503)
        self.assertEqual(len(paginas(gerar_pdf(sol, para_assinar=True))), 2)
        antes = time.monotonic() - 1_000  # o tempo dos outros documentos da mesma requisição também conta
        with self.assertRaisesMessage(ComprovanteIndisponivel, FALTOU_TEMPO):
            gerar_pdf(sol, para_assinar=True, comeco=antes)
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", 2_000), self.assertRaisesMessage(ComprovanteIndisponivel, FALTOU_TEMPO):
            gerar_pdf(sol, para_assinar=True, comeco=antes)  # ao juntar
        with patch.object(leitura_pdf, "SEGUNDOS_NO_DOCUMENTO", -1), self.assertRaisesMessage(ComprovanteIndisponivel, "do item 1"):
            gerar_pdf(sol, para_assinar=True, comeco=time.monotonic())  # é o primeiro: a demora é dele

    def test_quem_paga_sabe_que_comprovante_nao_aparece(self):
        sol = self.com_recibo()
        for _ in range(2):
            sol.itens.create(tipo_despesa="REFEICAO", valor=1).anexo.save("x.docx", ContentFile(b"PK\x03\x04"))
        falta = "No documento não aparecem os comprovantes dos itens 2 e 3."
        self.assertIn(f"#{sol.pk}: {falta}", self.pagar_e_ver(sol))
        registro = sol.historico.get(acao="Comprovante fora do documento")
        self.assertEqual((registro.descricao, registro.usuario), (falta, self.financeiro))
        self.assertNotIn("não aparece", self.pedir(sol))  # o documento é o mesmo, e o aviso já foi dado

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_quem_paga_sabe_tambem_no_docusign(self):
        sol = self.com_recibo()
        sol.itens.get().anexo.save("x.docx", ContentFile(b"PK\x03\x04"))
        with patch(ENVIAR, return_value={"envelopeId": "e1"}):
            self.assertIn("No documento não aparece o comprovante do item 1.", self.pagar_e_ver(sol))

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

    def ve(self, user, sol):
        """O que esta pessoa abre: documento, lista de comprovantes, comprovante e detalhe."""
        self.entrar(user)
        enderecos = (
            reverse("intra:reembolso_pdf", args=[sol.pk]), reverse("intra:reembolso_anexos_json", args=[sol.pk]),
            reverse("intra:item_anexo", args=[sol.itens.get().pk]),
            reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk]),
        )
        return [self.client.get(endereco).status_code for endereco in enderecos]

    def test_quem_perdeu_o_papel_le_o_documento_so_enquanto_falta_assinar(self):
        sol = self.com_recibo()
        self.assertEqual(self.ve(self.chefe, sol), [200] * 4)
        RegraUsuario.objects.filter(user=self.chefe).delete()
        self.assertEqual(self.ve(self.chefe, sol), [403] * 4)
        self.pagar_e_ver(sol)
        self.assertEqual(self.ve(self.chefe, sol), [200, 200, 200, 403])
        for user in (self.outro_gestor, self.colega):
            self.assertEqual(self.ve(user, sol), [403] * 4)
        doc = assinaturas.documento_atual(sol)
        assinaturas.assinar(sol, self.chefe, doc.sha256, "", "")
        self.assertEqual(self.ve(self.chefe, sol), [403] * 4)
        # O documento mudou: precisa assinar de novo e, para isso, ler.
        assinaturas.descartar(sol, self.financeiro)
        self.assertEqual(self.ve(self.chefe, sol), [200, 200, 200, 403])
        S.objects.filter(pk=sol.pk).update(concluido=True)
        self.assertEqual(self.ve(self.chefe, sol), [403] * 4)

    def test_comprovantes_na_ordem_dos_itens(self):
        sol = self.aprovada()
        sol.itens.all().delete()
        for lado in (31, 32, 33):
            item = ItemReembolso.objects.create(solicitacao=sol, tipo_despesa="X", descricao=str(lado), valor=1)
            item.anexo.save(f"{lado}.png", ContentFile(imagem("PNG", tamanho=(lado, 20))))
        self.assertEqual([pontos(p).width for p in paginas(gerar_pdf(sol))[1:]], [31, 32, 33])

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
    test_email_que_nao_saiu_e_dito = test_quem_perdeu_o_papel_le_o_documento_so_enquanto_falta_assinar = None
    test_comprovantes_na_ordem_dos_itens = test_endereco_registrado_guarda_o_fim = None

    def url(self, sol):
        return reverse("intra:reembolso_admin_editar", args=[sol.pk])

    def setUp(self):
        super().setUp()
        self.enviar = self.trocar(ENVIAR, side_effect=[{"envelopeId": f"env-{n}", "status": "sent"} for n in range(1, 9)])
        self.cancelar = self.trocar("intra.assinaturas.cancelar_envelope")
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

    def test_conteudo_novo_cancela_o_envelope_e_manda_outro(self):
        sol = self.no_docusign()
        self.editar(sol, descricao_0="outro texto")
        self.assertEqual(sol.envelope_id_docusign, "env-1")
        self.cancelar.assert_called_once_with("env-0")
        self.assertIn("env-0", sol.historico.get(acao="Documento substituído").descricao)

    def test_concluido_que_mudou_volta_a_aguardar_e_o_assinado_nao_e_cancelado(self):
        sol = self.no_docusign("completed", concluido=True)
        S.objects.filter(pk=sol.pk).update(status=S.STATUS_CONCLUIDO)
        sol.refresh_from_db()
        self.editar(sol, descricao_0="outro texto")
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
        self.cancelar.assert_called_once_with("env-velho")

    def no_meio_do_envio(self, sol, **mudancas):
        """O pedido muda no banco enquanto o DocuSign responde."""
        def mudar(**dados):
            S.objects.filter(pk=sol.pk).update(**mudancas)
            return {"envelopeId": "env-tarde", "status": "sent"}

        self.enviar.side_effect = mudar

    def test_dois_pedidos_de_assinatura_juntos_ficam_com_o_primeiro(self):
        sol = self.com_recibo()
        S.objects.filter(pk=sol.pk).update(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.no_meio_do_envio(sol, envelope_id_docusign="env-primeiro", status_docusign="sent")
        self.assertIn("já possui", self.pedir(sol))
        self.assertEqual(sol.envelope_id_docusign, "env-primeiro")
        self.cancelar.assert_called_once_with("env-tarde")
        self.assertFalse(sol.historico.filter(acao="Pedido de assinatura falhou").exists())

    def test_pagamento_desfeito_durante_o_envio_nao_deixa_envelope(self):
        sol = self.com_recibo()
        self.no_meio_do_envio(sol, pago=False)
        self.assertIn("mudou durante o envio", self.pagar_e_ver(sol))
        self.assertFalse(sol.envelope_id_docusign)
        self.cancelar.assert_called_once_with("env-tarde")

    def test_o_envio_le_o_pedido_atual(self):
        sol = self.com_recibo()
        S.objects.filter(pk=sol.pk).update(pago=True)
        velho = S.objects.get(pk=sol.pk)
        S.objects.filter(pk=sol.pk).update(valor_total=77)
        with patch.object(pedido_assinatura, "gerar_pdf", return_value=b"") as gerar:
            self.assertEqual(pedido_assinatura._enviar_docusign_para_solicitacao(velho), ("ok", None))
        self.assertEqual(gerar.call_args.args[0].valor_total, 77)
        self.assertEqual(gerar.call_args.kwargs, {"para_assinar": True, "comeco": None})

    def test_so_a_leitura_travada_decide_se_o_envelope_vale(self):
        sol = self.com_recibo()
        with patch.object(S.objects, "select_for_update", side_effect=AssertionError("sem trava")):
            self.assertRaisesMessage(
                AssertionError, "sem trava", pedido_assinatura._guardar_envelope, sol, "env-9", "sent", None
            )

    def test_recusado_diz_por_que_o_envelope_saiu(self):
        sol = self.no_docusign("declined")
        self.pedir(sol)
        texto = sol.historico.get(acao="Documento substituído").descricao
        self.assertIn("O envelope foi recusado ou cancelado no DocuSign.", texto)
        self.assertNotIn("O pedido mudou", texto)

    def test_recusado_que_mudou_antes_da_trava_fica_como_esta(self):
        for campos in ({"pago": False}, {"envelope_id_docusign": "env-novo", "status_docusign": "sent"}):
            with self.subTest(campos):
                sol = self.no_docusign("declined")
                travar = S.objects.select_for_update

                def mudar_antes(*args, _sol=sol, _campos=campos, **opcoes):
                    S.objects.filter(pk=_sol.pk).update(**_campos)
                    return travar(*args, **opcoes)

                with patch.object(S.objects, "select_for_update", side_effect=mudar_antes):
                    self.pedir(sol)
                self.assertEqual(sol.envelope_id_docusign, campos.get("envelope_id_docusign", "env-0"))
                self.assertFalse(sol.historico.filter(acao="Documento substituído").exists())

    def test_envelope_novo_depois_do_descarte_nao_herda_a_situacao(self):
        sol = self.no_docusign("completed")
        assinaturas.descartar(sol, self.financeiro)
        sol.refresh_from_db()
        self.assertEqual((sol.envelope_id_docusign, sol.status_docusign), ("", ""))

    def test_so_cancela_no_docusign_depois_de_gravar(self):
        sol = self.no_docusign()
        with self.captureOnCommitCallbacks() as depois:
            assinaturas.descartar(sol, self.financeiro)
        self.cancelar.assert_not_called()
        depois[0]()
        self.cancelar.assert_called_once_with("env-0")

    def test_envelope_que_o_docusign_nao_cancelou_aparece_na_tela_e_no_historico(self):
        sol = self.no_docusign()
        self.cancelar.return_value = False
        self.entrar(self.financeiro)
        with patch("intra.assinaturas.transaction.on_commit", side_effect=lambda depois, **_: depois()):
            resposta = self.client.post(self.url(sol), self.tela(sol, descricao_0="outro texto"), follow=True)
        aviso = " ".join(str(m) for m in resposta.context["messages"])
        self.assertIn("env-0", sol.historico.get(acao="Envelope não cancelado").descricao)
        self.assertIn(f"O envelope env-0 da solicitação #{sol.pk} não vale mais e não foi cancelado", aviso)
        # Pedido excluído nesse meio-tempo: a tela ainda avisa, e não há histórico onde escrever.
        assinaturas.cancelar_no_docusign(sol.pk + 1000, "env-0")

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
                self.assertFalse(docusign_integration.cancelar_envelope("env-0"))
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
