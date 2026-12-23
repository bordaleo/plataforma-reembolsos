"""Listas de pedidos de cada papel."""
from datetime import datetime

from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, InvalidPage, Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils.timezone import localtime

from ..catalogo import _tipos_despesa_choices, _tipos_despesa_labels, CENTROS_CUSTO
from ..comum import _is_gestor, _is_gestor_simples, _q_excluir_solicitacao_ja_concluida
from ..models import ItemReembolso, PerfilSolicitante, SolicitacaoReembolso
from ..pedido_assinatura import (
    _consulta_docusign_sem_cache,
    _get_status_assinatura_docusign_parallel,
    _processar_pagamentos_programados,
)
from ..situacao import _get_status_descritivo


@login_required
def meus_reembolsos(request):
    """Lista de solicitações de reembolso do usuário."""
    # Otimizar query com prefetch_related para itens
    solicitacoes = SolicitacaoReembolso.objects.filter(user=request.user).prefetch_related('itens').order_by('-criado_em')
    
    # Paginação - 10 por página
    page_number = request.GET.get('page', 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    
    paginator = Paginator(solicitacoes, 10)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)
    
    # Converter para lista para processar em paralelo apenas os itens da página atual
    solicitacoes_list = list(page_obj)
    
    # Consultar status DocuSign em paralelo apenas para solicitações aprovadas pelo gestor admin
    solicitacoes_para_docusign = [
        sol for sol in solicitacoes_list 
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO
    ]
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        solicitacoes_para_docusign,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Converter datas para timezone de Brasília e coletar códigos de despesa dos itens
    # Os objetos em solicitacoes_list são os mesmos do page_obj, então as modificações serão refletidas
    for sol in solicitacoes_list:
        sol.criado_em_brasilia = localtime(sol.criado_em)
        # Coletar códigos de despesa únicos dos itens (já está em cache do prefetch_related)
        codigos_despesa = []
        for item in sol.itens.all():
            if item.cod_despesa and item.cod_despesa not in codigos_despesa:
                codigos_despesa.append(item.cod_despesa)
        sol.codigos_despesa = ', '.join(codigos_despesa) if codigos_despesa else '—'
        # Usar resultado do cache/paralelo
        if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
            sol.status_docusign_info = status_docusign_map.get(sol.pk)
            # Atualizar status_docusign no objeto se foi atualizado
            if sol.status_docusign_info:
                sol.status_docusign = sol.status_docusign_info.get('status', sol.status_docusign)
        else:
            sol.status_docusign_info = None
        # Adicionar status descritivo (agora com status DocuSign atualizado)
        sol.status_descritivo = _get_status_descritivo(sol)
    
    return render(
        request,
        "intra/meus_reembolsos.html",
        {"page_obj": page_obj},
    )


@login_required
def ultimos_reembolsos(request):
    """Lista os últimos reembolsos aprovados e rejeitados para o gestor administrativo."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    # Processar pagamentos programados que já passaram da data
    _processar_pagamentos_programados(request)
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    tabela_atual = request.GET.get('tabela_atual', 'em-processo')  # Tabela atual sendo visualizada
    
    # Construir filtros base para 3 categorias: Em Processo, Concluído, Rejeitado
    # Em Processo: solicitações aprovadas pelo gestor que não são concluídas ou rejeitadas pelo gestor admin
    # Inclui também solicitações com pagamento agendado (STATUS_PAGAMENTO_AGENDADO)
    # NÃO inclui: aguardando_gestor (status_gestor = PENDENTE) e rejeitado_gestor (status_gestor = REJEITADO)
    filtros_em_processo = (
        (
            Q(
                status_gestor=SolicitacaoReembolso.STATUS_APROVADO,  # Apenas aprovadas pelo gestor
                concluido=False,
            )
            & ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
        )
        | Q(
            status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            pago=False,
            concluido=False,
        )
    ) & _q_excluir_solicitacao_ja_concluida()
    
    filtros_rejeitados = Q(
        status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
    )
    
    filtros_concluidos = Q(
        status=SolicitacaoReembolso.STATUS_CONCLUIDO
    ) | Q(
        concluido=True  # Compatibilidade com dados antigos
    )
    
    # Aplicar filtros comuns
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_em_processo &= Q(pk=id_valor)
            filtros_rejeitados &= Q(pk=id_valor)
            filtros_concluidos &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor_admin__date__gte=data_inicio_obj)
            filtros_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__lte=data_fim_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor_admin__date__lte=data_fim_obj)
            filtros_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_em_processo &= Q(centro_custo=centro_custo_filtro)
        filtros_rejeitados &= Q(centro_custo=centro_custo_filtro)
        filtros_concluidos &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de status - aplicar apenas na tabela atual
    # IMPORTANTE: Este filtro deve ser aplicado DEPOIS dos outros filtros comuns
    # para garantir que apenas a tabela atual seja filtrada
    if status_filtro:
        if tabela_atual == 'concluidos':
            # Para concluídos, filtrar por status CONCLUIDO
            if status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
                # Aplicar filtro de status: mostrar APENAS os que têm status=CONCLUIDO
                # Substituir o filtro base para garantir que mostra apenas status=CONCLUIDO
                # Manter os outros filtros já aplicados (id, data, centro_custo, etc)
                filtros_base_concluidos = Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
                # Reaplicar filtros comuns que já foram aplicados
                if id_filtro:
                    try:
                        id_valor = int(id_filtro)
                        filtros_base_concluidos &= Q(pk=id_valor)
                    except ValueError:
                        pass
                if data_inicio:
                    try:
                        data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
                    except ValueError:
                        pass
                if data_fim:
                    try:
                        data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
                    except ValueError:
                        pass
                if centro_custo_filtro:
                    filtros_base_concluidos &= Q(centro_custo=centro_custo_filtro)
                filtros_concluidos = filtros_base_concluidos
            else:
                filtros_concluidos = Q(pk__in=[])  # Nenhum resultado se o status não for CONCLUIDO
        elif tabela_atual == 'rejeitados':
            # Para rejeitados, verificar status_gestor_admin
            if status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
                # O filtro base já inclui status_gestor_admin=REJEITADO, então apenas manter
                # Mas vamos garantir que também verifica o campo status
                filtros_rejeitados = filtros_rejeitados & (Q(status=SolicitacaoReembolso.STATUS_REJEITADO) | Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO))
            else:
                filtros_rejeitados = Q(pk__in=[])  # Nenhum resultado se o status não for REJEITADO
        else:  # em-processo
            # Para em-processo, aplicar filtro de status específico
            # Substituir o filtro base para garantir que mostra APENAS o status selecionado
            # O filtro base de em-processo inclui várias condições, mas quando há filtro de status,
            # devemos mostrar APENAS o status selecionado
            filtros_base_em_processo = (
                Q(status=status_filtro, concluido=False)
                & ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
                & _q_excluir_solicitacao_ja_concluida()
            )
            # Reaplicar filtros comuns que já foram aplicados
            if id_filtro:
                try:
                    id_valor = int(id_filtro)
                    filtros_base_em_processo &= Q(pk=id_valor)
                except ValueError:
                    pass
            if data_inicio:
                try:
                    data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
                except ValueError:
                    pass
            if data_fim:
                try:
                    data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__lte=data_fim_obj)
                except ValueError:
                    pass
            if centro_custo_filtro:
                filtros_base_em_processo &= Q(centro_custo=centro_custo_filtro)
            filtros_em_processo = filtros_base_em_processo
    
    # Filtro de tipo de despesa (via itens)
    if tipo_despesa_filtro:
        # Obter IDs das solicitações que têm itens com esse tipo de despesa
        filtros_itens = Q(tipo_despesa=tipo_despesa_filtro)
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Se houver filtro de status, aplicar também no filtro de itens
        if status_filtro:
            filtros_itens &= Q(solicitacao__status=status_filtro)
        
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        # Aplicar apenas na tabela atual se houver filtro de status
        if status_filtro:
            if tabela_atual == 'concluidos':
                filtros_concluidos &= Q(pk__in=solicitacoes_ids)
            elif tabela_atual == 'rejeitados':
                filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            else:  # em-processo
                # Garantir que o filtro de status não seja sobrescrito
                filtros_em_processo = filtros_em_processo & Q(pk__in=solicitacoes_ids)
        else:
            filtros_em_processo &= Q(pk__in=solicitacoes_ids)
            filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            filtros_concluidos &= Q(pk__in=solicitacoes_ids)
    
    # Buscar solicitações nas 3 categorias com prefetch_related para evitar N+1
    em_processo_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_em_processo
    ).order_by('-criado_em')
    
    rejeitados_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_rejeitados
    ).order_by('-aprovado_em_gestor_admin')
    
    concluidos_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_concluidos
    ).order_by('-concluido_em')
    
    # Paginação - 10 por página
    page_em_processo = request.GET.get('page_em_processo', 1)
    page_rejeitados = request.GET.get('page_rejeitados', 1)
    page_concluidos = request.GET.get('page_concluidos', 1)
    
    paginator_em_processo = Paginator(em_processo_queryset, 10)
    paginator_rejeitados = Paginator(rejeitados_queryset, 10)
    paginator_concluidos = Paginator(concluidos_queryset, 10)
    
    page_obj_em_processo = paginator_em_processo.get_page(page_em_processo)
    page_obj_rejeitados = paginator_rejeitados.get_page(page_rejeitados)
    page_obj_concluidos = paginator_concluidos.get_page(page_concluidos)
    
    # Consultar status DocuSign em paralelo para todas as solicitações em processo
    em_processo_list = list(page_obj_em_processo)
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        em_processo_list,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Preparar dados para exibição - Em Processo
    em_processo_com_data = []
    for sol in em_processo_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        sol.status_descritivo = _get_status_descritivo(sol)
        # Pode marcar como pago se tem pagamento agendado
        sol.pode_marcar_pago = (sol.status == SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO and not sol.pago)
        ds = (sol.status_docusign or "").lower()
        sol.pode_reenviar_docusign = bool(
            sol.pago
            and (sol.envelope_id_docusign or "").strip()
            and ds not in ("completed", "signed", "voided", "declined")
        )
        em_processo_com_data.append(sol)
    
    # Preparar dados para exibição - Rejeitados
    rejeitados_list = list(page_obj_rejeitados)
    rejeitados_com_data = []
    for sol in rejeitados_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        sol.status_descritivo = _get_status_descritivo(sol)
        rejeitados_com_data.append(sol)
    
    # Preparar dados para exibição - Concluídos
    concluidos_list = list(page_obj_concluidos)
    concluidos_com_data = []
    for sol in concluidos_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        sol.status_descritivo = _get_status_descritivo(sol)
        concluidos_com_data.append(sol)
    
    # Função helper para construir URL sem um filtro específico
    def get_url_without_filter(exclude_param):
        params = {}
        if data_inicio and exclude_param != 'data_inicio':
            params['data_inicio'] = data_inicio
        if data_fim and exclude_param != 'data_fim':
            params['data_fim'] = data_fim
        if status_filtro and exclude_param != 'status':
            params['status'] = status_filtro
        if centro_custo_filtro and exclude_param != 'centro_custo':
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro and exclude_param != 'tipo_despesa':
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro and exclude_param != 'id':
            params['id'] = id_filtro
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # Labels para os filtros - usar os nomes do STATUS_CHOICES
    status_labels = dict(SolicitacaoReembolso.STATUS_CHOICES)
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    
    # Construir lista de badges de filtros ativos
    active_filter_badges = []
    if data_inicio:
        active_filter_badges.append({
            'label': f'Data Início: {data_inicio}',
            'remove_url': get_url_without_filter('data_inicio')
        })
    if data_fim:
        active_filter_badges.append({
            'label': f'Data Fim: {data_fim}',
            'remove_url': get_url_without_filter('data_fim')
        })
    if status_filtro:
        active_filter_badges.append({
            'label': f'Status: {status_labels.get(status_filtro, status_filtro)}',
            'remove_url': get_url_without_filter('status')
        })
    if centro_custo_filtro:
        active_filter_badges.append({
            'label': f'Centro de Custo: {centro_labels.get(centro_custo_filtro, centro_custo_filtro)}',
            'remove_url': get_url_without_filter('centro_custo')
        })
    if tipo_despesa_filtro:
        active_filter_badges.append({
            'label': f'Tipo de Despesa: {tipo_labels.get(tipo_despesa_filtro, tipo_despesa_filtro)}',
            'remove_url': get_url_without_filter('tipo_despesa')
        })
    if id_filtro:
        active_filter_badges.append({
            'label': f'ID: #{id_filtro}',
            'remove_url': get_url_without_filter('id')
        })
    
    # Opções para status baseado na tabela atual
    # Em Processo: apenas status que aparecem nessa tabela
    # Concluídos: apenas CONCLUIDO
    # Rejeitados: apenas REJEITADO
    if tabela_atual == 'concluidos':
        status_choices = [
            (SolicitacaoReembolso.STATUS_CONCLUIDO, 'Concluído'),
        ]
    elif tabela_atual == 'rejeitados':
        status_choices = [
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
        ]
    else:  # em-processo
        status_choices = [
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aprovado - Aguardando pagamento'),
            (SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, 'Solicitação aprovada - Pagamento agendado'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando assinaturas'),
        ]
    
    return render(
        request,
        "intra/ultimos_reembolsos.html",
        {
            "em_processo": em_processo_com_data,
            "rejeitados": rejeitados_com_data,
            "concluidos": concluidos_com_data,
            "page_obj_em_processo": page_obj_em_processo,
            "page_obj_rejeitados": page_obj_rejeitados,
            "page_obj_concluidos": page_obj_concluidos,
            "tabela_atual": tabela_atual,
            "filtros": {
                "data_inicio": data_inicio,
                "data_fim": data_fim,
                "status": status_filtro,
                "centro_custo": centro_custo_filtro,
                "tipo_despesa": tipo_despesa_filtro,
                "id": id_filtro,
            },
            "status_choices": status_choices,
            "centros_custo": CENTROS_CUSTO,
            "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
            "active_filter_badges": active_filter_badges,
        },
    )


@login_required
def ultimos_reembolsos_gestor(request):
    """Lista os últimos reembolsos aprovados e rejeitados pelo gestor simples."""
    if not _is_gestor_simples(request.user):
        return HttpResponse("Acesso restrito a Gestores.", status=403)
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    tabela_atual = request.GET.get('tabela_atual', 'em-processo')  # Tabela atual sendo visualizada
    
    # Construir filtros base para 3 categorias: Em Processo, Concluído, Rejeitado
    # Em Processo: tudo que não é concluído ou rejeitado pelo gestor
    filtros_em_processo = (
        Q(
            aprovado_por_gestor=request.user,
            concluido=False,
        )
        & ~Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
        & ~Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
    )
    
    filtros_rejeitados = Q(
        status_gestor=SolicitacaoReembolso.STATUS_REJEITADO,
        aprovado_por_gestor=request.user
    )
    
    filtros_concluidos = (
        Q(concluido=True, aprovado_por_gestor=request.user)
        | Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO, aprovado_por_gestor=request.user)
    )
    
    # Aplicar filtros comuns
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_em_processo &= Q(pk=id_valor)
            filtros_rejeitados &= Q(pk=id_valor)
            filtros_concluidos &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor__date__gte=data_inicio_obj)
            filtros_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_em_processo &= Q(criado_em__date__lte=data_fim_obj)
            filtros_rejeitados &= Q(aprovado_em_gestor__date__lte=data_fim_obj)
            filtros_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_em_processo &= Q(centro_custo=centro_custo_filtro)
        filtros_rejeitados &= Q(centro_custo=centro_custo_filtro)
        filtros_concluidos &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de status - aplicar apenas na tabela atual
    # IMPORTANTE: Este filtro deve ser aplicado DEPOIS dos outros filtros comuns
    # para garantir que apenas a tabela atual seja filtrada
    if status_filtro:
        if tabela_atual == 'concluidos':
            # Para concluídos, filtrar por status CONCLUIDO
            if status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
                # Aplicar filtro de status: mostrar APENAS os que têm status=CONCLUIDO
                # Substituir o filtro base para garantir que mostra apenas status=CONCLUIDO
                # Manter os outros filtros já aplicados (id, data, centro_custo, etc)
                filtros_base_concluidos = Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO, aprovado_por_gestor=request.user)
                # Reaplicar filtros comuns que já foram aplicados
                if id_filtro:
                    try:
                        id_valor = int(id_filtro)
                        filtros_base_concluidos &= Q(pk=id_valor)
                    except ValueError:
                        pass
                if data_inicio:
                    try:
                        data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__gte=data_inicio_obj)
                    except ValueError:
                        pass
                if data_fim:
                    try:
                        data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                        filtros_base_concluidos &= Q(concluido_em__date__lte=data_fim_obj)
                    except ValueError:
                        pass
                if centro_custo_filtro:
                    filtros_base_concluidos &= Q(centro_custo=centro_custo_filtro)
                filtros_concluidos = filtros_base_concluidos
            else:
                filtros_concluidos = Q(pk__in=[])  # Nenhum resultado se o status não for CONCLUIDO
        elif tabela_atual == 'rejeitados':
            # Para rejeitados, verificar status_gestor
            if status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
                # O filtro base já inclui status_gestor=REJEITADO, então apenas manter
                # Mas vamos garantir que também verifica o campo status
                filtros_rejeitados = filtros_rejeitados & (Q(status=SolicitacaoReembolso.STATUS_REJEITADO) | Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO))
            else:
                filtros_rejeitados = Q(pk__in=[])  # Nenhum resultado se o status não for REJEITADO
        else:  # em-processo
            # Para em-processo, aplicar filtro de status específico
            # Substituir o filtro base para garantir que mostra APENAS o status selecionado
            # O filtro base de em-processo inclui várias condições, mas quando há filtro de status,
            # devemos mostrar APENAS o status selecionado
            filtros_base_em_processo = (
                Q(status=status_filtro, aprovado_por_gestor=request.user, concluido=False)
                & ~Q(status_gestor=SolicitacaoReembolso.STATUS_REJEITADO)
                & ~Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO)
            )
            # Reaplicar filtros comuns que já foram aplicados
            if id_filtro:
                try:
                    id_valor = int(id_filtro)
                    filtros_base_em_processo &= Q(pk=id_valor)
                except ValueError:
                    pass
            if data_inicio:
                try:
                    data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__gte=data_inicio_obj)
                except ValueError:
                    pass
            if data_fim:
                try:
                    data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                    filtros_base_em_processo &= Q(criado_em__date__lte=data_fim_obj)
                except ValueError:
                    pass
            if centro_custo_filtro:
                filtros_base_em_processo &= Q(centro_custo=centro_custo_filtro)
            filtros_em_processo = filtros_base_em_processo
    
    # Filtro de tipo de despesa (via itens)
    if tipo_despesa_filtro:
        filtros_itens = Q(tipo_despesa=tipo_despesa_filtro)
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Se houver filtro de status, aplicar também no filtro de itens
        if status_filtro:
            filtros_itens &= Q(solicitacao__status=status_filtro)
        
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        # Aplicar apenas na tabela atual se houver filtro de status
        if status_filtro:
            if tabela_atual == 'concluidos':
                filtros_concluidos &= Q(pk__in=solicitacoes_ids)
            elif tabela_atual == 'rejeitados':
                filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            else:  # em-processo
                # Garantir que o filtro de status não seja sobrescrito
                filtros_em_processo = filtros_em_processo & Q(pk__in=solicitacoes_ids)
        else:
            filtros_em_processo &= Q(pk__in=solicitacoes_ids)
            filtros_rejeitados &= Q(pk__in=solicitacoes_ids)
            filtros_concluidos &= Q(pk__in=solicitacoes_ids)
    
    # Buscar solicitações nas 3 categorias com prefetch_related para evitar N+1
    em_processo_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_em_processo
    ).order_by('-criado_em')
    
    rejeitados_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_rejeitados
    ).order_by('-aprovado_em_gestor')
    
    concluidos_queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
        "user__perfil_solicitante"
    ).filter(
        filtros_concluidos
    ).order_by('-concluido_em')
    
    # Paginação - 10 por página
    page_em_processo = request.GET.get('page_em_processo', 1)
    page_rejeitados = request.GET.get('page_rejeitados', 1)
    page_concluidos = request.GET.get('page_concluidos', 1)
    
    paginator_em_processo = Paginator(em_processo_queryset, 10)
    paginator_rejeitados = Paginator(rejeitados_queryset, 10)
    paginator_concluidos = Paginator(concluidos_queryset, 10)
    
    page_obj_em_processo = paginator_em_processo.get_page(page_em_processo)
    page_obj_rejeitados = paginator_rejeitados.get_page(page_rejeitados)
    page_obj_concluidos = paginator_concluidos.get_page(page_concluidos)
    
    # Consultar status DocuSign em paralelo para todas as solicitações
    em_processo_list = list(page_obj_em_processo)
    status_docusign_map = _get_status_assinatura_docusign_parallel(
        em_processo_list,
        use_cache=not _consulta_docusign_sem_cache(request),
    )
    
    # Preparar dados para exibição - Em Processo
    em_processo_com_data = []
    for sol in em_processo_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Usar resultado do cache/paralelo
        sol.status_docusign_info = status_docusign_map.get(sol.pk)
        sol.status_descritivo = _get_status_descritivo(sol)
        em_processo_com_data.append(sol)
    
    rejeitados_list = list(page_obj_rejeitados)
    rejeitados_com_data = []
    for sol in rejeitados_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Adicionar status descritivo
        sol.status_descritivo = _get_status_descritivo(sol)
        rejeitados_com_data.append(sol)
    
    concluidos_list = list(page_obj_concluidos)
    concluidos_com_data = []
    for sol in concluidos_list:
        sol.criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        sol.concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        # Usar prefetch_related para evitar query adicional
        try:
            perfil = sol.user.perfil_solicitante
            sol.nome_solicitante = perfil.nome_solicitante or ""
        except (PerfilSolicitante.DoesNotExist, AttributeError):
            sol.nome_solicitante = ""
        sol.email_solicitante = sol.user.email or sol.user.username or "—"
        # Adicionar status descritivo
        sol.status_descritivo = _get_status_descritivo(sol)
        concluidos_com_data.append(sol)
    
    # Função helper para construir URL sem um filtro específico
    def get_url_without_filter(exclude_param):
        params = {}
        if data_inicio and exclude_param != 'data_inicio':
            params['data_inicio'] = data_inicio
        if data_fim and exclude_param != 'data_fim':
            params['data_fim'] = data_fim
        if status_filtro and exclude_param != 'status':
            params['status'] = status_filtro
        if centro_custo_filtro and exclude_param != 'centro_custo':
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro and exclude_param != 'tipo_despesa':
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro and exclude_param != 'id':
            params['id'] = id_filtro
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # Labels para os filtros - usar os nomes do STATUS_CHOICES
    status_labels = dict(SolicitacaoReembolso.STATUS_CHOICES)
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    
    # Construir lista de badges de filtros ativos
    active_filter_badges = []
    if data_inicio:
        active_filter_badges.append({
            'label': f'Data Início: {data_inicio}',
            'remove_url': get_url_without_filter('data_inicio')
        })
    if data_fim:
        active_filter_badges.append({
            'label': f'Data Fim: {data_fim}',
            'remove_url': get_url_without_filter('data_fim')
        })
    if status_filtro:
        active_filter_badges.append({
            'label': f'Status: {status_labels.get(status_filtro, status_filtro)}',
            'remove_url': get_url_without_filter('status')
        })
    if centro_custo_filtro:
        active_filter_badges.append({
            'label': f'Centro de Custo: {centro_labels.get(centro_custo_filtro, centro_custo_filtro)}',
            'remove_url': get_url_without_filter('centro_custo')
        })
    if tipo_despesa_filtro:
        active_filter_badges.append({
            'label': f'Tipo de Despesa: {tipo_labels.get(tipo_despesa_filtro, tipo_despesa_filtro)}',
            'remove_url': get_url_without_filter('tipo_despesa')
        })
    if id_filtro:
        active_filter_badges.append({
            'label': f'ID: #{id_filtro}',
            'remove_url': get_url_without_filter('id')
        })
    
    # Opções para status baseado na tabela atual
    # Em Processo: apenas status que aparecem nessa tabela
    # Concluídos: apenas CONCLUIDO
    # Rejeitados: apenas REJEITADO
    if tabela_atual == 'concluidos':
        status_choices = [
            (SolicitacaoReembolso.STATUS_CONCLUIDO, 'Concluído'),
        ]
    elif tabela_atual == 'rejeitados':
        status_choices = [
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
        ]
    else:  # em-processo
        status_choices = [
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aprovado - Aguardando pagamento'),
            (SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, 'Solicitação aprovada - Pagamento agendado'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando assinaturas'),
        ]
    
    return render(
        request,
        "intra/ultimos_reembolsos_gestor.html",
        {
            "em_processo": em_processo_com_data,
            "rejeitados": rejeitados_com_data,
            "concluidos": concluidos_com_data,
            "page_obj_em_processo": page_obj_em_processo,
            "page_obj_rejeitados": page_obj_rejeitados,
            "page_obj_concluidos": page_obj_concluidos,
            "tabela_atual": tabela_atual,
            "filtros": {
                "data_inicio": data_inicio,
                "data_fim": data_fim,
                "status": status_filtro,
                "centro_custo": centro_custo_filtro,
                "tipo_despesa": tipo_despesa_filtro,
                "id": id_filtro,
            },
            "status_choices": status_choices,
            "centros_custo": CENTROS_CUSTO,
            "tipos_despesa": _tipos_despesa_choices(ativos_apenas=False),
            "active_filter_badges": active_filter_badges,
        },
    )
