"""Consulta de um pedido: detalhe, comprovantes e PDF."""
import logging
import time

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import localtime
from django.views.decorators.clickjacking import xframe_options_sameorigin

from .. import assinaturas, consultas, detalhe
from ..comum import _is_gestor
from ..docusign_integration import baixar_pdf_assinado, EnvelopeRecusado, RespostaSemPdf, SemChaves
from ..models import ConsultaDados, SolicitacaoReembolso
from ..pdf_reembolso import ComprovanteIndisponivel, gerar_pdf
from ..permissao import pode_ler_documento, pode_ver_solicitacao

logger = logging.getLogger(__name__)


def _pdf(request, sol, conteudo, nome):
    # O documento sempre traz o bloco de pagamento, mesmo que o pedido tenha mudado depois.
    consultas.registrar(request.user, sol.user, ConsultaDados.PDF, sol.pk)
    if not isinstance(conteudo, bytes):  # um arquivo, que se fecha com a resposta, mesmo interrompida
        return FileResponse(conteudo, filename=f"{nome}.pdf", content_type="application/pdf")
    response = HttpResponse(conteudo, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{nome}.pdf"'
    return response


@login_required
@xframe_options_sameorigin
def reembolso_pdf(request, pk):
    """PDF do pedido: o assinado, se houver, ou o gerado na hora."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ler_documento(request.user, sol):
        raise PermissionDenied("Não autorizado.")
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return HttpResponse("Rascunhos não possuem PDF.", status=404)

    # O comprovante de assinaturas traz este endereço, para conferir a impressão digital
    if "original" in request.GET:
        documento = assinaturas.original(sol, request.GET["original"].strip().lower())
        if not documento:
            return HttpResponse("Este pedido não tem um documento original com esse código.", status=404)
        try:
            return _pdf(request, sol, assinaturas.ler_documento(documento), f"reembolso_{sol.pk}_original")
        except assinaturas.ErroAssinatura as e:
            return HttpResponse(str(e), status=503)

    # Assinatura no sistema: sempre o documento guardado, com o comprovante
    documento = None if sol.envelope_id_docusign else assinaturas.documento_atual(sol)
    if documento:
        try:
            return _pdf(request, sol, assinaturas.pdf_final(sol, documento), f"reembolso_{sol.pk}")
        except assinaturas.ErroAssinatura as e:
            return HttpResponse(str(e), status=503)

    comeco = time.monotonic()
    nome = f"reembolso_{sol.pk}_{localtime(sol.criado_em):%Y%m%d}"
    if sol.envelope_id_docusign:
        todos_assinaram = assinaturas.completa(sol)
        try:
            assinado = baixar_pdf_assinado(sol.envelope_id_docusign)
        except Exception as e:
            logger.warning("Erro ao baixar PDF assinado do DocuSign: %s", e)
            if todos_assinaram or sol.concluido:
                if isinstance(e, (SemChaves, EnvelopeRecusado)) and not isinstance(e, RespostaSemPdf):
                    o_que_fazer = f"não pode ser aberto por aqui. Procure na conta do DocuSign o envelope {sol.envelope_id_docusign}."
                else:
                    o_que_fazer = "não abriu agora. Tente de novo em alguns minutos."
                return HttpResponse(f"O documento assinado, que está no DocuSign, {o_que_fazer}", status=503)
        else:
            return _pdf(request, sol, assinado, f"{nome}_assinado" if todos_assinaram else nome)
    try:
        return _pdf(request, sol, gerar_pdf(sol, comeco=comeco), nome)
    except ComprovanteIndisponivel as e:
        return HttpResponse(f"O documento não foi gerado: {e}.", status=503)


@login_required
def reembolso_detalhe_gestor_json(request, pk):
    """Detalhe para quem decide: gestor indicado e financeiro."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ver_solicitacao(request.user, sol):
        return JsonResponse({"error": "Você não tem acesso a esta solicitação."}, status=403)
    dados = detalhe.para_quem_decide(sol, request.user, _is_gestor(request.user))
    consultas.registrar_pedido(request.user, sol, ConsultaDados.DETALHE)
    return JsonResponse(dados)


@login_required
def reembolso_anexos_json(request, pk):
    """Comprovantes do pedido, para quem decide."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ler_documento(request.user, sol):
        return JsonResponse({"error": "Você não tem acesso a esta solicitação."}, status=403)
    return JsonResponse({"anexos": detalhe.anexos(sol)})


@login_required
def reembolso_detalhe_json(request, pk):
    """Detalhe para quem fez o pedido."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if sol.user_id != request.user.id:
        return JsonResponse({"error": "Não autorizado."}, status=403)
    return JsonResponse(detalhe.para_quem_pediu(sol))
