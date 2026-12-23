"""Situação de um pedido: o que mostrar e como o financeiro a altera."""
from django.utils import timezone

from . import assinaturas
from .models import SolicitacaoReembolso


def _formatar_acao_historico(acao):
    """Formata o nome da ação do histórico para exibição amigável."""
    acoes_formatadas = {
        "ALTERACAO_DATA_PAGAMENTO": "Alteração de Data de Pagamento",
        "PROGRAMACAO_PAGAMENTO": "Programação de Pagamento",
        "APROVACAO_GESTOR": "Aprovação pelo Gestor",
        "REJEICAO_GESTOR": "Rejeição pelo Gestor",
        "APROVACAO_GESTOR_ADMIN": "Aprovação pelo Gestor Administrativo",
        "REJEICAO_GESTOR_ADMIN": "Rejeição pelo Gestor Administrativo",
        "PAGAMENTO_REALIZADO": "Pagamento Realizado",
        "CONCLUSAO": "Conclusão",
    }
    return acoes_formatadas.get(acao, acao.replace("_", " ").title())


def _get_status_descritivo(solicitacao):
    """
    Retorna o status descritivo da solicitação baseado nos status_gestor e status_gestor_admin.
    Retorna: 'rascunho', 'aguardando_gestor', 'aguardando_gestor_admin', 'aguardando_pagamento', 'pagamento_agendado', 
             'pago_aguardando_assinaturas', 'rejeitado', 'concluido'
    """
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return 'rascunho'

    # Se foi concluído (verificar status ou campo concluido)
    if solicitacao.status == SolicitacaoReembolso.STATUS_CONCLUIDO or solicitacao.concluido:
        return 'concluido'
    
    # Se foi rejeitado pelo gestor, está rejeitado (mas pode ser editado)
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        return 'rejeitado_gestor'
    
    # Se foi rejeitado pelo gestor administrativo, está rejeitado (mas pode ser editado)
    if solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        return 'rejeitado_gestor_admin'
    
    # Se foi pago e está aguardando assinaturas
    if solicitacao.pago and (
        solicitacao.envelope_id_docusign or assinaturas.interna(solicitacao)
    ):
        # Verificar status do DocuSign
        status_docusign = solicitacao.status_docusign or ''
        if status_docusign.lower() in ['completed', 'signed']:
            # Quando todas as partes assinarem, está concluído automaticamente
            return 'concluido'
        else:
            return 'pago_aguardando_assinaturas'
    
    # Se tem pagamento agendado (status PAGAMENTO_AGENDADO)
    if solicitacao.status == SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO:
        return 'pagamento_agendado'
    
    # Se está aguardando pagamento (aprovado pelo gestor admin mas não pago e sem data programada)
    if solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO and not solicitacao.pago:
        return 'aguardando_pagamento'
    
    # Se foi aprovado pelo gestor, está aguardando gestor administrativo
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_APROVADO:
        return 'aguardando_gestor_admin'
    
    # Se ainda não foi processado pelo gestor, está aguardando gestor
    if solicitacao.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE:
        return 'aguardando_gestor'
    
    # Fallback
    return 'aguardando_gestor'


# O nome e a cor de cada situação, iguais em todas as telas.
SITUACOES = {
    "rascunho": ("Rascunho", "cinza"),
    "aguardando_gestor": ("Aguarda gestor", "ambar"),
    "aguardando_gestor_admin": ("Aguarda financeiro", "ambar"),
    "aguardando_pagamento": ("Aguarda pagamento", "azul"),
    "pagamento_agendado": ("Pagamento agendado", "azul"),
    "pago_aguardando_assinaturas": ("Aguarda assinatura", "azul"),
    "rejeitado_gestor": ("Rejeitado pelo gestor", "vermelho"),
    "rejeitado_gestor_admin": ("Rejeitado pelo financeiro", "vermelho"),
    "concluido": ("Concluído", "verde"),
}


def nome_da_situacao(situacao):
    return SITUACOES.get(situacao, (situacao, ""))[0]


def etiqueta(situacao):
    nome, cor = SITUACOES.get(situacao, ("Em processo", "cinza"))
    return {"nome": nome, "cor": cor}


# O financeiro pode pôr o pedido em qualquer situação, menos devolver ao rascunho.
STATUS_ADMIN_CHOICES = [(chave, nome) for chave, (nome, _) in SITUACOES.items() if chave != "rascunho"]
STATUS_ADMIN_LABELS = dict(STATUS_ADMIN_CHOICES)


def _aplicar_status_admin(sol, status_alvo, usuario):
    """Ajusta os campos internos para o status descritivo escolhido pelo gestor administrativo."""
    if status_alvo not in STATUS_ADMIN_LABELS:
        return
    agora = timezone.now()
    S = SolicitacaoReembolso

    if status_alvo == "aguardando_gestor":
        sol.status = S.STATUS_PENDENTE
        sol.status_gestor = S.STATUS_PENDENTE
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
    elif status_alvo == "aguardando_gestor_admin":
        sol.status = S.STATUS_PENDENTE
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
    elif status_alvo == "aguardando_pagamento":
        sol.status = S.STATUS_AGUARDANDO_PAGAMENTO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = False
        sol.concluido = False
        sol.data_pagamento_programada = None
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "pagamento_agendado":
        sol.status = S.STATUS_PAGAMENTO_AGENDADO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "pago_aguardando_assinaturas":
        sol.status = S.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.pago = True
        sol.concluido = False
        if not sol.pago_em:
            sol.pago_em = agora
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "rejeitado_gestor":
        sol.status = S.STATUS_REJEITADO
        sol.status_gestor = S.STATUS_REJEITADO
        sol.status_gestor_admin = S.STATUS_PENDENTE
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
    elif status_alvo == "rejeitado_gestor_admin":
        sol.status = S.STATUS_REJEITADO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_REJEITADO
        sol.pago = False
        sol.concluido = False
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
    elif status_alvo == "concluido":
        sol.status = S.STATUS_CONCLUIDO
        sol.status_gestor = S.STATUS_APROVADO
        sol.status_gestor_admin = S.STATUS_APROVADO
        sol.concluido = True
        if not sol.concluido_em:
            sol.concluido_em = agora
        if not sol.aprovado_em_gestor:
            sol.aprovado_em_gestor = agora
            sol.aprovado_por_gestor = usuario
        if not sol.aprovado_em_gestor_admin:
            sol.aprovado_em_gestor_admin = agora
            sol.aprovado_por_gestor_admin = usuario
