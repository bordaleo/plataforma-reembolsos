"""Regras de quem pode ver uma solicitação e mudar a entrada de uma conta.

Fonte única: PDF, comprovantes, detalhe e cadastros perguntam aqui.
"""
from .models import RegraUsuario, SolicitacaoReembolso
from .pessoas import conta_que_assina_como_gestor


def tem_papel(user, papel):
    return user.is_authenticated and user.regras_usuario.filter(role=papel).exists()


def pode_mudar_entrada(user, pessoa):
    """Trocar senha ou e-mail de outra pessoa. As contas de administrador e do financeiro mudam só no painel."""
    return pessoa.pk == user.pk or not (
        pessoa.is_superuser or pessoa.is_staff or tem_papel(pessoa, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
    )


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


def assina_como_gestor(user, solicitacao):
    conta = conta_que_assina_como_gestor(solicitacao)
    return conta is not None and conta.pk == user.pk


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
    if solicitacao.pago and assina_como_gestor(user, solicitacao):
        return True  # quem precisa assinar tem de poder ler, mesmo que não seja mais gestor
    return tem_papel(user, RegraUsuario.ROLE_GESTOR) and (
        solicitacao.aprovado_por_gestor_id == user.pk
        or eh_gestor_indicado(user, solicitacao)
    )
