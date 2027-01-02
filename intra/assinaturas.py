"""Assinatura eletrônica no próprio sistema.

Ao pagar, o PDF do pedido é guardado como está. Solicitante e gestor confirmam com a
senha, e cada assinatura registra quem, quando, de onde e a impressão digital (SHA-256)
do arquivo. Se o pedido mudar, o documento é substituído e precisa ser assinado de novo;
o anterior e suas assinaturas continuam guardados.

O DocuSign continua disponível com ASSINATURA_PROVEDOR=docusign, e pedidos que já têm
envelope seguem nele.
"""
import gc
import hashlib
import logging
import re
import secrets
import tempfile
from collections import Counter
from io import BytesIO
from datetime import timedelta

from django.conf import settings
from django.core.files.base import File
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from xml.sax.saxutils import escape

from . import correio, empresa
from .arquivos import NA_MEMORIA
from .docusign_integration import DOCUSIGN_ANCHOR_GESTOR, DOCUSIGN_ANCHOR_SOLICITANTE, cancelar_envelope
from .enderecos import url_publica
from .models import (
    AssinaturaReembolso,
    campos_do_deposito,
    DocumentoAssinatura,
    HistoricoReembolso,
    SolicitacaoReembolso,
)
from .pdf_folha import escrever_assinaturas
from .pdf_reembolso import ComprovanteIndisponivel, gerar_pdf
from .pessoas import conta_que_assina_como_gestor, nome_de
from .textos import em_uma_linha, imprimivel

logger = logging.getLogger(__name__)
A = AssinaturaReembolso
TAMANHO_DO_CODIGO = 16  # o começo da impressão digital, que abre o original
MARCAS = {A.SOLICITANTE: DOCUSIGN_ANCHOR_SOLICITANTE, A.GESTOR: DOCUSIGN_ANCHOR_GESTOR}

TERMO = (
    "Li o documento e concordo em assiná-lo eletronicamente. Reconheço como válida "
    "esta assinatura, feita com minha conta e minha senha."
)


ENVELOPE_ENCERRADO = ("completed", "signed", "declined", "voided")
NAO_AGUARDA = "Esta solicitação não está aguardando assinatura."


ENTRE_LEMBRETES = timedelta(days=7)
SEM_INSISTIR = 3  # falhas seguidas para a mesma pessoa


class ErroAssinatura(Exception):
    """Mensagem pronta para mostrar à pessoa."""


def interna(sol):
    """O pedido é assinado aqui, e não em um serviço externo."""
    return not sol.envelope_id_docusign and settings.ASSINATURA_PROVEDOR != "docusign"


def aguarda(sol):
    """Pago, e não é rascunho: um registro antigo pode ser os dois."""
    return sol.pago and sol.status != SolicitacaoReembolso.STATUS_RASCUNHO


def original(sol, codigo):
    """O documento que tem esta impressão digital, mesmo que outro já o tenha substituído. Nunca um diferente."""
    if not re.fullmatch(r"[0-9a-f]{%d,64}" % TAMANHO_DO_CODIGO, codigo):
        return None
    return sol.documentos_assinatura.filter(sha256__startswith=codigo).first()


def documento_atual(sol):
    # Escolhe aqui, e não no banco, para aproveitar os documentos que uma lista já trouxe.
    return next((d for d in sol.documentos_assinatura.all() if d.substituido_em is None), None)


def signatarios(sol):
    doc = documento_atual(sol)
    feitas = {a.papel: a for a in doc.assinaturas.all()} if doc else {}
    gestor = conta_que_assina_como_gestor(sol)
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
            "entra": bool(user and user.is_active),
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
    abertos = SolicitacaoReembolso.objects.filter(pago=True, concluido=False).exclude(
        status=SolicitacaoReembolso.STATUS_RASCUNHO
    ).filter(
        Q(user=user) | Q(aprovado_por_gestor=user) | Q(gestor=user)
    ).select_related(
        "user__perfil_solicitante", "aprovado_por_gestor__perfil_solicitante", "gestor__perfil_solicitante"
    ).prefetch_related("documentos_assinatura__assinaturas")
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


def registrar_o_que_falta(sol, numeros, user):
    """Quem paga precisa saber: o documento diz que o comprovante não aparece, e ninguém mais avisa. Devolve a frase."""
    if not numeros:
        return ""
    itens = " e ".join(filter(None, (", ".join(map(str, numeros[:-1])), str(numeros[-1]))))
    falta = f"No documento não {'aparecem os comprovantes dos itens' if len(numeros) > 1 else 'aparece o comprovante do item'} {itens}."
    HistoricoReembolso.objects.create(solicitacao=sol, usuario=user, acao="Comprovante fora do documento", descricao=falta)
    return falta


def preparar(sol, user=None, comeco=None):
    """Guarda o PDF que será assinado. Se já houver um, usa o mesmo. `user` e `comeco`: quem pediu, e desde quando espera."""
    with transaction.atomic():
        sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=sol.pk).first()
        if not sol or not aguarda(sol):
            raise ErroAssinatura(NAO_AGUARDA)
        doc = documento_atual(sol)
        if doc:
            return doc
        try:
            conteudo = gerar_pdf(sol, para_assinar=True, comeco=comeco, em_arquivo=True)
        except ComprovanteIndisponivel as erro:
            raise ErroAssinatura(f"O documento não foi gerado: {erro}.") from erro
        except Exception as erro:  # também a falta de memória
            logger.exception("Documento da solicitação #%s não pôde ser gerado", sol.pk)
            raise ErroAssinatura(
                "Não foi possível gerar o documento agora. Tente de novo em alguns minutos. Se continuar, o financeiro "
                "pode trocar os comprovantes em Modificar."
            ) from erro
        with conteudo:
            doc = DocumentoAssinatura(solicitacao=sol, sha256=hashlib.file_digest(conteudo, "sha256").hexdigest())
            try:
                doc.arquivo.save(f"{sol.pk}-{secrets.token_hex(16)}.pdf", File(conteudo), save=False)
            except Exception as erro:
                logger.exception("Documento da solicitação #%s não pôde ser guardado", sol.pk)
                raise ErroAssinatura("Não foi possível guardar o documento agora. Tente de novo em alguns minutos.") from erro
        doc.save()
        doc.falta = registrar_o_que_falta(sol, sol.sem_mostrar, user)
        return doc


def para_lembrar_amanha():
    """A data de pedido que faz o lembrete voltar em um dia, e não em sete. Ainda não venceu: hoje ninguém manda outro."""
    return timezone.now() - ENTRE_LEMBRETES + timedelta(days=1)


def avisar(sol, request, lembrete=False, falhas=None):
    """Manda o link a quem falta assinar. Devolve os nomes de quem falta e não foi avisado.

    `sol.email_falhou` tem os e-mails das pessoas para quem o envio falhou. Não ter conta ativa ou e-mail não é falha, porque não há a quem mandar:
    isso vai em `sol.sem_contato`. Os dois podem acontecer no mesmo pedido. `falhas`: quantas vezes seguidas
    o envio falhou para cada e-mail nesta execução. Com SEM_INSISTIR, conta como falha sem tentar de novo.
    """
    sol.email_falhou, sol.sem_contato = set(), False
    falhas = Counter() if falhas is None else falhas
    # Se nenhum e-mail sair, ou se o processo parar no meio, o lembrete tenta de novo em um dia.
    SolicitacaoReembolso.objects.filter(pk=sol.pk).update(assinatura_pedida_em=para_lembrar_amanha())
    link = url_publica(request, reverse("intra:reembolso_assinar", args=[sol.pk]))
    valor = f"{sol.valor_total:.2f}".replace(".", ",")
    sem_aviso, faltam = [], [parte for parte in signatarios(sol) if not parte["assinatura"]]
    for parte in faltam:
        if not parte["entra"] or not parte["email"]:  # sem conta ativa, não teria como assinar
            sem_aviso.append(parte["nome"])
            sol.sem_contato = True
            continue
        chave = parte["email"]
        if falhas[chave] >= SEM_INSISTIR:
            sem_aviso.append(parte["nome"])
            sol.email_falhou.add(chave)
            continue
        try:
            send_mail(
                f"{empresa.atual().nome} - {'Lembrete: assine' if lembrete else 'Assine'} a solicitação #{sol.pk}",
                (
                    f"Olá, {parte['nome']},\n\n"
                    f"A solicitação #{sol.pk}, de R$ {valor}, "
                    "foi paga e falta sua assinatura para ser concluída.\n\n"
                    f"Entre com sua conta para ler e assinar:\n{link}"
                ),
                settings.DEFAULT_FROM_EMAIL,
                [parte["email"]],
            )
        except Exception as erro:
            # O botão "Assinar agora" continua disponível no sistema. O texto do erro traz o e-mail da pessoa.
            logger.error("Falha ao avisar assinatura da solicitação #%s (%s)", sol.pk, type(erro).__name__)
            sem_aviso.append(parte["nome"])
            sol.email_falhou.add(chave)
            falhas[chave] += 1
        else:
            falhas[chave] = 0
    if not faltam or len(sem_aviso) < len(faltam):
        SolicitacaoReembolso.objects.filter(pk=sol.pk).update(assinatura_pedida_em=timezone.now())
    return sem_aviso


def ler_documento(doc):
    """O arquivo guardado, aberto, só se for o mesmo do dia em que o documento foi criado. Quem chama fecha."""
    try:
        arquivo = doc.arquivo.storage.open(doc.arquivo.name, "rb")
        igual = hashlib.file_digest(arquivo, "sha256").hexdigest() == doc.sha256
        arquivo.seek(0)
    except Exception as erro:
        logger.exception("Documento #%s ilegível", doc.pk)
        raise ErroAssinatura("Não consegui abrir o documento. Tente de novo mais tarde.") from erro
    if not igual:
        arquivo.close()
        logger.error("Documento #%s difere do original", doc.pk)
        raise ErroAssinatura(
            "O arquivo guardado não confere com o original. Avise o financeiro."
        )
    return arquivo


def assinar(sol, user, sha256, ip, navegador):
    """Registra a assinatura e conclui o pedido quando todos assinaram."""
    with transaction.atomic():
        sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=sol.pk).first()
        doc = documento_atual(sol) if sol else None
        if not doc or not aguarda(sol) or not interna(sol):
            raise ErroAssinatura(NAO_AGUARDA)
        if doc.sha256 != sha256:
            raise ErroAssinatura("O documento mudou. Leia a versão nova antes de assinar.")
        papel = papel_de(user, sol)
        if not papel:
            raise ErroAssinatura("Você não é parte deste documento.")
        if doc.assinaturas.filter(papel=papel).exists():
            raise ErroAssinatura("Você já assinou este documento.")
        ler_documento(doc).close()
        A.objects.create(
            documento=doc,
            papel=papel,
            usuario=user,
            nome=nome_de(user),
            email=user.email,
            ip=ip[-200:],  # o fim é escrito pelo proxy; o começo, por quem acessa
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
    sol = SolicitacaoReembolso.objects.get(pk=sol.pk)
    campos = (
        "centro_custo", "valor_total", "nome_gestor", "forma_pagamento",
        *campos_do_deposito(sol.forma_pagamento, sol.transf_banco),
    )
    itens = sol.itens.order_by("pk").values_list(
        "tipo_despesa", "cod_despesa", "data_despesa", "descricao", "valor", "km", "anexo"
    )
    # A descrição vai numa linha só: abrir e salvar um texto antigo com quebra não é uma mudança.
    return [getattr(sol, c) or "" for c in campos], [
        [em_uma_linha(v) if n == 3 else v or "" for n, v in enumerate(item)] for item in itens
    ]


def pagamento_registrado_em():
    """O pagamento programado que atrasou tem `pago_em` no passado. Os prazos da assinatura contam do dia do registro."""
    registro = HistoricoReembolso.objects.filter(solicitacao=OuterRef("pk"), acao="PAGAMENTO_REALIZADO").order_by("-pk")
    return Coalesce(Subquery(registro.values("criado_em")[:1]), "pago_em")


def cancelar_no_docusign(pk, envelope, user=None, **opcoes):
    """Se o DocuSign não cancelar, alguém ainda pode assinar o documento errado: fica no histórico e na tela.

    Devolve se cancelou.
    """
    if cancelar_envelope(envelope, **opcoes):
        return True
    correio.recado(
        f"O envelope {envelope} da solicitação #{pk} não vale mais e não foi cancelado no DocuSign. Cancele por lá."
    )
    if SolicitacaoReembolso.objects.filter(pk=pk).exists():
        HistoricoReembolso.objects.create(
            solicitacao_id=pk, usuario=user, acao="Envelope não cancelado",
            descricao=f"O envelope {envelope} não vale mais e continua aberto no DocuSign. Cancele por lá.",
        )
    return False


def descartar(sol, user, motivo="O pedido mudou."):
    """O documento vigente deixa de valer. Também ao pagar: documento de antes do pagamento é de outra versão."""
    doc, envelope = documento_atual(sol), sol.envelope_id_docusign
    if not doc and not envelope:
        return
    if doc:
        doc.substituido_em = timezone.now()
        doc.save(update_fields=["substituido_em"])
    if envelope:
        em_andamento = (sol.status_docusign or "").lower() not in ENVELOPE_ENCERRADO
        sol.envelope_id_docusign = sol.status_docusign = ""
        sol.save(update_fields=["envelope_id_docusign", "status_docusign"])
        if em_andamento:
            transaction.on_commit(lambda: cancelar_no_docusign(sol.pk, envelope, user))
    HistoricoReembolso.objects.create(
        solicitacao=sol,
        usuario=user,
        acao="Documento substituído",
        descricao=f"{motivo} As assinaturas anteriores deixaram de valer."
        + (f" Envelope do DocuSign: {envelope}." if envelope else ""),
    )


def substituir_se_mudou(sol, antes, request):
    """Na mesma gravação da edição do financeiro: descarta o documento que deixou de valer.

    Devolve se é preciso pedir as assinaturas. Quem chama pede depois de gravar.
    """
    vigente = documento_atual(sol) or sol.envelope_id_docusign
    mudou = bool(vigente) and retrato(sol) != antes
    if vigente and (mudou or not sol.pago):
        descartar(sol, request.user)
    if mudou and sol.pago and sol.concluido:
        sol.concluido = False
        sol.concluido_em = None
        sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
        sol.save(update_fields=["concluido", "concluido_em", "status"])
    return sol.pago and not sol.concluido and (mudou or not vigente)


def _comprovante(sol, doc):
    base = ParagraphStyle("base", fontName="Helvetica", fontSize=10, leading=15)
    titulo = ParagraphStyle("titulo", base, fontName="Helvetica-Bold", fontSize=16, leading=22)
    parte = ParagraphStyle("parte", base, fontName="Helvetica-Bold", fontSize=11, spaceBefore=14)
    codigo = ParagraphStyle("codigo", base, fontName="Courier", fontSize=9)
    p = lambda texto, estilo=base: Paragraph(escape(imprimivel(texto)), estilo)  # noqa: E731
    blocos = [
        p("Comprovante de assinaturas", titulo),
        Spacer(1, 4 * mm),
        p(f"Solicitação de reembolso nº {sol.pk}"),
        p("Impressão digital (SHA-256) do documento original, como estava ao pedir as assinaturas:"),
        p(doc.sha256, codigo),
        p(
            "Os nomes sobre as linhas de assinatura foram escritos depois, a partir deste registro. "
            f"Para abrir o original, sem eles, acrescente ?original={doc.sha256[:TAMANHO_DO_CODIGO]} ao endereço deste PDF."
        ),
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
            "Assinatura eletrônica feita nesta plataforma, com conta individual e "
            "confirmação de senha. Qualquer mudança no original altera a impressão digital."
        ),
    ]
    saida = BytesIO()
    SimpleDocTemplate(
        saida, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=20 * mm
    ).build(blocos)
    return saida.getvalue()


def pdf_final(sol, doc):
    """Documento guardado e, havendo assinatura, o nome de quem assinou na linha e a página de comprovante.

    O arquivo guardado não muda: os nomes entram na cópia que a pessoa abre. Devolve um arquivo, e quem chama fecha.
    """
    original = ler_documento(doc)
    feitas = [(MARCAS[a.papel], a.nome, a.assinado_em) for a in doc.assinaturas.all()]
    if not feitas:
        return original
    with original:
        saida = PdfWriter()
        for parte in (original, BytesIO(_comprovante(sol, doc))):
            for pagina in PdfReader(parte).pages:
                saida.add_page(pagina)
        escrever_assinaturas(saida.pages, feitas)
        final = tempfile.SpooledTemporaryFile(max_size=NA_MEMORIA)
        try:
            saida.write(final)
        except BaseException:
            final.close()
            raise
    del saida, pagina
    if final.tell() > NA_MEMORIA:  # o pypdf deixa sobras que só saem na limpeza do Python, e ela demora a vir
        gc.collect()
    final.seek(0)
    return final
