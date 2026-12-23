"""Aprovar e rejeitar, um a um ou em lote."""
import logging
from datetime import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.timezone import localtime

from .. import assinaturas
from ..comum import _is_gestor, _is_gestor_simples
from ..emails import (
    _enviar_email_aprovacao_final,
    _enviar_email_aprovacao_gestor,
    _enviar_email_nova_solicitacao_gestor_admin,
)
from ..models import HistoricoReembolso, PerfilSolicitante, SolicitacaoReembolso
from ..pedido_assinatura import (
    _consulta_docusign_sem_cache,
    _get_status_assinatura_docusign_parallel,
    _pedir_assinaturas,
    _processar_pagamentos_programados,
)
from ..permissao import pode_decidir_como_gestor
from ..situacao import _get_status_descritivo

logger = logging.getLogger(__name__)


@login_required
def aprovar_reembolsos(request):
    """Lista solicitações de reembolso para o gestor ou gestor administrativo aprovar ou rejeitar."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    
    # Processar pagamentos programados que já passaram da data (apenas para gestor admin)
    if is_gestor_admin:
        _processar_pagamentos_programados(request)
    
    # Capturar parâmetro de busca
    busca = request.GET.get('busca', '').strip()
    
    # Query base - diferente para gestor e gestor administrativo
    if is_gestor_simples:
        # Gestor vê apenas solicitações onde o nome_gestor corresponde ao seu nome completo ou email
        # E que ainda não foram aprovadas/rejeitadas por ele
        solicitacoes = SolicitacaoReembolso.objects.select_related("user").filter(
            status_gestor=SolicitacaoReembolso.STATUS_PENDENTE
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)
        # Buscar nome completo do usuário logado
        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()
        
        # Filtrar solicitações onde o nome_gestor corresponde ao nome completo ou email do usuário logado
        filtros_gestor = Q()
        if nome_completo_usuario:
            filtros_gestor |= Q(nome_gestor__iexact=nome_completo_usuario)
        if request.user.email:
            filtros_gestor |= Q(nome_gestor__iexact=request.user.email)
        
        # Ninguém aprova o próprio pedido como gestor
        solicitacoes = solicitacoes.filter(filtros_gestor).exclude(user=request.user)
    else:
        # Gestor Administrativo vê solicitações aprovadas pelo gestor que ainda não foram aprovadas/rejeitadas por ele
        # E também solicitações aprovadas por ele que estão aguardando pagamento (sem data programada)
        # NÃO inclui solicitações com pagamento agendado (elas aparecem apenas em ultimos_reembolsos)
        solicitacoes = SolicitacaoReembolso.objects.select_related("user").filter(
            Q(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
                status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE
            ) | Q(
                status_gestor_admin=SolicitacaoReembolso.STATUS_APROVADO,
                pago=False,
                data_pagamento_programada__isnull=True  # Sem data programada (aguardando pagamento)
            )
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)
    
    # Aplicar filtro de busca se fornecido
    if busca:
        # Tentar buscar por ID se for um número
        try:
            id_busca = int(busca)
            solicitacoes = solicitacoes.filter(pk=id_busca)
        except ValueError:
            # Se não for número, buscar por outros campos
            solicitacoes = solicitacoes.filter(
                Q(user__email__icontains=busca) |
                Q(centro_custo__icontains=busca) |
                Q(cod_despesa__icontains=busca) |
                Q(user__first_name__icontains=busca) |
                Q(user__last_name__icontains=busca)
            )
    
    # Ordenar por data de criação (mais recentes primeiro)
    # Otimizar query com prefetch_related para evitar N+1
    solicitacoes = solicitacoes.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).order_by('-criado_em')

    # IDs que o usuário pode aprovar agora (para seleção em lote / aprovar todos)
    if is_gestor_simples:
        ids_aprovaveis = list(
            solicitacoes.filter(status_gestor=SolicitacaoReembolso.STATUS_PENDENTE).values_list("pk", flat=True)
        )
    else:
        ids_aprovaveis = list(
            solicitacoes.filter(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
                status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE,
            ).values_list("pk", flat=True)
        )
    
    # Paginação - 5 por página
    paginator = Paginator(solicitacoes, 5)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    
    # Converter page_obj para lista para processar em paralelo
    page_obj_list = list(page_obj)
    
    # Consultar status DocuSign em paralelo apenas para solicitações aprovadas pelo gestor admin
    solicitacoes_para_docusign = [
        sol for sol in page_obj_list 
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
    ]
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        solicitacoes_para_docusign,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Converter datas para timezone de Brasília e adicionar informações do solicitante
    solicitacoes_com_data = []
    for sol in page_obj_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        # Garantir que sempre tenha um email ou username como fallback
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            # Atualizar status_docusign no objeto se foi atualizado
            if sol.status_docusign_info:
                sol.status_docusign = sol.status_docusign_info.get('status', sol.status_docusign)
        else:
            sol.status_docusign_info = None
        # Determinar qual status mostrar e se pode aprovar/rejeitar (agora com status DocuSign atualizado)
        sol.status_descritivo = _get_status_descritivo(sol)
        if is_gestor_simples:
            sol.pode_decidir = (sol.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE)
            sol.pode_marcar_pago = False
            sol.pode_concluir = False
        else:
            sol.pode_decidir = (sol.status_gestor_admin == SolicitacaoReembolso.STATUS_PENDENTE and sol.status_gestor == SolicitacaoReembolso.STATUS_APROVADO)
            # Pode marcar como pago se está aprovado pelo gestor admin e não está pago
            sol.pode_marcar_pago = (sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO and not sol.pago)
            # Pode concluir se está pago e assinado por todos
            sol.pode_concluir = sol.pago and not sol.concluido and assinaturas.completa(sol)
        solicitacoes_com_data.append(sol)
    
    return render(
        request,
        "intra/aprovar_reembolsos.html",
        {
            "solicitacoes": solicitacoes_com_data,
            "page_obj": page_obj,
            "busca": busca,
            "is_gestor_simples": is_gestor_simples,
            "is_gestor_admin": is_gestor_admin,
            "ids_aprovaveis": ids_aprovaveis,
            "total_aprovaveis": len(ids_aprovaveis),
        },
    )


@login_required
def reembolso_decidir_lote(request):
    """Aprova ou rejeita várias solicitações de uma vez (selecionadas ou todas pendentes)."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)

    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)

    if request.method != "POST":
        return redirect("intra:aprovar_reembolsos")

    acao = (request.POST.get("acao") or "aprovar").strip().lower()
    if acao not in ("aprovar", "rejeitar"):
        messages.error(request, "Ação inválida.")
        return redirect("intra:aprovar_reembolsos")

    aprovar_todos = request.POST.get("aprovar_todos") == "1"
    ids_raw = request.POST.getlist("ids")
    if not ids_raw and request.POST.get("ids_csv"):
        ids_raw = [x.strip() for x in request.POST.get("ids_csv", "").split(",") if x.strip()]

    # Query base das solicitações que este usuário pode decidir
    if is_gestor_simples:
        solicitacoes_qs = SolicitacaoReembolso.objects.filter(
            status_gestor=SolicitacaoReembolso.STATUS_PENDENTE
        ).exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO)

        partes_nome = []
        if request.user.first_name:
            partes_nome.append(request.user.first_name.strip())
        if request.user.last_name:
            partes_nome.append(request.user.last_name.strip())
        nome_completo_usuario = " ".join(partes_nome).strip()

        filtros_gestor = Q()
        if nome_completo_usuario:
            filtros_gestor |= Q(nome_gestor__iexact=nome_completo_usuario)
        if request.user.email:
            filtros_gestor |= Q(nome_gestor__iexact=request.user.email)
        # Ninguém aprova o próprio pedido como gestor
        solicitacoes_qs = solicitacoes_qs.filter(filtros_gestor).exclude(user=request.user)
    else:
        solicitacoes_qs = SolicitacaoReembolso.objects.filter(
            status_gestor=SolicitacaoReembolso.STATUS_APROVADO,
            status_gestor_admin=SolicitacaoReembolso.STATUS_PENDENTE,
        )

    if not aprovar_todos or acao == "rejeitar":
        # Rejeição em lote sempre exige IDs explícitos (motivo por solicitação)
        if acao == "rejeitar":
            aprovar_todos = False
        try:
            ids = [int(i) for i in ids_raw]
        except (TypeError, ValueError):
            messages.error(request, "Seleção inválida.")
            return redirect("intra:aprovar_reembolsos")
        if not ids:
            messages.warning(
                request,
                "Selecione ao menos uma solicitação para " + ("rejeitar." if acao == "rejeitar" else "aprovar."),
            )
            return redirect("intra:aprovar_reembolsos")
        solicitacoes_qs = solicitacoes_qs.filter(pk__in=ids)

    solicitacoes = list(solicitacoes_qs.select_related("user"))
    if not solicitacoes:
        messages.warning(request, "Nenhuma solicitação pendente encontrada.")
        return redirect("intra:aprovar_reembolsos")

    processadas = 0
    erros = 0

    if acao == "rejeitar":
        motivos_faltando = []
        for sol in solicitacoes:
            motivo = (request.POST.get(f"motivo_{sol.pk}") or request.POST.get(f"motivo[{sol.pk}]") or "").strip()
            if not motivo:
                motivos_faltando.append(sol.pk)
        if motivos_faltando:
            ids_txt = ", ".join(f"#{pk}" for pk in motivos_faltando)
            messages.error(
                request,
                f"Informe o motivo da rejeição para cada solicitação. Faltando: {ids_txt}.",
            )
            return redirect("intra:aprovar_reembolsos")

        for sol in solicitacoes:
            try:
                motivo = (request.POST.get(f"motivo_{sol.pk}") or request.POST.get(f"motivo[{sol.pk}]") or "").strip()[:500]
                if is_gestor_simples:
                    sol.status_gestor = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.aprovado_por_gestor = request.user
                    sol.aprovado_em_gestor = timezone.now()
                    sol.motivo_rejeicao_gestor = motivo
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Rejeitada pelo gestor",
                        descricao=f"Rejeitada pelo gestor (lote). Motivo: {motivo}",
                        usuario=request.user,
                    )
                    _enviar_email_aprovacao_gestor(sol, aprovado=False)
                else:
                    sol.status_gestor_admin = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                    sol.aprovado_por_gestor_admin = request.user
                    sol.aprovado_em_gestor_admin = timezone.now()
                    sol.motivo_rejeicao_gestor_admin = motivo
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Rejeitada pelo gestor administrativo",
                        descricao=f"Rejeitada pelo gestor administrativo (lote). Motivo: {motivo}",
                        usuario=request.user,
                    )
                    _enviar_email_aprovacao_final(sol, aprovado=False)
                processadas += 1
            except Exception:
                logger.exception("Erro ao rejeitar solicitação #%s em lote", sol.pk)
                erros += 1

        if processadas:
            label = "solicitação rejeitada" if processadas == 1 else "solicitações rejeitadas"
            messages.success(request, f"{processadas} {label}.")
        if erros:
            messages.warning(request, f"{erros} solicitação(ões) não puderam ser processadas.")
        return redirect("intra:aprovar_reembolsos")

    # --- Aprovar ---
    if is_gestor_simples:
        for sol in solicitacoes:
            try:
                sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = ""
                sol.save()
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor",
                    descricao=f"Solicitação aprovada pelo gestor (aprovação em lote). Valor total: R$ {sol.valor_total:.2f}",
                    usuario=request.user,
                )
                _enviar_email_aprovacao_gestor(sol, aprovado=True)
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
                processadas += 1
            except Exception:
                logger.exception("Erro ao aprovar solicitação #%s em lote", sol.pk)
                erros += 1
        if processadas:
            label = "solicitação aprovada" if processadas == 1 else "solicitações aprovadas"
            messages.success(
                request,
                f"{processadas} {label} pelo gestor. Aguardando aprovação do gestor administrativo.",
            )
    else:
        # Gestor admin: aprovar + opcionalmente programar pagamento / marcar pago
        data_pagamento = (request.POST.get("data_pagamento") or "").strip()
        marcar_como_pago = request.POST.get("marcar_como_pago", "") == "on"

        if not marcar_como_pago and not data_pagamento:
            messages.error(request, "Informe uma data de pagamento ou marque como pago imediatamente.")
            return redirect("intra:aprovar_reembolsos")

        from datetime import date as date_cls

        data_obj = None
        if data_pagamento and not marcar_como_pago:
            try:
                data_obj = datetime.strptime(data_pagamento, "%Y-%m-%d").date()
            except ValueError:
                messages.error(request, "Data de pagamento inválida.")
                return redirect("intra:aprovar_reembolsos")

        hoje = date_cls.today()

        for sol in solicitacoes:
            try:
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = ""
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor administrativo",
                    descricao=(
                        f"Solicitação aprovada pelo gestor administrativo (aprovação em lote). "
                        f"Valor total: R$ {sol.valor_total:.2f}."
                    ),
                    usuario=request.user,
                )
                _enviar_email_aprovacao_final(sol, aprovado=True)

                if marcar_como_pago or (data_obj and data_obj <= hoje):
                    sol.pago = True
                    sol.pago_em = timezone.now()
                    sol.status = SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS
                    sol.data_pagamento_programada = None
                    sol.save()
                    tag, extra = _pedir_assinaturas(sol, request)
                    if tag not in ("ok", "skipped"):
                        logger.error(
                            "Pedido de assinatura falhou (lote, solicitação #%s): %s",
                            sol.pk,
                            extra,
                        )
                else:
                    sol.data_pagamento_programada = data_obj
                    sol.status = SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO
                    sol.pago = False
                    sol.save()
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        usuario=request.user,
                        acao="PROGRAMACAO_PAGAMENTO",
                        descricao=f"Data de pagamento programada para {data_obj.strftime('%d/%m/%Y')} (aprovação em lote)",
                    )
                processadas += 1
            except Exception:
                logger.exception("Erro ao aprovar solicitação #%s em lote (admin)", sol.pk)
                erros += 1

        if processadas:
            label = "solicitação aprovada" if processadas == 1 else "solicitações aprovadas"
            if marcar_como_pago or (data_obj and data_obj <= hoje):
                marcada = "marcada como paga" if processadas == 1 else "marcadas como pagas"
                messages.success(request, f"{processadas} {label} e {marcada}.")
            else:
                messages.success(
                    request,
                    f"{processadas} {label} com pagamento programado para {data_obj.strftime('%d/%m/%Y')}.",
                )

    if erros:
        messages.warning(request, f"{erros} solicitação(ões) não puderam ser processadas.")

    return redirect("intra:aprovar_reembolsos")


@login_required
def reembolso_decidir(request, pk):
    """Aprova ou rejeita uma solicitação (gestor ou gestor administrativo)."""
    is_gestor_simples = _is_gestor_simples(request.user)
    is_gestor_admin = _is_gestor(request.user)
    
    if not is_gestor_simples and not is_gestor_admin:
        return HttpResponse("Acesso restrito a Gestores ou Gestores Administrativos.", status=403)
    
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    
    # Verificar se a solicitação pode ser processada pelo usuário atual
    if is_gestor_simples:
        # Gestor só pode processar se ainda estiver pendente para ele
        if sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.warning(request, "Esta solicitação já foi processada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        if sol.user_id == request.user.pk:
            messages.error(request, "Você não pode aprovar o próprio pedido.")
            return redirect("intra:aprovar_reembolsos")
        if not pode_decidir_como_gestor(request.user, sol):
            messages.error(request, "Você não é o gestor indicado nesta solicitação.")
            return redirect("intra:aprovar_reembolsos")
    else:
        # Gestor Administrativo só pode processar se já foi aprovado pelo gestor
        if sol.status_gestor != SolicitacaoReembolso.STATUS_APROVADO:
            messages.warning(request, "Esta solicitação ainda não foi aprovada pelo gestor.")
            return redirect("intra:aprovar_reembolsos")
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            messages.warning(request, "Esta solicitação já foi processada pelo gestor administrativo.")
            return redirect("intra:aprovar_reembolsos")
    
    if request.method == "POST":
        acao = request.POST.get("acao")
        
        if is_gestor_simples:
            # Aprovação/rejeição do Gestor (primeiro nível)
            if acao == "aprovar":
                sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = ""
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor",
                    descricao=f"Solicitação aprovada pelo gestor. Valor total: R$ {sol.valor_total:.2f}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante informando aprovação do gestor
                _enviar_email_aprovacao_gestor(sol, aprovado=True)
                # Enviar e-mail ao gestor administrativo informando nova solicitação aprovada
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
                messages.success(request, "Solicitação aprovada pelo gestor. Aguardando aprovação do gestor administrativo.")
            elif acao == "rejeitar":
                motivo = (request.POST.get("motivo_rejeicao") or "").strip()
                if not motivo:
                    messages.error(request, "É obrigatório informar o motivo da rejeição.")
                    return redirect("intra:aprovar_reembolsos")
                # Rejeitar mas voltar status_gestor para PENDENTE para permitir edição
                sol.status_gestor = SolicitacaoReembolso.STATUS_REJEITADO
                sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                sol.aprovado_por_gestor = request.user
                sol.aprovado_em_gestor = timezone.now()
                sol.motivo_rejeicao_gestor = motivo[:500]
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Rejeitada pelo gestor",
                    descricao=f"Rejeitada pelo gestor. Motivo: {motivo[:500]}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante informando rejeição do gestor
                _enviar_email_aprovacao_gestor(sol, aprovado=False)
                messages.success(request, "Solicitação rejeitada pelo gestor. O solicitante pode editar e reenviar.")
        else:
            # Aprovação/rejeição do Gestor Administrativo (segundo nível)
            if acao == "aprovar":
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_APROVADO
                sol.status = SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO  # Status: Aprovado - Aguardando pagamento
                sol.pago = False  # Ainda não foi pago
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = ""
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Aprovada pelo gestor administrativo",
                    descricao=f"Solicitação aprovada pelo gestor administrativo. Valor total: R$ {sol.valor_total:.2f}. Aguardando pagamento.",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante e ao gestor informando aprovação
                _enviar_email_aprovacao_final(sol, aprovado=True)
                messages.success(request, "Solicitação aprovada pelo gestor administrativo. Aguardando pagamento.")
            elif acao == "rejeitar":
                motivo = (request.POST.get("motivo_rejeicao") or "").strip()
                if not motivo:
                    messages.error(request, "É obrigatório informar o motivo da rejeição.")
                    return redirect("intra:aprovar_reembolsos")
                # Rejeitar mas voltar status_gestor_admin para PENDENTE para permitir edição
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_REJEITADO
                sol.status = SolicitacaoReembolso.STATUS_REJEITADO
                sol.aprovado_por_gestor_admin = request.user
                sol.aprovado_em_gestor_admin = timezone.now()
                sol.motivo_rejeicao_gestor_admin = motivo[:500]
                sol.save()
                # Registrar no histórico
                HistoricoReembolso.objects.create(
                    solicitacao=sol,
                    acao="Rejeitada pelo gestor administrativo",
                    descricao=f"Rejeitada pelo gestor administrativo. Motivo: {motivo[:500]}",
                    usuario=request.user
                )
                # Enviar e-mail ao solicitante e ao gestor informando rejeição
                _enviar_email_aprovacao_final(sol, aprovado=False)
                messages.success(request, "Solicitação rejeitada pelo gestor administrativo. O solicitante pode editar e reenviar.")
        
        return redirect("intra:aprovar_reembolsos")
    return redirect("intra:aprovar_reembolsos")
