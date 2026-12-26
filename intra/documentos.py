"""Conferência de CPF e CNPJ pelos dígitos verificadores. A mesma conta está em `static/js/documentos.js`."""
import re

ERRO = "CPF ou CNPJ inválido. Confira os números."
CPF = re.compile(r"[0-9]{11}")
CNPJ = re.compile(r"[0-9A-Z]{12}[0-9]{2}")  # desde 2026, as doze primeiras posições também aceitam letras


def comparavel(valor):
    """Só as letras e os números, para saber se dois textos são o mesmo documento."""
    return re.sub(r"[^0-9A-Z]", "", (valor or "").upper())


def _limpo(valor):
    return re.sub(r"[\s./-]", "", valor or "").upper()


def _digito(texto, pesos):
    # Cada letra vale o código dela menos 48, que para os números dá o próprio número.
    resto = sum((ord(c) - 48) * peso for c, peso in zip(texto, pesos)) % 11
    return "0" if resto < 2 else str(11 - resto)


def cpf_valido(valor):
    texto = _limpo(valor)
    if not CPF.fullmatch(texto) or len(set(texto)) == 1:
        return False
    return all(_digito(texto[:n], range(n + 1, 1, -1)) == texto[n] for n in (9, 10))


def cnpj_valido(valor):
    texto = _limpo(valor)
    if not CNPJ.fullmatch(texto) or len(set(texto)) == 1:
        return False
    pesos = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)
    return all(_digito(texto[:n], pesos[13 - n:]) == texto[n] for n in (12, 13))


def valido(valor):
    return cpf_valido(valor) or cnpj_valido(valor)
