"""Dados de um pedido para as janelas de detalhe. Cada tela recebe só o que pode ver."""
from django.utils.timezone import localtime

from . import empresa, repetidos
from .catalogo import _tipos_despesa_labels
from .models import CentroCusto, SolicitacaoReembolso as S
from .pedido_assinatura import _get_status_assinatura_docusign, com_aviso
from .pessoas import nome_de
from .situacao import _formatar_acao_historico, _get_status_descritivo, etiqueta
from .views.anexos import url_do_anexo

CAMPOS_DE_PAGAMENTO = (
    "forma_pagamento", "pix_chave", "pix_banco", "pix_cpf", "transf_banco", "transf_agencia",
    "transf_conta_tipo", "transf_conta_numero", "transf_cpf",
)


def _quando(data):
    return localtime(data).strftime("%d/%m/%Y %H:%M") if data else ""


def _codigos_com_descricao(itens):
    """{"2.1": "2.1 - Passagens"}, na ordem em que aparecem no pedido."""
    codigos = list(dict.fromkeys(i.cod_despesa for i in itens if i.cod_despesa))
    descricoes = {}
    for codigo, descricao in CentroCusto.objects.filter(CODIGO__in=codigos).order_by("pk").values_list(
        "CODIGO", "DESCRICAO"
    ):
        descricoes.setdefault(codigo, descricao)
    return {c: f"{c} - {descricoes[c]}" if descricoes.get(c) else c for c in codigos}


def _anexo(item):
    if not item.anexo:
        return None, None
    return url_do_anexo(item), item.anexo.name.split("/")[-1]


def anexos(sol):
    rotulos = _tipos_despesa_labels()
    linhas = []
    for item in sol.itens.all():
        url, nome = _anexo(item)
        linhas.append({
            "tipo_despesa": rotulos.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "url": url,
            "nome": nome,
        })
    return linhas


def _itens(itens, codigos):
    rotulos = _tipos_despesa_labels()
    linhas = []
    for item in itens:
        url, nome = _anexo(item)
        linhas.append({
            "tipo_despesa": rotulos.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "valor": float(item.valor),
            "km": float(item.km) if item.km is not None else None,
            "cod_despesa": item.cod_despesa or "",
            "cod_despesa_com_descricao": codigos.get(item.cod_despesa, ""),
            "data_despesa": item.data_despesa.strftime("%d/%m/%Y") if item.data_despesa else "",
            "anexo_url": url,
            "anexo_nome": nome,
        })
    return linhas


def _historico(sol):
    return [
        {
            "acao": _formatar_acao_historico(h.acao),
            "descricao": h.descricao,
            "usuario": nome_de(h.usuario) if h.usuario else "Sistema",
            "data": _quando(h.criado_em),
        }
        for h in sol.historico.select_related("usuario__perfil_solicitante")
    ]


# Em que etapa o pedido parou. Quem manda é a situação, a mesma da etiqueta: registro antigo pode não ter as decisões.
POSICAO = {
    "aguardando_gestor": 1, "rejeitado_gestor": 1,
    "aguardando_gestor_admin": 2, "rejeitado_gestor_admin": 2,
    "aguardando_pagamento": 3, "pagamento_agendado": 3,
    "pago_aguardando_assinaturas": 4,
    "concluido": 5,
}


def caminho(sol, situacao):
    """As etapas do pedido, da entrega à conclusão, para a linha que mostra onde ele está."""
    if situacao == "rascunho":
        return []
    posicao = POSICAO.get(situacao, 1)
    agendado = sol.data_pagamento_programada if situacao == "pagamento_agendado" else None
    # Corrigido sem perder a aprovação do gestor: a data do envio é a do último.
    voltou = sol.aprovado_em_gestor and sol.criado_em and sol.aprovado_em_gestor < sol.criado_em
    etapas = [
        ("Reenviado" if voltou else "Enviado", _quando(sol.criado_em)),
        ("Gestor", _quando(sol.aprovado_em_gestor)),
        ("Financeiro", _quando(sol.aprovado_em_gestor_admin)),
        ("Pagamento", _quando(sol.pago_em) or (f"para {agendado:%d/%m/%Y}" if agendado else "")),
        # O financeiro pode concluir sem todas as assinaturas.
        ("Concluído" if posicao == 5 else "Assinaturas", _quando(sol.concluido_em)),
    ]
    linha = []
    for i, (nome, quando) in enumerate(etapas):
        estado = "feita" if i < posicao else "espera"
        if i == posicao:
            estado = "recusada" if situacao.startswith("rejeitado") else "agora"
        if estado == "recusada":
            quando = f"rejeitado em {quando}" if quando else "rejeitado"
        elif estado == "agora" and nome != "Pagamento":
            quando = ""  # data de uma passagem anterior
        linha.append({"nome": nome, "estado": estado, "quando": "" if estado == "espera" else quando})
    return linha


def _motivo_rejeicao(sol):
    if sol.status_gestor == S.STATUS_REJEITADO:
        return sol.motivo_rejeicao_gestor or ""
    if sol.status_gestor_admin == S.STATUS_REJEITADO:
        return sol.motivo_rejeicao_gestor_admin or ""
    return ""


def _comum(sol):
    itens = list(sol.itens.all())
    codigos = _codigos_com_descricao(itens)
    # A consulta ao DocuSign pode concluir o pedido, por isso vem antes da situação.
    assinatura = None
    if sol.status_gestor_admin == S.STATUS_APROVADO:
        assinatura = com_aviso(sol, _get_status_assinatura_docusign(sol))
    if assinatura:
        sol.status_docusign = assinatura.get("status", sol.status_docusign)
    situacao = _get_status_descritivo(sol)
    dados = {
        "pk": sol.pk,
        "centro_custo": sol.centro_custo or "",
        "valor_total": float(sol.valor_total),
        "criado_em": _quando(sol.criado_em),
        "status": sol.status,
        "status_descritivo": situacao,
        "situacao": etiqueta(situacao),
        "status_docusign": assinatura,
        "motivo_rejeicao": _motivo_rejeicao(sol),
        "itens": _itens(itens, codigos),
        "nome_gestor": sol.nome_gestor or "",
        "historico": _historico(sol),
        "caminho": caminho(sol, situacao),
        **{campo: getattr(sol, campo) or "" for campo in CAMPOS_DE_PAGAMENTO},
    }
    return dados, codigos


def _solicitante(user):
    perfil = getattr(user, "perfil_solicitante", None)
    campos = ("banco", "agencia", "conta_numero", "chave_pix")
    return {
        "nome": (perfil.nome_solicitante or "") if perfil else "",
        "email": user.email or "",
        "conta_tipo": perfil.get_conta_tipo_display() if perfil and perfil.conta_tipo else "",
        **{campo: getattr(perfil, campo, "") or "" for campo in campos},
    }


def _decisao(status, quem, quando, motivo):
    """Quem decidiu, quando e por quê. Vazio enquanto ninguém decidiu."""
    if status == S.STATUS_PENDENTE:
        return {}
    perfil = getattr(quem, "perfil_solicitante", None)
    return {
        "aprovado_por_nome": getattr(perfil, "nome_solicitante", "") or "",
        "aprovado_por_email": getattr(quem, "email", "") or "",
        "aprovado_em": _quando(quando),
        "motivo_rejeicao": motivo if status == S.STATUS_REJEITADO else "",
    }


def para_quem_pediu(sol):
    dados, codigos = _comum(sol)
    dados["cod_despesa"] = ", ".join(codigos.values()) or "—"
    return dados


def para_quem_decide(sol, user, eh_financeiro):
    dados, codigos = _comum(sol)
    gestor = _decisao(
        sol.status_gestor, sol.aprovado_por_gestor, sol.aprovado_em_gestor, sol.motivo_rejeicao_gestor
    )
    financeiro = _decisao(
        sol.status_gestor_admin,
        sol.aprovado_por_gestor_admin,
        sol.aprovado_em_gestor_admin,
        sol.motivo_rejeicao_gestor_admin,
    )
    itens = list(sol.itens.all())
    # O gestor também abre aqui um pedido dele mesmo, e nesse não pode ver o número do pedido de outra pessoa.
    avisos = repetidos.do_pedido(sol, itens, com_nomes=eh_financeiro) if eh_financeiro or sol.user_id != user.pk else {}
    config = empresa.atual()
    for item, linha in zip(itens, dados["itens"]):
        linha["repetido"] = avisos.get(item.pk, "")
        linha["nota_de"] = empresa.aviso_da_nota(item.nota_de, item.nota_regra, config)
    programada = sol.data_pagamento_programada if eh_financeiro else None
    if not eh_financeiro:
        for etapa in dados["caminho"][3:]:
            etapa["quando"] = ""
    dados.update({
        "cod_despesa": list(codigos),
        "cod_despesa_com_descricao": list(codigos.values()),
        "status_gestor": sol.status_gestor,
        "status_gestor_admin": sol.status_gestor_admin,
        "anexos": anexos(sol),
        "solicitante": _solicitante(sol.user),
        "aprovacao": {} if sol.status == S.STATUS_PENDENTE else financeiro or gestor,
        "aprovacao_gestor": gestor,
        "aprovacao_gestor_admin": financeiro,
        "data_pagamento_programada": programada.strftime("%d/%m/%Y") if programada else None,
        "is_gestor_admin": eh_financeiro,
        # O gestor vê o histórico enquanto decide: o pedido pode ter mudado e voltado para ele. Depois, não.
        "historico": dados["historico"] if eh_financeiro or sol.status_gestor == S.STATUS_PENDENTE else [],
        "pode_modificar": eh_financeiro and not empresa.bloqueia_proprio_pedido(user, sol),
    })
    return dados
