"""Se o sistema está bem: o que o vigia lê em /saude/, os sinais de cada tarefa e o aviso de erro por e-mail.

Nada aqui guarda dado de pessoa: só o tipo do erro, o lugar no código e números de pedido.
"""
import hashlib
import logging
import time
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import DatabaseError, transaction
from django.db.models import F, Q
from django.utils import timezone

from . import empresa
from .enderecos import SemTela
from .models import ErroDoSistema, SinalDoSistema

logger = logging.getLogger(__name__)

TODAS = "Tarefas de todo dia"
EMAIL = "Envio de e-mail"
ATRASO = timedelta(hours=30)  # o agendador roda uma vez por dia, com folga para um dia mais demorado
CALADO = timedelta(days=7)  # o erro que volta depois disto avisa de novo
AVISOS_POR_DIA = 10

_sem_banco = {"ultimo": None}


def anotar(nome, deu_certo, texto="", quando=None):
    """O último resultado de uma tarefa. Falhar aqui não pode derrubar o que já foi feito."""
    try:
        with transaction.atomic():
            campos = {"ok_em" if deu_certo else "falhou_em": quando or timezone.now(), "texto": texto[:1000]}
            SinalDoSistema.objects.update_or_create(nome=nome, defaults=campos)
    except Exception as erro:
        logger.warning("Não consegui anotar a saúde de %s (%s)", nome, type(erro).__name__)


def com_problema(sinal):
    """O último resultado foi ruim, ou as tarefas de todo dia pararam de rodar."""
    falhou = sinal.falhou_em and (not sinal.ok_em or sinal.falhou_em > sinal.ok_em)
    return bool(falhou or (sinal.nome == TODAS and sinal.ultima_vez < timezone.now() - ATRASO))


def problemas():
    """Os nomes do que está com problema. Vazio: tudo certo."""
    return [sinal.nome for sinal in SinalDoSistema.objects.all() if com_problema(sinal)]


def registrar_erro(tipo, onde, linha=0, rota="", vezes=1):
    """Guarda o erro e avisa por e-mail na primeira vez. Chamado em segundo plano: nada daqui pode virar outro erro."""
    try:
        try:
            erro, avisar = _guardar(tipo, onde, linha, rota, vezes)
        except DatabaseError:
            agora = time.monotonic()
            if _sem_banco["ultimo"] is None or agora - _sem_banco["ultimo"] > 60 * 60:
                _sem_banco["ultimo"] = agora
                _mandar(tipo, onde, linha, rota, "O banco de dados não aceitou guardar este erro.")
            return
        if avisar and not _mandar(tipo, onde, linha, rota):
            ErroDoSistema.objects.filter(pk=erro.pk).update(avisado_em=None)
    except Exception as falha:
        logger.warning("Não consegui registrar um erro (%s)", type(falha).__name__)


def _guardar(tipo, onde, linha, rota, vezes):
    agora = timezone.now()
    chave = hashlib.sha256(f"{tipo}|{onde}".encode()).hexdigest()
    with transaction.atomic():
        erro, _ = ErroDoSistema.objects.get_or_create(
            chave=chave, defaults={"tipo": tipo[:100], "onde": onde[:250], "primeiro_em": agora, "ultimo_em": agora}
        )
        este = ErroDoSistema.objects.filter(pk=erro.pk)
        avisar = False
        if settings.AVISO_DE_ERRO_EMAIL and not settings.DEMO:
            hoje = ErroDoSistema.objects.filter(avisado_em__gt=agora - timedelta(days=1)).count()
            # Quem marca primeiro manda: dois processos não avisam do mesmo erro.
            avisar = hoje < AVISOS_POR_DIA and bool(
                este.filter(Q(avisado_em=None) | Q(ultimo_em__lt=agora - CALADO)).update(avisado_em=agora)
            )
        este.update(ultimo_em=agora, vezes=F("vezes") + vezes, linha=linha, rota=rota[:200])
    return erro, avisar


def _mandar(tipo, onde, linha, rota, extra=""):
    """Devolve se o e-mail saiu."""
    if not settings.AVISO_DE_ERRO_EMAIL or settings.DEMO:
        return False
    try:
        nome = empresa.atual().nome
    except DatabaseError:
        nome = "Reeflua"
    try:
        endereco = SemTela().endereco
    except ValueError:
        endereco = "não definido"
    linhas = [
        "Aconteceu um erro no sistema.", "",
        f"Sistema: {nome}", f"Endereço: {endereco}", f"Quando: {timezone.localtime():%d/%m/%Y %H:%M}",
        f"Tipo: {tipo}", f"Onde: {onde}" + (f", linha {linha}" if linha else ""),
    ]
    if rota:
        linhas.append(f"Tela: /{rota}")
    linhas += [
        "", *([extra] if extra else []),
        "O texto do erro não vai no e-mail, porque pode ter dado de pessoas. Veja os detalhes no painel administrativo, em Erros "
        "do sistema, e no log do servidor.",
        "Se o mesmo erro continuar, este aviso não se repete.",
    ]
    try:
        send_mail(f"{nome} - Erro no sistema: {tipo}", "\n".join(linhas), settings.DEFAULT_FROM_EMAIL, settings.AVISO_DE_ERRO_EMAIL)
    except Exception as erro:
        logger.warning("O aviso de erro não saiu por e-mail (%s)", type(erro).__name__)
        return False
    return True
