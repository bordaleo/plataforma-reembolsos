"""Assinatura eletrônica no próprio sistema.

Ao pagar, o PDF do pedido é guardado como está. Solicitante e gestor confirmam com a
senha, e cada assinatura registra quem, quando, de onde e a impressão digital (SHA-256)
do arquivo. Se o pedido mudar, o documento é substituído e precisa ser assinado de novo;
o anterior e suas assinaturas continuam guardados.

O DocuSign continua disponível com ASSINATURA_PROVEDOR=docusign, e pedidos que já têm
envelope seguem nele.
"""
import hashlib
import logging
import secrets
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from xml.sax.saxutils import escape

from . import empresa
from .enderecos import url_publica
from .models import (
    AssinaturaReembolso,
    DocumentoAssinatura,
    HistoricoReembolso,
    SolicitacaoReembolso,
)
from .pdf_reembolso import gerar_pdf
from .pessoas import nome_de

logger = logging.getLogger(__name__)
A = AssinaturaReembolso

TERMO = (
    "Li o documento e concordo em assiná-lo eletronicamente. Reconheço como válida "
    "esta assinatura, feita com minha conta e minha senha."
)


NAO_AGUARDA = "Esta solicitação não está aguardando assinatura."


class ErroAssinatura(Exception):
    """Mensagem pronta para mostrar à pessoa."""


def interna(sol):
    """O pedido é assinado aqui, e não em um serviço externo."""
    return not sol.envelope_id_docusign and settings.ASSINATURA_PROVEDOR != "docusign"


def documento_atual(sol):
    return sol.documentos_assinatura.filter(substituido_em=None).first()


def _gestor(sol):
    """Quem aprovou; na falta, o indicado. Nunca quem fez o pedido."""
    for conta in (sol.aprovado_por_gestor, sol.gestor):
        if conta and conta.pk != sol.user_id:
            return conta
    return None


def signatarios(sol):
    doc = documento_atual(sol)
    feitas = {a.papel: a for a in doc.assinaturas.all()} if doc else {}
    gestor = _gestor(sol)
    linhas = [
        (A.SOLICITANTE, sol.user, "", ""),
        (A.GESTOR, gestor, sol.nome_gestor or "Gestor não definido", sol.nome_gestor or ""),
    ]
    return [
        {
            "papel": papel,
            "papel_nome": A.PAPEL_CHOICES_DICT[papel],
            "user_id": user.pk if user else None,
            "nome": nome_de(user) if user else nome,
            "email": user.email if user else email,
            "assinatura": feitas.get(papel),
        }
        for papel, user, nome, email in linhas
    ]


def papel_de(user, sol):
    return next((s["papel"] for s in signatarios(sol) if s["user_id"] == user.pk), None)


def completa(sol):
    """Todas as partes assinaram, aqui ou no DocuSign."""
    if not interna(sol):
        return bool(sol.envelope_id_docusign) and (sol.status_docusign or "").lower() in (
            "completed",
            "signed",
        )
    return all(s["assinatura"] for s in signatarios(sol))


def pendentes_de(user):
    """Pedidos pagos que esperam a assinatura desta pessoa."""
    abertos = SolicitacaoReembolso.objects.filter(pago=True, concluido=False).filter(
        Q(user=user) | Q(aprovado_por_gestor=user) | Q(gestor=user)
    )
    return [
        sol
        for sol in abertos
        if interna(sol)
        and any(s["user_id"] == user.pk and not s["assinatura"] for s in signatarios(sol))
    ]


def situacao(sol):
    """Quem falta assinar, no formato que as telas já usam para o DocuSign."""
    if not interna(sol) or not sol.pago or sol.concluido:
        return None
    partes = [
        {
            "nome": s["nome"],
            "email": s["email"],
            "status": "completed" if s["assinatura"] else "sent",
        }
        for s in signatarios(sol)
    ]
    faltam = [p for p in partes if p["status"] == "sent"]
    return {
        "status": "sent" if faltam else "completed",
        "status_legivel": "Aguardando assinatura" if faltam else "Assinado por todos",
        "signers": partes,
        "aguardando_assinatura": faltam,
    }


def preparar(sol):
    """Guarda o PDF que será assinado. Se já houver um, usa o mesmo."""
    with transaction.atomic():
        sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=sol.pk).first()
        if not sol or not sol.pago:
            raise ErroAssinatura(NAO_AGUARDA)
        doc = documento_atual(sol)
        if doc:
            return doc
        conteudo = gerar_pdf(sol)
        doc = DocumentoAssinatura(
            solicitacao=sol, sha256=hashlib.sha256(conteudo).hexdigest()
        )
        doc.arquivo.save(f"{sol.pk}-{secrets.token_hex(16)}.pdf", ContentFile(conteudo))
        return doc


def avisar(sol, request):
    """Manda o link a quem falta assinar. Devolve os e-mails avisados."""
    link = url_publica(request, reverse("intra:reembolso_assinar", args=[sol.pk]))
    valor = f"{sol.valor_total:.2f}".replace(".", ",")
    avisados = []
    for parte in signatarios(sol):
        if parte["assinatura"] or not parte["user_id"] or not parte["email"]:
            continue
        try:
            send_mail(
                f"{empresa.atual().nome} - Assine a solicitação #{sol.pk}",
                (
                    f"Olá, {parte['nome']},\n\n"
                    f"A solicitação #{sol.pk}, de R$ {valor}, "
                    "foi paga e falta sua assinatura para ser concluída.\n\n"
                    f"Entre com sua conta para ler e assinar:\n{link}"
                ),
                settings.DEFAULT_FROM_EMAIL,
                [parte["email"]],
            )
            avisados.append(parte["email"])
        except Exception:
            # O botão "Assinar agora" continua disponível no sistema.
            logger.exception("Falha ao avisar assinatura da solicitação #%s", sol.pk)
    return avisados


def ler_documento(doc):
    """Bytes guardados, só se forem os mesmos do dia em que o documento foi criado."""
    try:
        with doc.arquivo.open("rb") as arquivo:
            conteudo = arquivo.read()
    except Exception as erro:
        logger.exception("Documento #%s ilegível", doc.pk)
        raise ErroAssinatura("Não consegui abrir o documento. Tente de novo mais tarde.") from erro
    if hashlib.sha256(conteudo).hexdigest() != doc.sha256:
        logger.error("Documento #%s difere do original", doc.pk)
        raise ErroAssinatura(
            "O arquivo guardado não confere com o original. Avise o financeiro."
        )
    return conteudo


def assinar(sol, user, sha256, ip, navegador):
    """Registra a assinatura e conclui o pedido quando todos assinaram."""
    with transaction.atomic():
        sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=sol.pk).first()
        doc = documento_atual(sol) if sol else None
        if not doc or not sol.pago or not interna(sol):
            raise ErroAssinatura(NAO_AGUARDA)
        if doc.sha256 != sha256:
            raise ErroAssinatura("O documento mudou. Leia a versão nova antes de assinar.")
        papel = papel_de(user, sol)
        if not papel:
            raise ErroAssinatura("Você não é parte deste documento.")
        if doc.assinaturas.filter(papel=papel).exists():
            raise ErroAssinatura("Você já assinou este documento.")
        ler_documento(doc)
        A.objects.create(
            documento=doc,
            papel=papel,
            usuario=user,
            nome=nome_de(user),
            email=user.email,
            ip=ip[:200],
            navegador=navegador[:300],
            termo=TERMO,
        )
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            usuario=user,
            acao="Assinada",
            descricao=f"Assinatura de {nome_de(user)} ({A.PAPEL_CHOICES_DICT[papel]}).",
        )
        if completa(sol) and not sol.concluido:
            sol.concluido = True
            sol.concluido_em = timezone.now()
            sol.status = SolicitacaoReembolso.STATUS_CONCLUIDO
            sol.save(update_fields=["concluido", "concluido_em", "status"])
            HistoricoReembolso.objects.create(
                solicitacao=sol,
                acao="Concluída",
                descricao="Concluída automaticamente: todas as partes assinaram.",
            )
    return sol


def retrato(sol):
    """Conteúdo que aparece no documento; serve para saber se uma edição mudou algo."""
    campos = (
        "centro_custo valor_total forma_pagamento pix_chave pix_banco pix_cpf transf_banco "
        "transf_agencia transf_conta_tipo transf_conta_numero transf_cpf nome_gestor"
    ).split()
    sol = SolicitacaoReembolso.objects.get(pk=sol.pk)
    itens = sol.itens.order_by("pk").values_list(
        "tipo_despesa", "cod_despesa", "data_despesa", "descricao", "valor", "km", "anexo"
    )
    return [getattr(sol, c) or "" for c in campos], [[v or "" for v in i] for i in itens]


def descartar(sol, user):
    """O documento vigente deixa de valer. Também ao pagar: documento de antes do pagamento é de outra versão."""
    doc = documento_atual(sol)
    if not doc:
        return
    doc.substituido_em = timezone.now()
    doc.save(update_fields=["substituido_em"])
    HistoricoReembolso.objects.create(
        solicitacao=sol,
        usuario=user,
        acao="Documento substituído",
        descricao="O pedido mudou. As assinaturas anteriores deixaram de valer.",
    )


def substituir_se_mudou(sol, antes, request):
    """Na mesma gravação da edição do financeiro: descarta o documento que deixou de valer.

    Devolve se é preciso pedir as assinaturas. Quem chama pede depois de gravar.
    """
    if not interna(sol):
        return sol.pago and not sol.concluido and not sol.envelope_id_docusign
    doc = documento_atual(sol)
    mudou = bool(doc) and retrato(sol) != antes
    if doc and (mudou or not sol.pago):
        descartar(sol, request.user)
    if mudou and sol.pago and sol.concluido:
        sol.concluido = False
        sol.concluido_em = None
        sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.save(update_fields=["concluido", "concluido_em", "status"])
    return sol.pago and not sol.concluido and (mudou or not doc)


def _comprovante(sol, doc):
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=10, leading=15)
    titulo = ParagraphStyle("titulo", base, fontName="Helvetica-Bold", fontSize=16, leading=22)
    parte = ParagraphStyle("parte", base, fontName="Helvetica-Bold", fontSize=11, spaceBefore=14)
    codigo = ParagraphStyle("codigo", base, fontName="Courier", fontSize=9)
    p = lambda texto, estilo=base: Paragraph(escape(texto), estilo)  # noqa: E731
    blocos = [
        p("Comprovante de assinaturas", titulo),
        Spacer(1, 4 * mm),
        p(f"Solicitação de reembolso nº {sol.pk}"),
        p("Impressão digital (SHA-256) do documento das páginas anteriores:"),
        p(doc.sha256, codigo),
    ]
    for s in signatarios(sol):
        a = s["assinatura"]
        blocos.append(p(s["papel_nome"], parte))
        if not a:
            blocos.append(p(f"Aguardando a assinatura de {s['nome']}."))
            continue
        quando = timezone.localtime(a.assinado_em)
        blocos += [
            p(f"{a.nome} ({a.email})"),
            p(f"Assinado em {quando:%d/%m/%Y às %H:%M:%S} (UTC{quando:%z}), IP {a.ip}"),
            p(f"Declaração aceita: {a.termo}"),
        ]
    blocos += [
        Spacer(1, 8 * mm),
        p(
            f"Assinatura eletrônica feita em {empresa.atual().nome}, com conta individual e "
            "confirmação de senha. Qualquer mudança no documento altera a impressão digital."
        ),
    ]
    saida = BytesIO()
    SimpleDocTemplate(
        saida, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm
    ).build(blocos)
    return saida.getvalue()


def pdf_final(sol, doc):
    """Documento guardado e, havendo assinatura, a página de comprovante."""
    conteudo = ler_documento(doc)
    if not doc.assinaturas.exists():
        return conteudo
    saida = PdfWriter()
    for parte in (conteudo, _comprovante(sol, doc)):
        for pagina in PdfReader(BytesIO(parte)).pages:
            saida.add_page(pagina)
    final = BytesIO()
    saida.write(final)
    return final.getvalue()
