"""Gravação do cadastro da pessoa, com a conta parada enquanto grava."""

from .forms import EditarPagamentoForm
from .models import PerfilSolicitante
from .pessoas import foi_excluida, travar_contas

PAGAMENTO = (
    "forma_pagamento", "chave_pix", "banco_pix", "cpf_pix",
    "banco", "agencia", "conta_tipo", "conta_numero", "cpf_transferencia",
)


def travar(user_id, quem=None):
    """A conta e o cadastro como estão agora, até o fim da transação. (None, None) se já foi excluída.

    A exclusão apaga o cadastro e cria outro: gravar no que a tela leu antes daria erro. `no_key` porque o registro
    de trocas aponta para quem trocou, e duas pessoas podem mudar o cadastro uma da outra. A exclusão ainda espera.
    Por isso também segura a conta de quem troca.
    """
    user = travar_contas(user_id, quem.pk if quem else user_id).get(user_id)
    if not user or foi_excluida(user):
        return None, None
    return user, PerfilSolicitante.objects.get_or_create(user=user)[0]


def _pagamento(perfil):
    return [getattr(perfil, campo) or "" for campo in PAGAMENTO]


def salvar_pagamento(perfil, dados):
    """Devolve o formulário e se o destino do dinheiro mudou."""
    antes = _pagamento(perfil)
    form = EditarPagamentoForm(dados, instance=perfil)
    if not form.is_valid():
        return form, False
    form.save()
    perfil.refresh_from_db()
    return form, _pagamento(perfil) != antes
