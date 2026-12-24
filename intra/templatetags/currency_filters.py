from django import template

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
    if not email_alvo:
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
