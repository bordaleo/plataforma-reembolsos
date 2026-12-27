"""Situação de um pedido: o que mostrar e como o financeiro a altera."""
from django.utils import timezone
from django.utils.crypto import salted_hmac

from . import assinaturas, empresa
from .models import SolicitacaoReembolso
from .pessoas import foi_excluida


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
        "PAGAMENTO_DESFEITO": "Pagamento Desfeito",
        "PROGRAMACAO_RETIRADA": "Agendamento Retirado",
        "CONCLUSAO_DESFEITA": "Conclusão Desfeita",
        "CONCLUSAO": "Conclusão",
    }
    return acoes_formatadas.get(acao) or (acao if " " in acao else acao.replace("_", " ").title())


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
    if solicitacao.pago:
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
    "pago_aguardando_assinaturas": ("Aguarda assinatura", "roxo"),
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


S = SolicitacaoReembolso
# O que fica gravado em cada situação: status, decisão do gestor, decisão do financeiro e pago.
_GRAVADO = {
    "aguardando_gestor": (S.STATUS_PENDENTE, S.STATUS_PENDENTE, S.STATUS_PENDENTE, False),
    "aguardando_gestor_admin": (S.STATUS_PENDENTE, S.STATUS_APROVADO, S.STATUS_PENDENTE, False),
    "aguardando_pagamento": (S.STATUS_AGUARDANDO_PAGAMENTO, S.STATUS_APROVADO, S.STATUS_APROVADO, False),
    "pagamento_agendado": (S.STATUS_PAGAMENTO_AGENDADO, S.STATUS_APROVADO, S.STATUS_APROVADO, False),
    "pago_aguardando_assinaturas": (S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, S.STATUS_APROVADO, S.STATUS_APROVADO, True),
    "rejeitado_gestor": (S.STATUS_REJEITADO, S.STATUS_REJEITADO, S.STATUS_PENDENTE, False),
    "rejeitado_gestor_admin": (S.STATUS_REJEITADO, S.STATUS_APROVADO, S.STATUS_REJEITADO, False),
    "concluido": (S.STATUS_CONCLUIDO, S.STATUS_APROVADO, S.STATUS_APROVADO, True),
}
REJEICOES = ("rejeitado_gestor", "rejeitado_gestor_admin")


def versao(pk):
    """Resumo do pedido como está gravado. A tela de edição o devolve, e se ele mudou a tela ficou velha."""
    sol = S.objects.get(pk=pk)
    estado = [sol.status, sol.status_gestor, sol.status_gestor_admin, sol.pago, sol.pago_em, sol.concluido,
              sol.data_pagamento_programada, sol.motivo_rejeicao_gestor, sol.motivo_rejeicao_gestor_admin,
              # Do DocuSign conta o que muda a situação. "Enviado" virar "entregue" não envelhece a tela.
              sol.envelope_id_docusign or "", _get_status_descritivo(sol)]
    return salted_hmac("versao-do-pedido", repr((estado, assinaturas.retrato(sol)))).hexdigest()


def versoes(pks):
    """A versão de cada pedido da lista, para a tela devolver ao decidir. Ler antes dos dados mostrados."""
    achadas = {}
    for pk in pks:
        try:
            achadas[pk] = versao(pk)
        except S.DoesNotExist:
            pass  # excluído agora; sem versão, a decisão é recusada
    return achadas


MODIFICADA = "Modificada pelo gestor administrativo"


def gestor_decidiu(sol):
    """A primeira decisão foi do próprio gestor, e não do financeiro em Modificar.

    Pelo histórico, porque o gestor do pedido pode ter mudado depois. Sem nenhum dos dois registros, vale a pessoa.
    """
    if not sol.aprovado_em_gestor:  # pedido antigo, sem esse registro
        return True
    acoes = set(sol.historico.filter(criado_em__gte=sol.aprovado_em_gestor).values_list("acao", flat=True))
    if acoes & {"Aprovada pelo gestor", "Rejeitada pelo gestor", "APROVACAO_GESTOR", "REJEICAO_GESTOR"}:
        return True
    return (
        MODIFICADA not in acoes
        and sol.aprovado_por_gestor_id is not None and sol.aprovado_por_gestor_id == sol.gestor_id
    )


def passou_do_gestor(descritivo):
    """Situação em que a aprovação do gestor já vale e o pedido segue para o pagamento."""
    return descritivo not in REJEICOES and _GRAVADO[descritivo][1] == S.STATUS_APROVADO


def deixa_de_ser_pago(alvo):
    return alvo in _GRAVADO and not _GRAVADO[alvo][3]


def aprovador_saiu(sol, alvo=""):
    """Quem aprovou como gestor teve a conta excluída: não há quem assine, e outra pessoa precisa aprovar.

    O pedido pago guarda quem aprovou, a não ser que a mudança para `alvo` desfaça o pagamento.
    """
    quem = sol.aprovado_por_gestor
    continua_pago = sol.pago and (not alvo or _GRAVADO[alvo][3])
    return bool(quem) and not continua_pago and foi_excluida(quem)


def _mesma_pessoa_nas_duas(sol, alvo, usuario):
    """A mudança decidiria o pedido, ou desfaria o pagamento, com as duas aprovações na mesma pessoa."""
    if alvo in REJEICOES and alvo == _get_status_descritivo(sol):
        return False  # só o motivo muda
    if sol.pago and _GRAVADO[alvo][3]:
        return False  # já foi pago: não há decisão nova, só o andamento
    _, do_gestor, do_financeiro, _ = _GRAVADO[alvo]
    if do_gestor != S.STATUS_APROVADO or do_financeiro == S.STATUS_PENDENTE:
        return False
    da_a_primeira = sol.status_gestor != S.STATUS_APROVADO or aprovador_saiu(sol, alvo)
    da_a_segunda = sol.status_gestor_admin != do_financeiro
    primeira = usuario.pk if da_a_primeira else sol.aprovado_por_gestor_id
    segunda = usuario.pk if da_a_segunda else sol.aprovado_por_gestor_admin_id
    # O pago pode ter as duas da mesma pessoa. Desfeito o pagamento, elas voltariam a valer para pagar de novo.
    # Um registro antigo pode estar concluído sem a marca de pago.
    muda = da_a_primeira or da_a_segunda or sol.pago or sol.concluido or sol.status == S.STATUS_CONCLUIDO
    return muda and primeira is not None and primeira == segunda


def escolhas_sem_repetir_pessoa(sol, usuario):
    """As situações de Modificar que não deixam as duas aprovações com esta pessoa, se a empresa exigir duas."""
    exige = empresa.atual().pessoas_diferentes
    return [alvo for alvo in STATUS_ADMIN_LABELS if not (exige and _mesma_pessoa_nas_duas(sol, alvo, usuario))]


def erro_da_mudanca(sol, alvo, usuario, motivo, data):
    """Por que o financeiro não pode pôr o pedido nesta situação, ou vazio."""
    if alvo == "concluido" and not sol.pago:
        return "Este pedido ainda não foi pago. Para registrar o pagamento, escolha Aguarda assinatura."
    if sol.so_gestor_decide and alvo != _get_status_descritivo(sol) and _GRAVADO[alvo][1] != S.STATUS_PENDENTE:
        return (
            "O valor deste pedido aumentou, e só o gestor indicado pode aprovar ou rejeitar. "
            "Se ele não puder, indique outro gestor e deixe a situação em Aguarda gestor."
        )
    if alvo == "rejeitado_gestor_admin" and alvo != _get_status_descritivo(sol) and sol.status_gestor != S.STATUS_APROVADO:
        # Esta situação diz que o gestor aprovou. Sem isso, o pedido corrigido voltaria sem passar por ele.
        return "O gestor ainda não aprovou este pedido. Para rejeitar agora, escolha Rejeitado pelo gestor."
    if alvo == "rejeitado_gestor" and alvo != _get_status_descritivo(sol) and sol.status_gestor == S.STATUS_APROVADO:
        # Trocaria quem aprovou por quem rejeitou, e o gestor apareceria recusando o que aprovou.
        return "Este pedido já passou pela primeira aprovação. Para rejeitar agora, escolha Rejeitado pelo financeiro."
    if (
        sol.user_id == usuario.pk
        and _GRAVADO[alvo][1] == S.STATUS_APROVADO
        and (sol.status_gestor != S.STATUS_APROVADO or aprovador_saiu(sol, alvo))
    ):
        return "Você não pode aprovar o próprio pedido no lugar do gestor."
    if alvo not in escolhas_sem_repetir_pessoa(sol, usuario):
        return (
            "As duas aprovações precisam ser de pessoas diferentes. "
            "Deixe em Aguarda financeiro: quem não deu a primeira aprovação dá a segunda."
        )
    if alvo in REJEICOES and not motivo:
        return "É obrigatório informar o motivo da rejeição."
    if alvo == "pagamento_agendado" and (not data or data <= timezone.localdate()):
        return "Para agendar o pagamento, informe uma data a partir de amanhã."
    return ""


def _decidir(sol, sufixo, decisao, usuario, motivo, alvo=""):
    """Grava a decisão do gestor ou do financeiro em nome de quem a tomou agora. A que já valia fica como está."""
    outra_pessoa = sufixo == "gestor" and decisao == S.STATUS_APROVADO and aprovador_saiu(sol, alvo)
    if getattr(sol, f"status_{sufixo}") == decisao and not outra_pessoa:
        if decisao == S.STATUS_REJEITADO:
            setattr(sol, f"motivo_rejeicao_{sufixo}", motivo)
        return
    decidiu = decisao != S.STATUS_PENDENTE
    setattr(sol, f"status_{sufixo}", decisao)
    setattr(sol, f"aprovado_por_{sufixo}", usuario if decidiu else None)
    setattr(sol, f"aprovado_em_{sufixo}", timezone.now() if decidiu else None)
    setattr(sol, f"motivo_rejeicao_{sufixo}", motivo if decisao == S.STATUS_REJEITADO else "")


def _aplicar_status_admin(sol, alvo, usuario, motivo="", data=None):
    """Põe o pedido na situação escolhida pelo financeiro. Quem chama já conferiu `erro_da_mudanca`."""
    sol.status, do_gestor, do_financeiro, pago = _GRAVADO[alvo]
    _decidir(sol, "gestor", do_gestor, usuario, motivo, alvo)
    _decidir(sol, "gestor_admin", do_financeiro, usuario, motivo)
    # A data só vale para o pedido agendado: se sobrasse, pagaria sozinha depois.
    sol.data_pagamento_programada = data if alvo == "pagamento_agendado" else None
    # Pago de novo é outro pagamento: a data do que foi desfeito não vale.
    antes, sol.pago = sol.pago_em if sol.pago else None, pago
    sol.pago_em = (antes or timezone.now()) if pago else None
    sol.concluido = alvo == "concluido"
    sol.concluido_em = (sol.concluido_em or timezone.now()) if sol.concluido else None
