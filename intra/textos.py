"""Limpeza de textos e números que chegam das telas."""
import re
import unicodedata

FORA_DO_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")  # Excel e PowerPoint não aceitam

_SEM_DECOMPOSICAO = dict(zip("ŁłĐđĦħŦŧıŊŋĸ", "LlDdHhTtiNnk"))


def em_uma_linha(texto):
    """O campo de uma linha do navegador tira as quebras; sem isto, um texto antigo pareceria mudado."""
    return " ".join(re.sub(r"[\r\n]", "", texto or "").split())


def nome_visivel(texto):
    """Um nome numa linha só, sem caracteres invisíveis. Vazio se não sobrar letra nem número."""
    limpo = "".join(c for c in " ".join((texto or "").split()) if unicodedata.category(c) not in ("Cc", "Cf"))
    # Os quatro contam como letra, mas aparecem em branco.
    return limpo if any(c.isalnum() and c not in "\u115f\u1160\u3164\uffa0" for c in limpo) else ""


def imprimivel(texto):
    """As fontes do PDF só têm o alfabeto ocidental: o resto sai sem o sinal (Łódź, Lodz) ou some (emojis)."""
    def letra(c):
        if c.encode("cp1252", "ignore") and unicodedata.category(c) != "Cc":
            return c
        base = _SEM_DECOMPOSICAO.get(c) or unicodedata.normalize("NFKD", c)
        return base.encode("cp1252", "ignore").decode("cp1252") or ("?" if c.isalnum() else "")

    return "".join(letra(c) for c in unicodedata.normalize("NFC", texto or ""))


def numero(texto):
    """Número de pedido ou de página que caiba no banco, ou None."""
    texto = (texto or "").strip()
    return int(texto) if texto.isascii() and texto.isdecimal() and len(texto) <= 18 else None
