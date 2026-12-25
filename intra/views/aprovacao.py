"""Aprovar e rejeitar, um a um ou em lote."""
import logging
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .. import assinaturas, decisoes, empresa, situacao
from ..comum import _is_gestor, _is_gestor_simples, _versoes_da_tela
from ..models import SolicitacaoReembolso
from ..pedido_assinatura import _consulta_docusign_sem_cache, _get_status_assinatura_docusign_parallel
from ..textos import numero
from .listas import _preparar

logger = logging.getLogger(__name__)
S = SolicitacaoReembolso


def _buscar(pedidos, busca):
    """Número procura pelo pedido; texto procura por pessoa, área ou código."""
    if busca.isdecimal():
        pk = numero(busca)
        return pedidos.none() if pk is None else pedidos.filter(pk=pk)
    if not busca:
        return pedidos
    return pedidos.filter(
        Q(user__email__icontains=busca)
        | Q(centro_custo__icontains=busca)
        | Q(cod_despesa__icontains=busca)
        | Q(user__first_name__icontains=busca)
        | Q(user__last_name__icontains=busca)
    )


def _marcar_acoes(sol, como_gestor):
    """Quais botões aparecem no pedido."""
    aprovada = sol.status_gestor_admin == S.STATUS_APROVADO
    sol.pode_decidir = como_gestor or (
        sol.status_gestor == S.STATUS_APROVADO and sol.status_gestor_admin == S.STATUS_PENDENTE
    )
    sol.pode_marcar_pago = not como_gestor and aprovada and not sol.pago and not sol.concluido
    sol.pode_concluir = not como_gestor and sol.pago and not sol.concluido and assinaturas.completa(sol)


@login_required
def aprovar_reembolsos(request):
    """Pedidos que esperam a decisão desta pessoa."""
    como_gestor = _is_gestor_simples(request.user)
    como_financeiro = _is_gestor(request.user)
    if not como_gestor and not como_financeiro:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    if como_financeiro:
        decisoes.processar_pagamentos_programados(request)

    busca = request.GET.get("busca", "").strip()
    if como_gestor:
        aprovaveis = pedidos = decisoes.fila_do_gestor(request.user)
    else:
        aprovaveis = decisoes.fila_do_financeiro(request.user)
        # O financeiro também vê o que já aprovou e ainda não pagou nem agendou.
        pedidos = aprovaveis | S.objects.filter(
            status_gestor=S.STATUS_APROVADO, status_gestor_admin=S.STATUS_APROVADO, pago=False, concluido=False
        ).exclude(status__in=(S.STATUS_RASCUNHO, S.STATUS_PAGAMENTO_AGENDADO))
        if not empresa.atual().financeiro_aprova_proprio:
            pedidos = pedidos.exclude(user=request.user)
    pedidos = _buscar(pedidos, busca).select_related("user").prefetch_related("user__perfil_solicitante")
    ids_aprovaveis = list(_buscar(aprovaveis, busca).order_by("-criado_em").values_list("pk", flat=True))

    page_obj = Paginator(pedidos.order_by("-criado_em"), 5).get_page(request.GET.get("page"))
    versoes = situacao.versoes(page_obj.object_list.values_list("pk", flat=True))
    solicitacoes = list(page_obj)
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        [sol for sol in solicitacoes if sol.status_gestor_admin == S.STATUS_APROVADO],
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    for sol in solicitacoes:
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        if sol.status_docusign_info:
            sol.status_docusign = sol.status_docusign_info.get("status", sol.status_docusign)
        _preparar(sol, "aprovado_em_gestor")
        _marcar_acoes(sol, como_gestor)

    return render(request, "intra/aprovar_reembolsos.html", {
        "solicitacoes": solicitacoes,
        "page_obj": page_obj,
        "busca": busca,
        "is_gestor_simples": como_gestor,
        "is_gestor_admin": como_financeiro,
        "ids_aprovaveis": ids_aprovaveis,
        "total_aprovaveis": len(ids_aprovaveis),
        "tela": {
            "financeiro": como_financeiro,
            "totalAprovaveis": len(ids_aprovaveis),
            "urlLote": reverse("intra:reembolso_decidir_lote"),
            "versoes": versoes,
        },
    })


@login_required
def reembolso_decidir(request, pk):
    """Aprova ou rejeita uma solicitação (gestor ou gestor administrativo)."""
    como_gestor = _is_gestor_simples(request.user)
    if not como_gestor and not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    get_object_or_404(S, pk=pk)

    acao = request.POST.get("acao")
    if request.method != "POST" or acao not in ("aprovar", "rejeitar"):
        return redirect("intra:aprovar_reembolsos")
    aprovar = acao == "aprovar"
    motivo = request.POST.get("motivo_rejeicao") or ""
    versao = _versoes_da_tela(request).get(pk, "")
    quem = "gestor" if como_gestor else "gestor administrativo"
    try:
        if como_gestor:
            decisoes.decidir_como_gestor(pk, request.user, aprovar, request, motivo, versao=versao)
            proximo = "Aguardando aprovação do gestor administrativo."
        elif aprovar:
            decisoes.aprovar_no_financeiro(pk, request.user, versao)
            proximo = "Aguardando pagamento."
        else:
            decisoes.rejeitar_no_financeiro(pk, request.user, motivo)
    except decisoes.NaoPermitido as erro:
        messages.error(request, str(erro))
    else:
        if aprovar:
            messages.success(request, f"Solicitação aprovada pelo {quem}. {proximo}")
        else:
            messages.success(request, f"Solicitação rejeitada pelo {quem}. O solicitante pode editar e reenviar.")
    return redirect("intra:aprovar_reembolsos")


# --- Em lote ---


class _PedidoInvalido(Exception):
    """O formulário do lote veio incompleto. O texto já serve para mostrar à pessoa."""


def _ids_do_lote(request, aprovar, fila):
    """Pedidos escolhidos que ainda estão na fila desta pessoa."""
    escolhidos = request.POST.getlist("ids") or request.POST.get("ids_csv", "").split(",")
    escolhidos = [i.strip() for i in escolhidos if i.strip()]
    if None in [numero(i) for i in escolhidos]:
        raise _PedidoInvalido("Seleção inválida.")
    if not escolhidos:
        raise _PedidoInvalido("Selecione ao menos uma solicitação para " + ("aprovar." if aprovar else "rejeitar."))
    ids = list(fila.filter(pk__in=[numero(i) for i in escolhidos]).values_list("pk", flat=True))
    if not ids:
        raise _PedidoInvalido("Nenhuma solicitação pendente encontrada.")
    return ids


def _motivos_do_lote(request, ids):
    motivos = {
        pk: (request.POST.get(f"motivo_{pk}") or request.POST.get(f"motivo[{pk}]") or "").strip() for pk in ids
    }
    faltando = ", ".join(f"#{pk}" for pk, motivo in motivos.items() if not motivo)
    if faltando:
        raise _PedidoInvalido(f"Informe o motivo da rejeição para cada solicitação. Faltando: {faltando}.")
    return motivos


def _data_do_lote(request):
    """Data para agendar, ou nada quando é para marcar como pago agora."""
    if request.POST.get("marcar_como_pago") == "on":
        return None
    texto = (request.POST.get("data_pagamento") or "").strip()
    if not texto:
        raise _PedidoInvalido("Informe uma data de pagamento ou marque como pago imediatamente.")
    try:
        data = datetime.strptime(texto, "%Y-%m-%d").date()
    except ValueError:
        raise _PedidoInvalido("Data de pagamento inválida.") from None
    if data < timezone.localdate():
        raise _PedidoInvalido(decisoes.DATA_PASSADA)
    return data


def _executar(ids, decidir):
    """Decide um por um: um pedido com problema não impede os outros."""
    resultados, falhas, mudaram = [], 0, []
    for pk in ids:
        try:
            resultados.append(decidir(pk))
        except decisoes.PedidoMudou:
            mudaram.append(pk)
        except decisoes.NaoPermitido as erro:
            logger.info("Lote: solicitação #%s não processada: %s", pk, erro)
            falhas += 1
        except Exception:
            logger.exception("Erro na solicitação #%s em lote", pk)
            falhas += 1
    return resultados, falhas, mudaram


@login_required
def reembolso_decidir_lote(request):
    """Aprova ou rejeita as solicitações marcadas."""
    como_gestor = _is_gestor_simples(request.user)
    if not como_gestor and not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    if request.method != "POST":
        return redirect("intra:aprovar_reembolsos")
    acao = (request.POST.get("acao") or "aprovar").strip().lower()
    if acao not in ("aprovar", "rejeitar"):
        messages.error(request, "Ação inválida.")
        return redirect("intra:aprovar_reembolsos")

    user, aprovar = request.user, acao == "aprovar"
    fila = decisoes.fila_do_gestor(user) if como_gestor else decisoes.fila_do_financeiro(user)
    final, sem_assinatura = "", {}
    try:
        ids = _ids_do_lote(request, aprovar, fila)
        motivos = {} if aprovar else _motivos_do_lote(request, ids)
        versoes = _versoes_da_tela(request)
        if como_gestor:
            feitas, falhas, mudaram = _executar(ids, lambda pk: decisoes.decidir_como_gestor(
                pk, user, aprovar, request, motivos.get(pk, ""), em_lote=True, versao=versoes.get(pk, "")
            ))
            final = " pelo gestor. Aguardando aprovação do gestor administrativo" if aprovar else ""
        elif aprovar:
            data = _data_do_lote(request)
            assinatura = {}
            feitas, falhas, mudaram = _executar(ids, lambda pk: assinatura.setdefault(
                pk, decisoes.pagar_ou_agendar(pk, user, request, data, em_lote=True, versao=versoes.get(pk, ""))
            ))
            sem_assinatura = {pk: r for pk, (_, r) in assinatura.items() if r and r[0] in ("error", "sem_aviso")}
            if any(agendou for agendou, _ in feitas):
                final = f" com pagamento programado para {data:%d/%m/%Y}"
            else:
                final = " e marcada como paga" if len(feitas) == 1 else " e marcadas como pagas"
        else:
            feitas, falhas, mudaram = _executar(
                ids, lambda pk: decisoes.rejeitar_no_financeiro(pk, user, motivos[pk], em_lote=True)
            )
    except _PedidoInvalido as erro:
        messages.error(request, str(erro))
        return redirect("intra:aprovar_reembolsos")

    if feitas:
        verbo = "aprovada" if aprovar else "rejeitada"
        nome = f"solicitação {verbo}" if len(feitas) == 1 else f"solicitações {verbo}s"
        messages.success(request, f"{len(feitas)} {nome}{final}.")
    for pk, (_, motivo) in sem_assinatura.items():
        messages.warning(request, f"#{pk}: {motivo}. Use Pedir assinatura em Últimos reembolsos.")
    if mudaram:
        quais = ", ".join(f"#{pk}" for pk in mudaram)
        messages.error(
            request, f"Mudaram enquanto a tela estava aberta e não foram aprovados: {quais}. Confira e decida de novo."
        )
    if falhas:
        messages.warning(request, f"{falhas} solicitação(ões) não puderam ser processadas.")
    return redirect("intra:aprovar_reembolsos")
