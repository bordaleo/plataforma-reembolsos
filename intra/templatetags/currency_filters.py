from django import template
from django.urls import reverse

from .. import assinaturas, decisoes
from ..situacao import etiqueta

register = template.Library()


_STATUS_JA_ASSINOU = {"completed", "signed"}
_STATUS_PODE_ASSINAR = {"created", "sent", "delivered"}


@register.filter(name='pode_assinar')
def pode_assinar(solicitacao, email):
    """Verdadeiro enquanto a solicitação aguarda assinatura e este e-mail ainda não assinou."""
    if getattr(solicitacao, "status_descritivo", None) != "pago_aguardando_assinaturas":
        return False
    info = getattr(solicitacao, "status_docusign_info", None) or {}
    email_alvo = (email or "").strip().lower()
    if not email_alvo or info.get("aviso"):
        return False
    for signer in info.get("signers") or []:
        if (signer.get("email") or "").strip().lower() != email_alvo:
            continue
        status = (signer.get("status") or "").strip().lower()
        if status in _STATUS_JA_ASSINOU:
            return False
        if status in _STATUS_PODE_ASSINAR:
            return True
    return False


@register.filter
def currency_br(valor):
    """133511.48 vira "133.511,48"."""
    try:
        return f"{float(valor or 0):,.2f}".translate(str.maketrans(",.", ".,"))
    except (ValueError, TypeError):
        return "0,00"


@register.filter(name="etiqueta")
def etiqueta_da_situacao(situacao):
    return etiqueta(situacao)


@register.simple_tag(takes_context=True)
def endereco(context, **mudancas):
    """O endereço da tela atual com outros parâmetros; `None` tira o parâmetro."""
    parametros = context["request"].GET.copy()
    for nome, valor in mudancas.items():
        parametros.pop(nome, None)
        if valor is not None:
            parametros[nome] = valor
    return "?" + parametros.urlencode()


@register.simple_tag(takes_context=True)
def endereco_sem(context, *nomes):
    return endereco(context, **dict.fromkeys(nomes))


@register.filter
def porcento(valor):
    """57.14 vira 57,1%."""
    return f"{float(valor or 0):.1f}%".replace(".", ",")


@register.simple_tag(takes_context=True)
def avisos_do_topo(context):
    """O que espera esta pessoa, para o sino do topo. A tela de início já contou, e as outras contam aqui."""
    user = context["request"].user
    avisos = []
    para_assinar = context["para_assinar"] if "para_assinar" in context else assinaturas.pendentes_de(user)
    for sol in para_assinar:
        avisos.append({
            "titulo": f"Pedido #{sol.pk} espera sua assinatura",
            "texto": f"R$ {currency_br(sol.valor_total)}. Ler e assinar.",
            "url": f"{reverse('intra:reembolso_assinar', args=[sol.pk])}?next=/",
        })
    if "para_decidir" in context:
        para_decidir = context["para_decidir"]
    else:
        para_decidir = decisoes.quantos_esperam(user, context.get("is_gestor_simples"), context.get("is_gestor_admin"))
    if para_decidir:
        avisos.append({
            "titulo": f"{para_decidir} pedido{'s' if para_decidir > 1 else ''} esperando sua aprovação",
            "texto": "Ver a lista.", "url": reverse("intra:aprovar_reembolsos"),
        })
    if "para_pagar" in context:
        para_pagar = context["para_pagar"]
    else:
        para_pagar = decisoes.fila_de_pagamento(user).count() if context.get("is_gestor_admin") else 0
    if para_pagar:
        # Quem tem os dois papéis cai na fila do financeiro, onde está o botão Pagar.
        avisos.append({
            "titulo": f"{para_pagar} pedido{'s' if para_pagar > 1 else ''} esperando o pagamento",
            "texto": "Ver a lista.", "url": f"{reverse('intra:aprovar_reembolsos')}?como=financeiro",
        })
    if context.get("gestores_pendentes"):
        avisos.append({
            "titulo": "Gestor novo para confirmar", "texto": "Alguém indicou um gestor que ainda não está na lista.",
            "url": reverse("intra:gestores"),
        })
    if context.get("exclusoes_pendentes"):
        avisos.append({
            "titulo": "Pedido de exclusão de dados", "texto": "Alguém pediu para apagar os próprios dados.",
            "url": reverse("intra:gestao_cadastros"),
        })
    return avisos
