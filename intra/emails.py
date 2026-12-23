"""E-mails enviados em cada etapa do pedido.

O texto de cada aviso fica aqui; o desenho fica em templates/intra/emails/.
"""
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.timezone import localtime

from .enderecos import url_publica
from .models import RegraUsuario
from .pessoas import gestor_indicado, nome_de

logger = logging.getLogger(__name__)
ASSINATURA = "Atenciosamente,\nFinanceiro"


def _moeda(valor):
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _quando(data):
    return localtime(data).strftime("%d/%m/%Y %H:%M") if data else ""


def _texto(saudacao, titulo, linhas, fecho):
    """Versão em texto puro, para programas de e-mail que não mostram HTML."""
    detalhes = "\n".join(f"{rotulo}: {valor}" for rotulo, valor in linhas)
    return (
        f"{saudacao},\n\n{'=' * 60}\n{titulo}\n{'=' * 60}\n\n"
        f"DETALHES DA SOLICITAÇÃO:\n{'-' * 60}\n{detalhes}\n{'-' * 60}\n\n"
        f"{fecho}\n\n{ASSINATURA}"
    )


def _enviar(sol, assunto, para, texto, modelo, contexto):
    """Um e-mail que falha não pode desfazer nem travar a decisão."""
    try:
        email = EmailMultiAlternatives(assunto, texto, settings.DEFAULT_FROM_EMAIL, para)
        email.attach_alternative(render_to_string(f"intra/emails/{modelo}.html", contexto), "text/html")
        email.send(fail_silently=True)
    except Exception:
        logger.exception("Erro ao enviar e-mail da solicitação #%s: %s", sol.pk, assunto)


def _avisar_decisao(sol, para, assunto, titulo, aprovado, rotulo_data, data, motivo, fecho):
    """Conta a quem pediu se o pedido foi aprovado ou rejeitado."""
    linhas = [
        ("ID", sol.pk),
        ("Valor total", _moeda(sol.valor_total)),
        ("Centro de custo", sol.centro_custo),
        ("Data da solicitação", _quando(sol.criado_em)),
        (rotulo_data, _quando(data)),
    ]
    if not aprovado:
        motivo = motivo or "Não informado"
        fecho = f"Se tiver dúvidas sobre a rejeição, entre em contato com o {fecho}."
    nome = nome_de(sol.user)
    texto = _texto(f"Olá {nome}", titulo, linhas + ([] if aprovado else [("Motivo da rejeição", motivo)]), fecho)
    _enviar(sol, f"{assunto} - Plataforma de Reembolsos", para, texto, "decisao", {
        "nome": nome,
        "titulo": titulo,
        "aprovado": aprovado,
        "linhas": linhas,
        "motivo": motivo,
        "fecho": fecho,
    })


def _enviar_email_aprovacao_gestor(solicitacao, aprovado=True):
    """Avisa quem pediu que o gestor aprovou ou rejeitou."""
    if not solicitacao.user.email:
        return
    _avisar_decisao(
        solicitacao,
        [solicitacao.user.email],
        f"Solicitação de Reembolso {'Aprovada' if aprovado else 'Rejeitada'} pelo Gestor",
        f"SUA SOLICITAÇÃO DE REEMBOLSO FOI {'APROVADA' if aprovado else 'REJEITADA'} PELO GESTOR",
        aprovado,
        "Data da aprovação pelo gestor" if aprovado else "Data da rejeição",
        solicitacao.aprovado_em_gestor,
        solicitacao.motivo_rejeicao_gestor,
        "A solicitação agora aguarda aprovação do gestor administrativo." if aprovado else "gestor",
    )


def _enviar_email_aprovacao_final(solicitacao, aprovado=True):
    """Avisa quem pediu, e o gestor, que o financeiro aprovou ou rejeitou."""
    email_gestor, _ = gestor_indicado(solicitacao)
    para = list(dict.fromkeys(e for e in (solicitacao.user.email, email_gestor) if e))
    if not para:
        return
    _avisar_decisao(
        solicitacao,
        para,
        "Solicitação de Reembolso " + ("Aprovada" if aprovado else "Rejeitada pelo Gestor Administrativo"),
        "SUA SOLICITAÇÃO DE REEMBOLSO FOI " + ("APROVADA" if aprovado else "REJEITADA PELO GESTOR ADMINISTRATIVO"),
        aprovado,
        "Data da aprovação final" if aprovado else "Data da rejeição",
        solicitacao.aprovado_em_gestor_admin,
        solicitacao.motivo_rejeicao_gestor_admin,
        "O reembolso será processado conforme os procedimentos internos." if aprovado else "gestor administrativo",
    )


def _pedir_decisao(sol, request, para, assunto, titulo, situacao, visual):
    """Avisa quem precisa decidir, com o botão que abre a tela de aprovação."""
    url = url_publica(request, reverse("intra:aprovar_reembolsos"))
    nome, valor = nome_de(sol.user), _moeda(sol.valor_total)
    linhas = [
        ("ID", sol.pk),
        ("Solicitante", f"{nome} ({sol.user.email})"),
        ("Valor total", valor),
        ("Centro de custo", sol.centro_custo),
        ("Data da solicitação", _quando(sol.criado_em)),
        ("Status", situacao),
    ]
    texto = _texto("Olá", titulo, linhas, f"Para visualizar e processar a solicitação, acesse:\n{url}")
    _enviar(sol, assunto, para, texto, "pedir_decisao", {
        "sol": sol,
        "nome": nome,
        "valor": valor,
        "data": localtime(sol.criado_em).strftime("%d/%m/%Y às %H:%M"),
        "url": url,
        **visual,
    })


def _enviar_email_nova_solicitacao_gestor(solicitacao, request, email_gestor):
    """Avisa o gestor que chegou um pedido para a primeira aprovação."""
    if not email_gestor:
        return
    _pedir_decisao(
        solicitacao,
        request,
        [email_gestor],
        "Nova Solicitação de Reembolso Aguardando sua Aprovação - Plataforma de Reembolsos",
        "NOVA SOLICITAÇÃO DE REEMBOLSO AGUARDANDO SUA APROVAÇÃO",
        "Pendente - Aguardando sua aprovação",
        {
            "titulo": "Nova Solicitação de Reembolso",
            "subtitulo": "Aguardando sua aprovação",
            "aviso": "Esta solicitação requer sua atenção",
            "selo": "Pendente",
        },
    )


def _enviar_email_nova_solicitacao_gestor_admin(solicitacao, request):
    """Avisa o financeiro que um pedido espera a segunda aprovação."""
    financeiro = get_user_model().objects.filter(
        is_active=True, regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
    )
    para = [email for email in financeiro.distinct().values_list("email", flat=True) if email]
    if not para:
        return
    _pedir_decisao(
        solicitacao,
        request,
        para,
        "Nova Solicitação de Reembolso Aprovada pelo Gestor - Aguardando Aprovação Administrativa",
        "SOLICITAÇÃO DE REEMBOLSO APROVADA PELO GESTOR - AGUARDANDO SUA APROVAÇÃO",
        "Aprovada pelo Gestor - Aguardando Aprovação Administrativa",
        {
            "titulo": "Solicitação Aprovada pelo Gestor",
            "subtitulo": "Aguardando sua aprovação administrativa",
            "aviso": "Esta solicitação foi aprovada pelo gestor e requer sua aprovação administrativa",
            "selo": "Aprovada pelo Gestor",
        },
    )
