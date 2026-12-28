"""O log do servidor sem dado de pessoa, e o aviso quando algo dá erro.

O `settings` usa este módulo antes de os modelos existirem: não os importe aqui em cima.
"""
import copy
import logging
import re
import threading
import time
import traceback
from pathlib import Path

from django.conf import settings

ESPERA = 60  # segundos: o mesmo erro muitas vezes seguidas vira uma gravação só
MAIS_ERROS = 500  # tipos de erro lembrados por processo

# O Django escreve o endereço inteiro. Deste, o log não precisa do resto, nem quando a tela não chegou a abrir.
# O segundo caso é a parte do código que ninguém adivinha, para quando o começo do endereço veio torto.
_LINK_PESSOAL = re.compile("(redefinir-senha).*|[0-9a-f]{32}", re.DOTALL | re.IGNORECASE)

_neste_aviso = threading.local()
_vistos, _trava = {}, threading.Lock()


def motivo(erro):
    """O erro sem dado de ninguém: vai para o log do servidor.

    O texto do banco traz o dado que causou o erro, e o do disco, o nome do comprovante.
    """
    detalhe = getattr(erro, "strerror", None) or getattr(erro.__cause__, "pgcode", None)
    return type(erro).__name__ + (f", {detalhe}" if detalhe else "")


class SemDados(logging.Formatter):
    """Mostra onde o erro aconteceu e de que tipo é, sem o texto dele. Com DEBUG, na máquina de quem programa, mostra tudo."""

    def format(self, registro):
        if not settings.DEBUG and _LINK_PESSOAL.search(texto := registro.getMessage()):
            registro = copy.copy(registro)
            registro.msg, registro.args = "%s", (_LINK_PESSOAL.sub(r"\1...", texto),)
        return super().format(registro)

    def formatException(self, exc_info):
        if settings.DEBUG:
            return super().formatException(exc_info)
        partes, erro, vistos = [], exc_info[1], set()
        while erro and id(erro) not in vistos:
            vistos.add(id(erro))
            partes.append("".join(traceback.format_tb(erro.__traceback__)) + motivo(erro))
            erro = erro.__cause__ or (None if erro.__suppress_context__ else erro.__context__)
        return "\nDepois deste erro, veio o outro:\n".join(reversed(partes))


def _onde(registro):
    """Arquivo, função e linha do sistema onde o erro nasceu. Sem nada do sistema no caminho, onde ele nasceu, seja qual for."""
    lugares = [(registro.pathname, registro.funcName, registro.lineno)]
    if registro.exc_info and registro.exc_info[2]:
        lugares = [(q.f_code.co_filename, q.f_code.co_name, linha) for q, linha in traceback.walk_tb(registro.exc_info[2])]
    arquivo, funcao, linha = ([lugar for lugar in lugares if _do_sistema(lugar[0])] or lugares)[-1]
    arquivo = Path(arquivo)
    if _do_sistema(arquivo):
        arquivo = arquivo.relative_to(settings.BASE_DIR)
    else:
        arquivo = Path(*arquivo.parts[-2:])  # sem as pastas do servidor
    return arquivo.as_posix(), funcao, linha


def _do_sistema(arquivo):
    return any(Path(arquivo).is_relative_to(Path(settings.BASE_DIR) / pasta) for pasta in ("intra", "base"))


class AvisaErro(logging.Handler):
    """Manda para `saude.registrar_erro` cada erro que chega ao log. Leva só o lugar e o tipo, nunca o texto."""

    def __init__(self):
        super().__init__(logging.ERROR)

    def emit(self, registro):
        # Endereço errado digitado por robô não é defeito. Resposta 503 sem erro é a própria página de saúde.
        if registro.name.startswith("django.security") or (registro.name == "django.request" and not registro.exc_info):
            return
        if getattr(_neste_aviso, "sim", False):
            return  # o aviso de erro que falha não gera outro aviso
        _neste_aviso.sim = True
        try:
            self._mandar(registro)
        except Exception:
            self.handleError(registro)
        finally:
            _neste_aviso.sim = False

    def _mandar(self, registro):
        from . import saude, segundo_plano

        arquivo, funcao, linha = _onde(registro)
        tipo = registro.exc_info[0].__name__ if registro.exc_info and registro.exc_info[0] else "Anotado no log"
        rota = getattr(getattr(getattr(registro, "request", None), "resolver_match", None), "route", "") or ""
        vezes = quantas((tipo, arquivo, funcao, rota))
        if vezes:
            segundo_plano.depois(saude.registrar_erro, tipo, f"{arquivo}, em {funcao}", linha, rota, vezes)

    def handleError(self, registro):
        """O padrão escreveria o registro inteiro na saída, com o texto do erro."""


def quantas(chave):
    """Quantas vezes gravar agora. Zero: já gravou há menos de um minuto, e esta fica somada para a próxima."""
    agora = time.monotonic()
    with _trava:
        if chave not in _vistos and len(_vistos) >= MAIS_ERROS:
            return 0
        ultima, juntas = _vistos.get(chave, (None, 0))
        if ultima is not None and agora - ultima < ESPERA:
            _vistos[chave] = ultima, juntas + 1
            return 0
        _vistos[chave] = agora, 0
        return juntas + 1
