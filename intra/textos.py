"""Limpeza de textos e números que chegam das telas."""
import re
import unicodedata
from functools import lru_cache

import reportlab.pdfbase.pdfmetrics  # noqa: F401  registra a codificação das fontes de `_tem_no_pdf`

FORA_DO_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")  # Excel e PowerPoint não aceitam

_SEM_DECOMPOSICAO = dict(zip("ŁłĐđĦħŦŧıŊŋĸ", "LlDdHhTtiNnk"))
_HIFENS = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2043\u2212\ufe63\uff0d"), "-")
_ACIMA, _ABAIXO = "\u2070\xb9\xb2\xb3\u2074-\u2079\u207b", "\u2080-\u2089\u208b"  # expoentes e índices
_RISCOS = "\u0335\u0336\u0337\u0338"  # riscam o que vem antes: mudam o sentido


def moeda(valor):
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def em_uma_linha(texto):
    """O campo de uma linha do navegador tira as quebras; sem isto, um texto antigo pareceria mudado."""
    return " ".join(re.sub(r"[\r\n]", "", texto or "").split())


def ate(limite, texto):
    """Corta como o `maxlength` da tela conta: ali cada quebra de linha vale uma letra, e no envio chegam duas."""
    return (texto or "").replace("\r\n", "\n").strip()[:limite]


def nome_visivel(texto):
    """Um nome numa linha só, sem caracteres invisíveis. Vazio se não sobrar letra nem número."""
    limpo = "".join(c for c in " ".join((texto or "").split()) if unicodedata.category(c) not in ("Cc", "Cf"))
    limpo = " ".join(limpo.split())  # o que saiu podia estar entre dois espaços
    # Os quatro contam como letra, mas aparecem em branco.
    return limpo if any(c.isalnum() and c not in "\u115f\u1160\u3164\uffa0" for c in limpo) else ""


def _com_hifen_comum(texto):
    """Hífens e menos parecidos viram `-`, e o que não aparece na tela sai."""
    texto = re.sub(r"[^\S\n]", " ", (texto or "").translate(_HIFENS))
    return "".join(c for c in texto if c == "\n" or unicodedata.category(c) not in ("Cc", "Cf"))


def chave_de_pagamento(texto):
    """Chave PIX ou de carteira digital, copiada muitas vezes de uma conversa ou de um PDF."""
    return " ".join(_com_hifen_comum(texto).split())


CARTEIRA = "Carteira Digital"
MAIOR_CONTA = 30  # a chave da carteira, que fica no mesmo campo, vai até o tamanho dele


def nome_do_banco(texto):
    """Quem escolhe "Outro" e digita carteira digital está falando da opção que já existe na lista."""
    return CARTEIRA if " ".join((texto or "").split()).casefold() == CARTEIRA.casefold() else texto


OUTRO_BANCO = "Outro"  # a opção da lista para quem vai digitar o nome
FALTA_O_BANCO = "Digite o nome do banco."
FALTA_A_CHAVE = "Informe a chave da carteira digital."


def banco_sem_nome(texto):
    """A palavra "Outro" diz só que o banco não está na lista."""
    return nome_visivel(texto).casefold() in ("", OUTRO_BANCO.casefold())


def erro_da_chave_da_carteira(chave):
    """Por que o texto não serve como chave de carteira digital, ou vazio."""
    if not nome_visivel(chave):
        return FALTA_A_CHAVE
    so_numeros = re.sub(r"[\s.()/+-]", "", chave)
    if len(so_numeros) < 10 and re.fullmatch(r"\d*[xX]?", so_numeros):  # o telefone com DDD tem 10
        return "Isto parece o número de uma conta. Informe a chave: e-mail, CPF ou telefone com DDD."
    return ""


@lru_cache(maxsize=4096)  # o documento pergunta letra por letra, e são sempre as mesmas
def _tem_no_pdf(c):
    """Nas fontes do PDF: a comum e as duas que o reportlab usa sozinho para grego, setas e sinais."""
    return any(c.encode(codigo, "ignore") for codigo in ("cp1252", "SymbolEncoding", "ZapfDingbatsEncoding"))


def imprimivel(texto):
    """O texto como o PDF consegue mostrar, sem mudar o que ele diz.

    A letra que falta na fonte sai sem o sinal (Łódź, Lodz); fração e expoente saem por extenso (1/3, 10^4); o que não
    tem equivalente vira "?".
    """
    def por_extenso(marca):
        def trocar(achado):
            if all(map(_tem_no_pdf, achado[1])):
                return achado[0]
            return marca + unicodedata.normalize("NFKC", achado[1]).translate(_HIFENS) + (" " if achado[2] else "")
        return trocar

    def letra(c):
        if _tem_no_pdf(c) or c == "\n":
            return c
        if c.isdecimal():
            return str(unicodedata.decimal(c))
        if unicodedata.category(c) in ("Mn", "Me") and c not in _RISCOS:
            return ""  # sinal solto em cima de uma letra
        partes = _SEM_DECOMPOSICAO.get(c) or unicodedata.normalize("NFKD", c)
        base = "".join(p for p in partes if not unicodedata.combining(p))
        if not base or base != partes and not c.isalpha() or not all(_tem_no_pdf(p) for p in base):
            return "?"
        return f"({base})" if c.isnumeric() and any(p.isdigit() for p in base) else base

    texto = _com_hifen_comum(unicodedata.normalize("NFC", texto or ""))
    texto = re.sub(f"[{_ACIMA}]+[\u2044\u2215][{_ABAIXO}]+", lambda a: unicodedata.normalize("NFKC", a[0]), texto)
    texto = re.sub(f"([{_ACIMA}]+)(?=(\\d?))", por_extenso("^"), texto)
    texto = re.sub(f"([{_ABAIXO}]+)(?=(\\d?))", por_extenso("_"), texto)
    # "2⅓" é 2 1/3, e não 21/3.
    texto = re.sub(
        r"(\d?)([\u2150-\u215e\u2189])",
        lambda a: a[1] + (" " if a[1] else "") + unicodedata.normalize("NFKC", a[2]), texto,
    )
    return "".join(letra(c) for c in re.sub("[\u2044\u2215]", "/", texto))


def numero(texto):
    """Número de pedido ou de página que caiba no banco, ou None."""
    texto = (texto or "").strip()
    return int(texto) if texto.isascii() and texto.isdecimal() and len(texto) <= 18 else None


MAIS_CITADOS = 20


def tempo_acabou(pks):
    """Os que ficaram para depois quando a requisição não teve tempo para todos."""
    return f"tempo acabou antes de {quais(pks)}. Nada mudou {'neles' if len(pks) > 1 else 'nele'}"


def quais(pks):
    """Os números, para a pessoa achar cada um. Numa lista enorme, os primeiros e quantos faltam."""
    texto = ", ".join(f"#{pk}" for pk in pks[:MAIS_CITADOS])
    return texto + (f" e mais {len(pks) - MAIS_CITADOS}" if len(pks) > MAIS_CITADOS else "")
