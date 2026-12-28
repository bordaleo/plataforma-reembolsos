"""Trabalho que a tela não espera, para a resposta não dizer, pela demora, o que ele encontrou."""
import logging
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import connections

logger = logging.getLogger(__name__)
_fila = ThreadPoolExecutor(max_workers=2, thread_name_prefix="segundo-plano")


def _rodar(tarefa, args):
    try:
        tarefa(*args)
    except Exception:
        logger.exception("Falha em segundo plano: %s", getattr(tarefa, "func", tarefa).__name__)


def _rodar_e_fechar(tarefa, args):
    try:
        _rodar(tarefa, args)
    finally:
        connections.close_all()


def depois(tarefa, *args):
    """Quem pediu não fica sabendo do resultado: a tarefa registra as próprias falhas."""
    if settings.TAREFAS_NA_HORA:
        _rodar(tarefa, args)
    else:
        _fila.submit(_rodar_e_fechar, tarefa, args)
