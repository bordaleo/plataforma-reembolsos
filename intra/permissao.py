"""Regras de quem pode ver uma solicitação.

Fonte única: PDF, comprovantes e detalhe perguntam aqui.
"""
from .models import RegraUsuario, SolicitacaoReembolso


def tem_papel(user, papel):
    return user.is_authenticated and user.regras_usuario.filter(role=papel).exists()


def eh_gestor_indicado(user, solicitacao):
    """Vale a conta ligada ao pedido, não o nome: duas pessoas podem ter o mesmo nome."""
    return solicitacao.gestor_id is not None and solicitacao.gestor_id == user.pk


def pode_decidir_como_gestor(user, solicitacao):
    """Primeira aprovação: só o gestor indicado, e nunca no próprio pedido."""
    return (
        solicitacao.user_id != user.pk
        and tem_papel(user, RegraUsuario.ROLE_GESTOR)
        and eh_gestor_indicado(user, solicitacao)
    )


def pode_ver_solicitacao(user, solicitacao):
    """Solicitante, financeiro (gestor administrativo) e o gestor daquela solicitação."""
    if not user.is_authenticated:
        return False
    if solicitacao.user_id == user.pk:
        return True
    if tem_papel(user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
        return True
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return False
    return tem_papel(user, RegraUsuario.ROLE_GESTOR) and (
        solicitacao.aprovado_por_gestor_id == user.pk
        or eh_gestor_indicado(user, solicitacao)
    )
