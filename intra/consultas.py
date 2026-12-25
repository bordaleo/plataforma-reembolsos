"""Registro de quem viu CPF, chave PIX ou conta de outra pessoa.

Chame `registrar` depois de conferir a permissão e antes de entregar a resposta. Se a
gravação falhar, o erro sobe e os dados não saem.
"""
from datetime import timedelta

from django.utils import timezone

from .models import ConsultaDados
from .pessoas import nome_de
from .protecao import CAMPOS

SEM_REPETIR = timedelta(minutes=10)


def tem_dados(objeto):
    """Se o cadastro ou o pedido traz algum dado protegido. Aceita None."""
    return any(getattr(objeto, campo) for campo in CAMPOS.get(type(objeto).__name__, ()))


def registrar(quem, dona, onde, pedido=None):
    """Guarda a consulta. O próprio dado não conta, nem a mesma consulta em 10 minutos."""
    if quem.pk == dona.pk:
        return
    consulta = {"quem": quem, "pessoa": dona, "onde": onde, "pedido": pedido}
    if not ConsultaDados.objects.filter(**consulta, criado_em__gt=timezone.now() - SEM_REPETIR).exists():
        ConsultaDados.objects.create(**consulta)


def registrar_pedido(quem, sol, onde):
    """Telas que mostram os dados do pedido e os do cadastro de quem pediu."""
    if tem_dados(sol) or tem_dados(getattr(sol.user, "perfil_solicitante", None)):
        registrar(quem, sol.user, onde, sol.pk)


ULTIMAS = 20


def de(pessoa, todas=False):
    """Quem consultou os dados desta pessoa: as últimas vezes ou todas."""
    consultas = pessoa.consultas_recebidas.select_related("quem__perfil_solicitante")
    if not todas:
        consultas = consultas[:ULTIMAS]
    return [
        {
            "nome": nome_de(c.quem) if c.quem else "Conta excluída",
            "onde": c.get_onde_display(),
            "pedido": c.pedido,
            "quando": c.criado_em,
        }
        for c in consultas
    ]
