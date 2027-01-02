"""O comprovante enviado: o que é aceito e como vira página do documento.

Vale o conteúdo, não o nome do arquivo. Só entra o que o documento consegue mostrar: quem assina
precisa ver o comprovante, e não só saber que ele existe.
"""
import gc
import re
from io import BytesIO
from itertools import count
from math import ceil, floor

from PIL import Image, ImageOps, TiffTags
from PIL.TiffImagePlugin import ImageFileDirectory_v2
from pypdf import PdfWriter
from pypdf.errors import LimitReachedError
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, StreamObject
from reportlab import rl_config
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from . import leitura_pdf, nota, protecao
from .textos import imprimivel

FORMATOS = ("JPEG", "PNG", "GIF", "BMP", "WEBP", "TIFF")
ACEITOS = "PDF, JPG, PNG, WEBP, GIF, BMP, TIFF ou XML de nota fiscal"
MAIOR_ARQUIVO_MB = 20
MAIOR_PEDIDO_MB = 60  # os comprovantes do pedido somados: o documento leva todos, e montar o assinado põe uma cópia dele na memória
# Em pontos. A foto JPEG abre já reduzida; os outros formatos abrem inteiros e ocupam a memória do servidor.
MAIOR_FOTO = 100_000_000
MAIOR_IMAGEM = 40_000_000  # uma folha A4 digitalizada a 600 pontos por polegada tem 35 milhões
MAIS_PAGINAS = 20  # de um TIFF
# Em bytes, para abrir a imagem. A folha A4 colorida a 600 pontos por polegada pede 140 milhões, ou o dobro se o TIFF vier
# numa faixa só. O documento aceita mais que o envio: o que já foi guardado precisa aparecer nele.
MAIOR_MEMORIA = 290_000_000
MAIOR_MEMORIA_NO_DOCUMENTO = 340_000_000
MAIS_PASSADAS = 100  # de um JPEG, que tem por volta de 10; cada uma percorre a foto inteira
MAIS_PARTES = 5_000  # de um JPEG, com as passadas; o de verdade tem poucas centenas
MARCA_DO_JPEG = re.compile(rb"\xff([^\x00\xd0-\xd7\xff])")  # as outras são da própria foto
# Em bytes, os rótulos de uma imagem: tamanho, data, posição de cada faixa. A folha de 600 pontos por polegada com uma
# linha em cada faixa pede 2 milhões. Um rótulo só, num arquivo do maior tamanho aceito, pede 63 milhões e passa.
MAIOR_ROTULOS = 65_000_000
MAIS_ROTULOS = 65_535  # os números possíveis de um rótulo
SEGUIDOS = {TiffTags.BYTE, TiffTags.ASCII, TiffTags.UNDEFINED}  # ficam como vieram; os outros viram um número por um
FRACOES = {TiffTags.RATIONAL, TiffTags.SIGNED_RATIONAL}
MAIOR_TIFF = 800_000_000  # a soma das páginas: 20 folhas coloridas a 300 pontos por polegada, ou em cinza a 600
MAIS_PAGINAS_DE_PDF = 500
COM_DEFEITO = "a imagem está com defeito e não abre. Tire a foto de novo."
PDF_COM_DEFEITO = "o PDF está com defeito ou incompleto e não abre. Baixe ou gere o arquivo de novo."
PDF_COM_SENHA = "o PDF pede senha para abrir. Envie uma cópia sem senha."
PDF_PESADO = "o PDF é complexo demais para o sistema abrir. Imprima-o em um PDF novo ou envie uma foto."
PDF_DEMOROU = "os comprovantes deste pedido demoraram demais para abrir. Tente de novo ou divida em mais de um pedido."
SEM_RESPOSTA = "o lugar dos arquivos não respondeu. Tente de novo mais tarde."
PDF_SEM_PAGINA = "o PDF não tem nenhuma página."
NAO_MOSTRA = f"o arquivo não é um comprovante que o sistema consiga mostrar. Use {ACEITOS}."
TIFF_PESADO = "o TIFF é grande demais. Envie em PDF ou divida em mais de um arquivo."
ROTULOS_DEMAIS = "a imagem traz informação demais além da foto. Tire a foto de novo ou salve em PDF."
GRANDE_DEMAIS = "a imagem é grande demais. Envie uma foto menor ou salve em PDF."
# O que desenha a página e as marcas sobre ela (carimbo, campo preenchido, realce). O resto fica de fora: um link
# aponta para outra página, que traria as páginas ligadas a ela.
DA_PAGINA = {
    "/Type", "/Contents", "/Resources", "/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox", "/Rotate", "/UserUnit",
    "/Group",
}
DA_MARCA = {
    "/Type", "/Subtype", "/Rect", "/F", "/AP", "/AS", "/C", "/IC", "/CA", "/ca", "/BM", "/Border", "/BS", "/BE", "/RD",
    "/Contents", "/Name", "/QuadPoints", "/InkList", "/Vertices", "/L", "/LE", "/LL", "/LLE", "/LLO", "/Cap", "/CP", "/CO", "/IT",
    "/CL", "/DA", "/DS", "/RC", "/Q",
}
SO_COM_DESENHO = {"/Link", "/Popup", "/Widget"}  # sem desenho próprio, não aparecem fora do arquivo original
LADO_NO_DOCUMENTO = 2500  # 300 pontos por polegada numa folha A4
FAIXA = 128  # linhas prontas de cada vez
FOLGA = 1.3  # quanto a redução rápida deixa para a cuidadosa
EM_PE = 274  # o rótulo que diz como virar a foto
QUALIDADE = 85
rl_config.useA85 = 0  # escreve a imagem como ela é: em texto, o documento cresce um quarto e demora mais


class Recusado(Exception):
    """Por que o arquivo não serve, para mostrar à pessoa."""


class Demorou(Recusado):
    """Não é defeito do arquivo: numa hora mais calma, ele pode abrir."""


def eh_pdf(conteudo):
    return b"%PDF-" in conteudo[:1024]


def _so_o_que_aparece(pagina, conta):
    marcas = pagina.get("/Annots")
    marcas = marcas.get_object() if marcas is not None else None
    _tirar(pagina, DA_PAGINA)
    ficam = ArrayObject()
    for marca in marcas if isinstance(marcas, ArrayObject) else ():
        conta.gastar(10)
        aberta = marca.get_object()
        if not isinstance(aberta, DictionaryObject):
            continue
        if aberta.get("/Subtype") in SO_COM_DESENHO:
            if aberta["/Subtype"] == "/Popup" or not _tem_desenho(aberta):
                continue
            aberta[NameObject("/Subtype")] = NameObject("/Stamp")  # o campo precisa do formulário inteiro; o carimbo, não
        _tirar(aberta, DA_MARCA)
        ficam.append(marca)
    if ficam:
        pagina[NameObject("/Annots")] = ficam
    leitura_pdf.pesar(pagina, conta)
    return pagina


def _tem_desenho(marca):
    """Se há o que mostrar no estado de agora. Sem isso, há leitor que inventa um carimbo no lugar."""
    desenhos = _aberto(marca, "/AP")
    normal = _aberto(desenhos, "/N")
    if isinstance(normal, StreamObject):
        return True
    return isinstance(_aberto(normal, _aberto(marca, "/AS")), StreamObject)  # caixa: um desenho para cada estado


def _aberto(dicionario, chave):
    valor = dicionario.get(chave) if isinstance(dicionario, DictionaryObject) else None
    return valor.get_object() if valor is not None else None


def _tirar(dicionario, menos):
    for chave in set(dicionario) - menos:
        del dicionario[chave]


def conta_do_envio():
    return leitura_pdf.Conta(leitura_pdf.SEGUNDOS_NO_ENVIO)


def conta_do_documento(comeco=None):
    """`comeco`: de quando contar o tempo, se antes deste documento a mesma requisição já fez outros."""
    return leitura_pdf.Conta(leitura_pdf.SEGUNDOS_NO_DOCUMENTO, comeco)


def _paginas_do_pdf(conteudo, no_envio=False, conta=None):
    conta = conta or (conta_do_envio() if no_envio else conta_do_documento())
    conta.comecar(len(conteudo))
    try:
        conta.conferir()  # o tempo pode ter acabado nos arquivos anteriores
        # Fechar o leitor solta a memória: sem isso, ela só sai na próxima limpeza do Python.
        with leitura_pdf.limites(), leitura_pdf.Leitor(conteudo, conta) as leitor:
            com_senha = leitor.is_encrypted and not leitor.decrypt("")
            # A lista é lida inteira antes, para não entrar só metade de um arquivo com defeito.
            paginas = [] if com_senha else list(leitor.pages)
            if no_envio and len(paginas) > MAIS_PAGINAS_DE_PDF:
                raise Recusado(f"o PDF tem {len(paginas)} páginas, e o limite é {MAIS_PAGINAS_DE_PDF}. Envie só as do comprovante.")
            saida = PdfWriter()
            for pagina in paginas:
                saida.add_page(_so_o_que_aparece(pagina, conta))
                conta.conferir()
            final = leitura_pdf.Saida(conta)
            saida.write(final)
            conta.conferir()  # o pypdf pode ter engolido o erro
    except Recusado:
        raise
    except Exception as erro:
        if conta.demorou:
            raise Demorou(PDF_DEMOROU) from erro
        # Reler demais é sinal de defeito, como o de um arquivo que não baixou até o fim: imprimi-lo não resolve.
        if min(conta.resta, conta.aberto) < 0 or (conta.bytes >= 0 and _passou_do_limite(erro)):
            raise Recusado(PDF_PESADO) from erro
        raise Recusado(PDF_COM_DEFEITO) from erro
    if com_senha:
        raise Recusado(PDF_COM_SENHA)
    if not saida.pages:
        raise Recusado(PDF_SEM_PAGINA)
    return final.getvalue()


def _passou_do_limite(erro):
    """O pypdf troca alguns erros por outro, mais geral, que aponta para o primeiro."""
    while erro and not isinstance(erro, LimitReachedError):
        erro = erro.__cause__
    return bool(erro)


def _ocupam(rotulos, arquivo):
    """Bytes que esta lista de rótulos pede ao abrir. Muitos podem apontar para o mesmo pedaço do arquivo."""
    grande, comeco = rotulos._bigtiff, arquivo.tell()
    formato, cada = ("HHQ8s", 20) if grande else ("HHL4s", 12)
    fim = arquivo.seek(0, 2)
    arquivo.seek(comeco)
    contagem = int.from_bytes(arquivo.read(8 if grande else 2), "little" if rotulos._endian == "<" else "big")
    if contagem > MAIS_ROTULOS:
        raise Recusado(ROTULOS_DEMAIS)
    soma = 0
    for _ in range(contagem):
        entrada = arquivo.read(cada)
        if len(entrada) < cada:
            break
        _, tipo, quantos, lugar = rotulos._unpack(formato, entrada)
        if tipo not in rotulos._load_dispatch:
            continue  # o Pillow também pula
        tamanho = quantos * rotulos._load_dispatch[tipo][0]
        if tamanho > (8 if grande else 4):
            (onde,) = rotulos._unpack("Q" if grande else "L", lugar)
            if onde >= 2**63:
                continue  # o Pillow 13 pula este
            if onde + tamanho > fim:
                break  # e para no primeiro que não cabe no arquivo
        soma += 3 * tamanho if tipo in SEGUIDOS else (290 if tipo in FRACOES else 160) * quantos
    arquivo.seek(comeco)
    return soma


def _com_teto(ler):
    def ler_os_rotulos(rotulos, arquivo):
        if _ocupam(rotulos, arquivo) > MAIOR_ROTULOS:
            raise Recusado(ROTULOS_DEMAIS)
        ler(rotulos, arquivo)
    return ler_os_rotulos


# O Pillow lê os rótulos já ao abrir, e não só no TIFF: a foto do celular traz uma lista igual. Todas passam por aqui.
ImageFileDirectory_v2.load = _com_teto(ImageFileDirectory_v2.load)


def _abrir_imagem(conteudo):
    try:
        imagem = Image.open(BytesIO(conteudo), formats=FORMATOS)
    except Image.DecompressionBombError as erro:
        raise Recusado(GRANDE_DEMAIS) from erro
    except Recusado:
        raise
    except Exception as erro:
        raise Recusado(NAO_MOSTRA) from erro
    _conferir_tamanho(imagem)
    return imagem


def _conferir_tamanho(imagem):
    maior = MAIOR_FOTO if imagem.format in ("JPEG", "MPO") else MAIOR_IMAGEM  # MPO: foto de celular com mais de uma imagem
    if imagem.width * imagem.height > maior:
        raise Recusado(GRANDE_DEMAIS)


def _ocupa(imagem):
    """Bytes que a imagem inteira pede ao abrir. É uma conta por alto, feita antes, só com o que o arquivo declara."""
    pontos, cada = imagem.width * imagem.height, _bytes_por_ponto(imagem.mode)
    if imagem.format == "WEBP":
        return pontos * 16  # o leitor guarda outras três cópias dela
    if imagem.format == "BMP" and imagem.info.get("compression"):
        return pontos * cada + 765 * imagem.width  # um salto na compressão preenche até 255 linhas de uma vez
    if imagem.format == "TIFF":
        # Cada faixa ou bloco abre à parte antes de entrar na imagem. Deitada, a imagem é copiada ao ser virada.
        rotulos = imagem.tag_v2
        faixa = rotulos.get(322, imagem.width) * min(rotulos.get(323) or rotulos.get(278) or imagem.height, imagem.height)
        return pontos * cada * (2 if rotulos.get(274, 1) != 1 else 1) + faixa * cada
    if imagem.format in ("JPEG", "MPO") and imagem.info.get("progressive"):
        # O progressivo guarda a foto inteira, no tamanho original, em 2 bytes por ponto de cada cor.
        largura, altura = imagem.tamanho_no_arquivo
        cores = [cor[1] * cor[2] for cor in imagem.layer]
        return pontos * cada + 2 * largura * altura * sum(cores) // max(cores)
    return pontos * cada


def _bytes_por_ponto(modo):
    return 1 if modo in ("1", "L", "P") else 2 if modo.startswith("I;16") else 4


def _imagens(conteudo, conta, no_envio=False):
    """Cada imagem do arquivo, pronta para o documento. Só o TIFF tem páginas; no GIF vale a primeira."""
    _no_prazo(conta)
    imagem = _abrir_imagem(conteudo)
    if imagem.format in ("JPEG", "MPO") and _passadas(conteudo) > MAIS_PASSADAS:
        raise Recusado(GRANDE_DEMAIS)
    soma = 0
    for numero in count():
        if numero:
            _no_prazo(conta)
            try:
                imagem.seek(numero)  # sem perguntar antes quantas são: a resposta já abriria todas
            except EOFError:
                return
            except Recusado:
                raise
            except Exception as erro:
                raise Recusado(COM_DEFEITO) from erro
            if numero == MAIS_PAGINAS:
                raise Recusado(f"o arquivo passa de {MAIS_PAGINAS} páginas, o limite para TIFF. Envie em PDF.")
            _conferir_tamanho(imagem)
        soma += imagem.width * imagem.height * _bytes_por_ponto(imagem.mode)
        if no_envio and soma > MAIOR_TIFF:  # o que já foi aceito um dia continua a aparecer, enquanto houver tempo
            raise Recusado(TIFF_PESADO)
        yield _preparar(imagem, MAIOR_MEMORIA if no_envio else MAIOR_MEMORIA_NO_DOCUMENTO)
        if imagem.format != "TIFF":
            return


def _passadas(conteudo):
    """Quantas vezes o JPEG percorre a foto. Depois do fim dela pode vir um vídeo, com os mesmos bytes por acaso."""
    lugar = quantas = 0
    for _ in range(MAIS_PARTES):
        marca = MARCA_DO_JPEG.search(conteudo, lugar)
        if not marca or marca[1] == b"\xd9":  # o fim da foto
            return quantas
        lugar = marca.end()
        if marca[1] in b"\x01\xd8":  # estas não têm tamanho
            continue
        quantas += marca[1] == b"\xda"
        lugar += int.from_bytes(conteudo[lugar:lugar + 2])
    return MAIS_PASSADAS + 1


def _no_prazo(conta):
    if conta.acabou():
        raise Demorou(PDF_DEMOROU)


def _preparar(imagem, maior):
    """Em pé, no tamanho do documento e sem transparência."""
    if imagem.mode in ("I", "F"):  # 32 bits por ponto: não se sabe qual valor é o branco
        raise Recusado("a imagem tem 32 bits por ponto, e sairia toda branca ou toda preta. Envie em PDF ou JPG.")
    try:
        imagem.tamanho_no_arquivo = imagem.size
        imagem.draft("RGB", (LADO_NO_DOCUMENTO, LADO_NO_DOCUMENTO))  # JPEG: já abre reduzido
        pesada = _ocupa(imagem) > maior
        if not pesada:
            imagem.load()
            pronta = _reduzir(imagem)
            pronta.getexif()[EM_PE] = imagem.getexif().get(EM_PE, 1)
            ImageOps.exif_transpose(pronta, in_place=True)
    except Recusado:
        raise
    except Exception as erro:
        raise Recusado(COM_DEFEITO) from erro
    if pesada:
        raise Recusado(GRANDE_DEMAIS)
    return pronta


def _reduzir(imagem):
    """Copia a imagem no tamanho do documento, uma faixa de cada vez: inteira, cada conversão a repetiria na memória."""
    largura, altura = imagem.size
    escala = max(largura, altura, LADO_NO_DOCUMENTO) / LADO_NO_DOCUMENTO
    tamanho = max(1, round(largura / escala)), max(1, round(altura / escala))
    cinza = imagem.mode in ("1", "L") or imagem.mode.startswith("I;16")
    transparente = imagem.has_transparency_data
    pronta = Image.new("L" if cinza and not transparente else "RGB", tamanho, "white")
    na_vertical = altura / tamanho[1]
    borda = ceil(3 * na_vertical) + 1 if escala > 1 else 0  # reduzir olha os vizinhos: sem eles, a emenda apareceria
    for topo in range(0, tamanho[1], FAIXA):
        fim = min(topo + FAIXA, tamanho[1])
        de, ate = topo * na_vertical, min(fim * na_vertical, altura)
        comeco = max(0, floor(de) - borda)
        faixa = imagem.crop((0, comeco, largura, min(altura, ceil(ate) + borda)))
        if faixa.mode.startswith("I;16"):  # digitalização em cinza de 16 bits
            faixa = faixa.convert("I").point(lambda tom: tom / 256).convert("L")
        faixa = faixa.convert("RGBA" if transparente else pronta.mode)
        if escala > 1:
            faixa = faixa.resize((tamanho[0], fim - topo), Image.Resampling.BICUBIC, (0, de - comeco, largura, ate - comeco), FOLGA)
        pronta.paste(faixa, (0, topo), faixa.getchannel("A") if transparente else None)  # transparente sairia preto
    return pronta


def _escrever_nome(c, nome):
    """No alto da página, em quantas linhas precisar. Devolve a altura da última."""
    c.setFont("Helvetica-Bold", 10)
    altura = A4[1] - 20 * mm
    for n, linha in enumerate(nota.em_linhas(imprimivel(f"Anexo: {nome}"), "Helvetica-Bold", 10)):
        altura -= 13 if n else 0
        c.drawString(20 * mm, altura, linha)
    return altura


def _paginas_das_imagens(conteudo, nome, conta=None):
    """Uma página A4 por imagem, com o nome do arquivo, sem aumentar nem deformar."""
    largura, margem = A4[0], 20 * mm
    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    for imagem in _imagens(conteudo, conta or conta_do_documento()):
        gc.collect()  # solta a página anterior: esperar o Python juntaria todas na memória
        altura = _escrever_nome(c, nome)
        escala = min((largura - 2 * margem) / imagem.width, (altura - 40 * mm) / imagem.height, 1.0)
        w, h = imagem.width * escala, imagem.height * escala
        # Em JPEG, a foto entra como está no arquivo. Sem isto, cada ponto seria gravado sem compressão de foto.
        foto = BytesIO()
        imagem.save(foto, "JPEG", quality=QUALIDADE)
        foto.seek(0)
        c.drawImage(ImageReader(foto), (largura - w) / 2, altura - 10 * mm - h, width=w, height=h)
        c.showPage()
    c.save()
    return saida.getvalue()


def em_pdf(conteudo, nome, conta=None):
    """O comprovante como páginas do documento. Levanta `Recusado` se não dá para mostrar.

    `conta`: a mesma para todos os comprovantes do documento.
    """
    if eh_pdf(conteudo):
        return _paginas_do_pdf(conteudo, conta=conta)
    if nota.eh_xml(conteudo):
        if conta:
            _no_prazo(conta)
        return nota.em_pdf(_nota_do_xml(conteudo), nome)
    return _paginas_das_imagens(conteudo, nome, conta)


def _nota_do_xml(conteudo):
    try:
        return nota.do_xml(conteudo)
    except nota.NaoLeu as erro:
        raise Recusado(str(erro)) from erro


def erro_do_arquivo(arquivo, conta=None):
    """Por que o arquivo enviado não serve, ou vazio. Abre tudo o que o documento vai usar, sem montar a página.

    `conta`: a mesma para todos os arquivos do envio.
    """
    if not arquivo.size:
        return "o arquivo está vazio. Escolha o arquivo de novo."
    if arquivo.size > MAIOR_ARQUIVO_MB * 1024 * 1024:
        return f"o arquivo passa de {MAIOR_ARQUIVO_MB} MB. Envie uma versão menor."
    arquivo.seek(0)
    try:
        conferir(arquivo.read(), conta or conta_do_envio())
    except Recusado as erro:
        return str(erro)
    finally:
        arquivo.seek(0)
    return ""


def conferir(conteudo, conta):
    """Abre o comprovante com os limites do envio. Levanta `Recusado` se não serve."""
    if conteudo.startswith(protecao.MARCA_ARQUIVO):  # guardado, passaria por um arquivo que o sistema cifrou
        raise Recusado(NAO_MOSTRA)
    if eh_pdf(conteudo):
        _paginas_do_pdf(conteudo, no_envio=True, conta=conta)
    elif nota.eh_xml(conteudo):
        _no_prazo(conta)
        _nota_do_xml(conteudo)
    else:
        for _ in _imagens(conteudo, conta, no_envio=True):
            pass


def aviso_em_pdf(nome, motivo):
    """Página no lugar de um comprovante antigo que não dá para mostrar."""
    saida = BytesIO()
    c = canvas.Canvas(saida, pagesize=A4)
    altura = _escrever_nome(c, nome)
    c.setFont("Helvetica", 10)
    c.drawString(20 * mm, altura - 10 * mm, "Este comprovante não aparece aqui. O arquivo continua guardado na plataforma.")
    c.setFont("Helvetica", 8)
    c.drawString(20 * mm, altura - 16 * mm, f"Motivo: {motivo}")
    c.showPage()
    c.save()
    return saida.getvalue()
