"""Limpeza de textos e números que chegam das telas."""
import re


def em_uma_linha(texto):
    """O campo de uma linha do navegador tira as quebras; sem isto, um texto antigo pareceria mudado."""
    return " ".join(re.sub(r"[\r\n]", "", texto or "").split())


def sem_nulo(texto):
    """O PostgreSQL recusa o caractere nulo, que nenhum teclado digita."""
    return (texto or "").replace("\x00", "").strip()


def numero(texto):
    """Número de pedido ou de página que caiba no banco, ou None."""
    texto = (texto or "").strip()
    return int(texto) if texto.isascii() and texto.isdecimal() and len(texto) <= 18 else None
