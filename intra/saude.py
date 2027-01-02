"""Se o sistema está bem: o que o vigia lê em /saude/, os sinais de cada tarefa e o aviso de erro por e-mail.

Nada aqui guarda dado de pessoa: só o tipo do erro, o lugar no código e números de pedido.
"""
import hashlib
import logging
import time
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.db import DatabaseError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone

from . import empresa
from .enderecos import SemTela
from .models import ErroDoSistema, SinalDoSistema

logger = logging.getLogger(__name__)

TODAS = "Tarefas de todo dia"
EMAIL = "Envio de e-mail"
RECUSADA = "O servidor de e-mail responde, mas recusou a mensagem."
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


def comecou():
    """Na primeira vez, já deixa a marca: se o processo morrer no meio, a página de saúde acusa."""
    try:
        primeira = not SinalDoSistema.objects.filter(nome=TODAS).exists()
    except DatabaseError as erro:
        logger.warning("Não consegui anotar que as tarefas começaram (%s)", type(erro).__name__)
        return
    if primeira:
        anotar(TODAS, False, "Começou e ainda não terminou.")


def anotar_email(saiu, quando, no_teste=False, mensagem_recusada=False):
    """O que vale é o que está gravado: o site e as tarefas são processos diferentes. Sem novidade, grava a cada 10 minutos."""
    try:
        sinal = SinalDoSistema.objects.filter(nome=EMAIL).first()
    except DatabaseError:
        return
    if saiu and sinal and not com_problema(sinal) and sinal.ok_em > quando - timedelta(minutes=10):
        return
    if saiu and no_teste and sinal and com_problema(sinal) and sinal.texto == RECUSADA:
        return  # o teste para antes de mandar a mensagem: só um envio de verdade mostra que ela voltou a passar
    texto = "O servidor de e-mail aceitou o envio." if saiu else "O servidor de e-mail não respondeu ou não aceitou o remetente (DEFAULT_FROM_EMAIL)."
    anotar(EMAIL, saiu, RECUSADA if mensagem_recusada else texto, quando)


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
            erro, avisar, ultimo = _guardar(tipo, onde, linha, rota, vezes)
        except DatabaseError as falha:
            logger.warning("Um erro não foi guardado (%s)", type(falha).__name__)
            agora = time.monotonic()
            if _sem_banco["ultimo"] is None or agora - _sem_banco["ultimo"] > 60 * 60:
                _sem_banco["ultimo"] = agora
                _mandar(tipo, onde, linha, rota, "O banco de dados não aceitou guardar este erro.")
            return
        extra = f"Já saíram {AVISOS_POR_DIA} avisos em 24 horas. Até abrir vaga, os próximos erros só aparecem no painel." if ultimo else ""
        if avisar and not _mandar(tipo, onde, linha, rota, extra):
            ErroDoSistema.objects.filter(pk=erro.pk).update(avisado_em=None)
    except Exception as falha:
        logger.warning("Não consegui registrar um erro (%s)", type(falha).__name__)


def _guardar(tipo, onde, linha, rota, vezes):
    agora = timezone.now()
    # Fora do código do sistema, o mesmo lugar serve a telas diferentes: a tela separa um defeito do outro.
    do_sistema = onde.startswith(("intra/", "base/"))
    chave = hashlib.sha256(f"{tipo}|{onde}|{'' if do_sistema else rota}".encode()).hexdigest()
    with transaction.atomic():
        if connection.vendor == "postgresql":  # um por vez, para a conta dos avisos do dia fechar
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(hashtext('intra.saude.avisos'))")
        erro, _ = ErroDoSistema.objects.get_or_create(
            chave=chave, defaults={"tipo": tipo[:100], "onde": onde[:250], "primeiro_em": agora, "ultimo_em": agora}
        )
        este = ErroDoSistema.objects.filter(pk=erro.pk)
        avisar, ultimo = False, False
        if settings.AVISO_DE_ERRO_EMAIL and not settings.DEMO:
            hoje = ErroDoSistema.objects.filter(avisado_em__gt=agora - timedelta(days=1)).count()
            cabe = hoje < AVISOS_POR_DIA
            # Quem marca primeiro manda: dois processos não avisam do mesmo erro. Sem vaga hoje, avisa na próxima vez.
            marcou = este.filter(Q(avisado_em=None) | Q(ultimo_em__lt=agora - CALADO)).update(avisado_em=agora if cabe else None)
            avisar, ultimo = bool(cabe and marcou), hoje + 1 == AVISOS_POR_DIA
        este.update(ultimo_em=agora, vezes=F("vezes") + vezes, linha=linha, rota=rota[:200])
    return erro, avisar, ultimo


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
