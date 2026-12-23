"""Dashboard do financeiro."""
import json
from datetime import datetime, timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.timezone import localtime

from ..catalogo import _tipos_despesa_choices, _tipos_despesa_labels, CENTROS_CUSTO
from ..comum import _is_gestor, _q_excluir_solicitacao_ja_concluida
from ..models import ItemReembolso, PerfilSolicitante, SolicitacaoReembolso
from ..situacao import _get_status_descritivo


@login_required
def dashboard_gestor(request):
    """Dashboard com estatísticas de reembolsos para o gestor administrativo."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    
    # Capturar filtros do GET
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    status_filtro = request.GET.get('status', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    
    # Construir filtros base
    filtros_solicitacao = Q()
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_solicitacao &= Q(pk=id_valor)
        except ValueError:
            pass
    
    # Filtro de data início
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_solicitacao &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    # Filtro de data fim
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_solicitacao &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de centro de custo
    if centro_custo_filtro:
        filtros_solicitacao &= Q(centro_custo=centro_custo_filtro)
    
    # Construir filtros base para as três categorias: Concluído, Em Processo, Rejeitado
    # Aplicar filtros comuns primeiro (data, centro_custo, tipo_despesa, id)
    filtros_comuns = Q()
    
    # Filtro de data início
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    # Filtro de data fim
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de centro de custo
    if centro_custo_filtro:
        filtros_comuns &= Q(centro_custo=centro_custo_filtro)
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_comuns &= Q(pk=id_valor)
        except ValueError:
            pass
    
    # Filtros específicos para cada categoria
    # Concluído: status=CONCLUIDO ou concluido=True
    filtros_concluidos = filtros_comuns & (
        Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
    )
    
    # Em Processo: aprovadas pelo gestor que não são concluídas ou rejeitadas pelo gestor admin
    filtros_em_processo = filtros_comuns & (
        (
            Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
            ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
        ) | Q(
            status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
            pago=False,
            concluido=False
        )
    ) & _q_excluir_solicitacao_ja_concluida()
    
    # Rejeitados: status_gestor_admin=REJEITADO
    filtros_rejeitados = filtros_comuns & Q(
        status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
    )
    
    # Aplicar filtro de status se especificado
    if status_filtro:
        if status_filtro == 'concluido' or status_filtro == SolicitacaoReembolso.STATUS_CONCLUIDO:
            # Mostrar apenas concluídos
            filtros_em_processo = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])
        elif status_filtro == SolicitacaoReembolso.STATUS_REJEITADO:
            # Mostrar apenas rejeitados
            filtros_concluidos = Q(pk__in=[])
            filtros_em_processo = Q(pk__in=[])
        elif status_filtro in [SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 
                               SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                               SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS]:
            # Mostrar apenas em processo com esse status específico
            filtros_em_processo = (
                filtros_comuns
                & Q(status=status_filtro, concluido=False)
                & _q_excluir_solicitacao_ja_concluida()
            )
            filtros_concluidos = Q(pk__in=[])
            filtros_rejeitados = Q(pk__in=[])
    
    # Querysets base para cada categoria
    queryset_concluidos = SolicitacaoReembolso.objects.filter(filtros_concluidos)
    queryset_em_processo = SolicitacaoReembolso.objects.filter(filtros_em_processo)
    queryset_rejeitados = SolicitacaoReembolso.objects.filter(filtros_rejeitados)
    
    # Para compatibilidade com código existente, manter queryset_base
    
    # Calcular totais e contagens para cada categoria
    # Se houver filtro de tipo de despesa, calcular baseado nos itens
    if tipo_despesa_filtro:
        # Construir filtros para itens considerando tipo de despesa
        filtros_itens_comuns = Q(tipo_despesa=tipo_despesa_filtro)
        
        # Aplicar filtros de data
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_comuns &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_comuns &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        # Aplicar filtro de centro de custo
        if centro_custo_filtro:
            filtros_itens_comuns &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        # Aplicar filtro de ID
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_comuns &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Filtros específicos para cada categoria
        filtros_itens_concluidos = filtros_itens_comuns & (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(solicitacao__concluido=True)
        )
        
        filtros_itens_em_processo = filtros_itens_comuns & (
            (
                Q(solicitacao__status_gestor=SolicitacaoReembolso.STATUS_APROVADO, solicitacao__concluido=False) &
                ~Q(solicitacao__status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
            ) | Q(
                solicitacao__status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                solicitacao__pago=False,
                solicitacao__concluido=False
            )
        )
        
        filtros_itens_rejeitados = filtros_itens_comuns & Q(
            solicitacao__status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
        )
        
        # Calcular totais baseados nos itens
        total_concluido = ItemReembolso.objects.filter(filtros_itens_concluidos).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        total_em_processo = ItemReembolso.objects.filter(filtros_itens_em_processo).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        total_rejeitado = ItemReembolso.objects.filter(filtros_itens_rejeitados).aggregate(
            total=Sum('valor')
        )['total'] or 0
        
        # Contagem de solicitações distintas por categoria (não itens)
        count_concluido = ItemReembolso.objects.filter(filtros_itens_concluidos).values('solicitacao').distinct().count()
        count_em_processo = ItemReembolso.objects.filter(filtros_itens_em_processo).values('solicitacao').distinct().count()
        count_rejeitado = ItemReembolso.objects.filter(filtros_itens_rejeitados).values('solicitacao').distinct().count()
    else:
        # Comportamento padrão: calcular baseado nas solicitações
        total_concluido = queryset_concluidos.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        total_em_processo = queryset_em_processo.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        total_rejeitado = queryset_rejeitados.aggregate(
            total=Sum('valor_total')
        )['total'] or 0
        
        # Contagem por categoria
        count_concluido = queryset_concluidos.count()
        count_em_processo = queryset_em_processo.count()
        count_rejeitado = queryset_rejeitados.count()
    
    # Calcular quantos foram pagos por área (centro de custo)
    # Considerar apenas reembolsos concluídos que foram pagos (pago=True)
    filtros_pagos_por_area = filtros_comuns & Q(
        pago=True,
        status=SolicitacaoReembolso.STATUS_CONCLUIDO
    ) | Q(
        pago=True,
        concluido=True
    )
    
    if tipo_despesa_filtro:
        # Se houver filtro de tipo de despesa, usar itens
        filtros_itens_pagos = Q(
            solicitacao__pago=True,
            tipo_despesa=tipo_despesa_filtro
        ) & (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
            Q(solicitacao__concluido=True)
        )
        
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_pagos &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_pagos &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        if centro_custo_filtro:
            filtros_itens_pagos &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_pagos &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        pagos_por_area = ItemReembolso.objects.filter(
            filtros_itens_pagos
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
    else:
        pagos_por_area = SolicitacaoReembolso.objects.filter(
            filtros_pagos_por_area
        ).values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
    
    pagos_por_area_formatado = []
    for item in pagos_por_area:
        centro_label = dict(CENTROS_CUSTO).get(
            item.get('centro_custo') or item.get('solicitacao__centro_custo'), 
            item.get('centro_custo') or item.get('solicitacao__centro_custo')
        )
        pagos_por_area_formatado.append({
            'centro': centro_label,
            'valor': float(item['total']),
            'count': item['count']
        })
    
    # Gastos por tipo de despesa (usando itens)
    # Construir filtros para ItemReembolso usando relacionamento solicitacao__
    filtros_itens_tipo = Q()
    
    # Aplicar filtros de data via relacionamento
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_itens_tipo &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_itens_tipo &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    # Filtro de status - se não especificado, mostrar apenas concluídos (comportamento padrão)
    if status_filtro and status_filtro != 'TODOS':
        filtros_itens_tipo &= Q(solicitacao__status=status_filtro)
    else:
        # Comportamento padrão: mostrar apenas concluídos para gastos por tipo
        filtros_itens_tipo &= (
            Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
            Q(solicitacao__concluido=True)
        )
    
    # Filtro de centro de custo via relacionamento
    if centro_custo_filtro:
        filtros_itens_tipo &= Q(solicitacao__centro_custo=centro_custo_filtro)
    
    # Filtro de tipo de despesa (campo direto de ItemReembolso)
    if tipo_despesa_filtro:
        filtros_itens_tipo &= Q(tipo_despesa=tipo_despesa_filtro)
    
    # Filtro de ID
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_itens_tipo &= Q(solicitacao__pk=id_valor)
        except ValueError:
            pass
    
    gastos_por_tipo = ItemReembolso.objects.filter(
        filtros_itens_tipo
    ).values('tipo_despesa').annotate(
        total=Sum('valor')
    ).order_by('-total')
    
    tipos_labels = _tipos_despesa_labels()
    gastos_por_tipo_formatado = []
    for item in gastos_por_tipo:
        gastos_por_tipo_formatado.append({
            'tipo': tipos_labels.get(item['tipo_despesa'], item['tipo_despesa']),
            'valor': float(item['total'])
        })
    
    # Gastos por centro de custo
    # Se houver filtro de tipo de despesa, calcular baseado nos itens
    if tipo_despesa_filtro:
        # Usar ItemReembolso para calcular gastos por centro de custo do tipo específico
        filtros_itens_centro = Q()
        
        # Aplicar filtros de data via relacionamento
        if data_inicio:
            try:
                data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
                filtros_itens_centro &= Q(solicitacao__criado_em__date__gte=data_inicio_obj)
            except ValueError:
                pass
        
        if data_fim:
            try:
                data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
                filtros_itens_centro &= Q(solicitacao__criado_em__date__lte=data_fim_obj)
            except ValueError:
                pass
        
        # Filtro de status
        if status_filtro and status_filtro != 'TODOS':
            filtros_itens_centro &= Q(solicitacao__status=status_filtro)
        else:
            # Comportamento padrão: mostrar apenas concluídos para gastos por centro
            filtros_itens_centro &= (
                Q(solicitacao__status=SolicitacaoReembolso.STATUS_CONCLUIDO) |
                Q(solicitacao__concluido=True)
            )
        
        # Filtro de centro de custo via relacionamento
        if centro_custo_filtro:
            filtros_itens_centro &= Q(solicitacao__centro_custo=centro_custo_filtro)
        
        # Filtro de tipo de despesa (obrigatório neste caso)
        filtros_itens_centro &= Q(tipo_despesa=tipo_despesa_filtro)
        
        # Filtro de ID
        if id_filtro:
            try:
                id_valor = int(id_filtro)
                filtros_itens_centro &= Q(solicitacao__pk=id_valor)
            except ValueError:
                pass
        
        # Agrupar por centro de custo e somar valores dos itens
        gastos_por_centro = ItemReembolso.objects.filter(
            filtros_itens_centro
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor')
        ).order_by('-total')
        
        gastos_por_centro_formatado = []
        for item in gastos_por_centro:
            centro_label = dict(CENTROS_CUSTO).get(item['solicitacao__centro_custo'], item['solicitacao__centro_custo'])
            gastos_por_centro_formatado.append({
                'centro': centro_label,
                'valor': float(item['total'])
            })
    else:
        # Comportamento padrão: calcular baseado nas solicitações concluídas
        gastos_por_centro = queryset_concluidos.values('centro_custo').annotate(
            total=Sum('valor_total')
        ).order_by('-total')
        
        gastos_por_centro_formatado = []
        for item in gastos_por_centro:
            centro_label = dict(CENTROS_CUSTO).get(item['centro_custo'], item['centro_custo'])
            gastos_por_centro_formatado.append({
                'centro': centro_label,
                'valor': float(item['total'])
            })
    
    # Reembolsos por mês (últimos 12 meses ou conforme filtro de data)
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            doze_meses_atras = timezone.make_aware(datetime.combine(data_inicio_obj, datetime.min.time()))
        except ValueError:
            doze_meses_atras = timezone.now() - timedelta(days=365)
    else:
        doze_meses_atras = timezone.now() - timedelta(days=365)
    
    # Reembolsos por mês - combinar todas as categorias
    reembolsos_por_mes = SolicitacaoReembolso.objects.filter(
        Q(criado_em__gte=doze_meses_atras) & filtros_comuns
    ).annotate(
        mes=TruncMonth('criado_em')
    ).values('mes').annotate(
        total=Count('id'),
        valor_concluido=Sum('valor_total', filter=(
            Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
        )),
        valor_em_processo=Sum('valor_total', filter=(
            (
                (Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
                 ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)) |
                Q(status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO, pago=False, concluido=False)
            )
            & _q_excluir_solicitacao_ja_concluida()
        )),
        valor_rejeitado=Sum('valor_total', filter=Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO))
    ).order_by('mes')
    
    reembolsos_por_mes_formatado = []
    for item in reembolsos_por_mes:
        mes_brasil = localtime(item['mes']).strftime('%m/%Y') if item['mes'] else ''
        reembolsos_por_mes_formatado.append({
            'mes': mes_brasil,
            'total': item['total'],
            'valor_concluido': float(item['valor_concluido'] or 0),
            'valor_em_processo': float(item['valor_em_processo'] or 0),
            'valor_rejeitado': float(item['valor_rejeitado'] or 0)
        })
    
    # Paginação para Reembolsos por Mês (5 por página)
    page_mes = request.GET.get('page_mes', 1)
    paginator_mes = Paginator(reembolsos_por_mes_formatado, 5)
    page_obj_mes = paginator_mes.get_page(page_mes)
    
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
    
    # Construir URLs de paginação mantendo filtros
    def build_pagination_url(page_mes=None):
        params = {}
        if data_inicio:
            params['data_inicio'] = data_inicio
        if data_fim:
            params['data_fim'] = data_fim
        if status_filtro:
            params['status'] = status_filtro
        if centro_custo_filtro:
            params['centro_custo'] = centro_custo_filtro
        if tipo_despesa_filtro:
            params['tipo_despesa'] = tipo_despesa_filtro
        if id_filtro:
            params['id'] = id_filtro
        if page_mes:
            params['page_mes'] = page_mes
        
        from django.http import QueryDict
        query_string = QueryDict('', mutable=True)
        query_string.update(params)
        return '?' + query_string.urlencode() if params else ''
    
    # URLs de paginação
    pagination_urls = {
        'first': build_pagination_url(1) if page_obj_mes.has_other_pages() else '',
        'prev': build_pagination_url(page_obj_mes.previous_page_number) if page_obj_mes.has_previous() else '',
        'next': build_pagination_url(page_obj_mes.next_page_number) if page_obj_mes.has_next() else '',
        'last': build_pagination_url(page_obj_mes.paginator.num_pages) if page_obj_mes.has_other_pages() else '',
    }
    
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
    
    # Últimos reembolsos aprovados (ordenados por data de aprovação do gestor admin)
    ultimos_aprovados = SolicitacaoReembolso.objects.filter(
        status=SolicitacaoReembolso.STATUS_APROVADO,
        aprovado_em_gestor_admin__isnull=False,
        concluido=True
    ).select_related('user', 'aprovado_por_gestor_admin').order_by('-aprovado_em_gestor_admin')[:10]
    
    # Últimos reembolsos rejeitados (ordenados por data de rejeição do gestor admin)
    ultimos_rejeitados = SolicitacaoReembolso.objects.filter(
        status=SolicitacaoReembolso.STATUS_REJEITADO,
        aprovado_em_gestor_admin__isnull=False,
        concluido=True
    ).select_related('user', 'aprovado_por_gestor_admin').order_by('-aprovado_em_gestor_admin')[:10]
    
    # Preparar dados dos últimos aprovados
    ultimos_aprovados_list = []
    for sol in ultimos_aprovados:
        try:
            perfil = PerfilSolicitante.objects.get(user=sol.user)
            nome_solicitante = perfil.nome_solicitante or sol.user.get_full_name() or sol.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = sol.user.get_full_name() or sol.user.email
        
        ultimos_aprovados_list.append({
            'id': sol.pk,
            'solicitante': nome_solicitante,
            'valor_total': float(sol.valor_total),
            'centro_custo': sol.centro_custo,
            'data_aprovacao': sol.aprovado_em_gestor_admin,
            'aprovado_por': sol.aprovado_por_gestor_admin.get_full_name() if sol.aprovado_por_gestor_admin else 'N/A',
        })
    
    # Preparar dados dos últimos rejeitados
    ultimos_rejeitados_list = []
    for sol in ultimos_rejeitados:
        try:
            perfil = PerfilSolicitante.objects.get(user=sol.user)
            nome_solicitante = perfil.nome_solicitante or sol.user.get_full_name() or sol.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = sol.user.get_full_name() or sol.user.email
        
        ultimos_rejeitados_list.append({
            'id': sol.pk,
            'solicitante': nome_solicitante,
            'valor_total': float(sol.valor_total),
            'centro_custo': sol.centro_custo,
            'data_rejeicao': sol.aprovado_em_gestor_admin,
            'rejeitado_por': sol.aprovado_por_gestor_admin.get_full_name() if sol.aprovado_por_gestor_admin else 'N/A',
            'motivo': sol.motivo_rejeicao_gestor_admin or 'Não informado',
        })
    
    # Estatísticas detalhadas por área (centro de custo)
    # Concluídos por área
    if tipo_despesa_filtro:
        concluidos_por_area = ItemReembolso.objects.filter(
            filtros_itens_concluidos
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
        
        rejeitados_por_area = ItemReembolso.objects.filter(
            filtros_itens_rejeitados
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
        
        em_processo_por_area = ItemReembolso.objects.filter(
            filtros_itens_em_processo
        ).values('solicitacao__centro_custo').annotate(
            total=Sum('valor'),
            count=Count('solicitacao', distinct=True)
        ).order_by('-total')
    else:
        concluidos_por_area = queryset_concluidos.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
        
        rejeitados_por_area = queryset_rejeitados.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
        
        em_processo_por_area = queryset_em_processo.values('centro_custo').annotate(
            total=Sum('valor_total'),
            count=Count('id')
        ).order_by('-total')
    
    # Formatar dados por área
    estatisticas_por_area = []
    todas_areas = set()
    
    # Coletar todas as áreas
    for item in concluidos_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    for item in rejeitados_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    for item in em_processo_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        todas_areas.add(centro)
    
    # Criar dicionários para busca rápida
    concluidos_dict = {}
    for item in concluidos_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        concluidos_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    rejeitados_dict = {}
    for item in rejeitados_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        rejeitados_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    em_processo_dict = {}
    for item in em_processo_por_area:
        centro = item.get('centro_custo') or item.get('solicitacao__centro_custo')
        em_processo_dict[centro] = {
            'total': float(item['total']),
            'count': item['count']
        }
    
    # Montar lista completa de estatísticas por área
    for centro in todas_areas:
        centro_label = centro_labels.get(centro, centro)
        concluido = concluidos_dict.get(centro, {'total': 0, 'count': 0})
        rejeitado = rejeitados_dict.get(centro, {'total': 0, 'count': 0})
        em_processo = em_processo_dict.get(centro, {'total': 0, 'count': 0})
        
        total_geral = concluido['total'] + rejeitado['total'] + em_processo['total']
        count_geral = concluido['count'] + rejeitado['count'] + em_processo['count']
        
        estatisticas_por_area.append({
            'centro': centro,
            'centro_label': centro_label,
            'concluido_total': concluido['total'],
            'concluido_count': concluido['count'],
            'rejeitado_total': rejeitado['total'],
            'rejeitado_count': rejeitado['count'],
            'em_processo_total': em_processo['total'],
            'em_processo_count': em_processo['count'],
            'total_geral': total_geral,
            'count_geral': count_geral,
        })
    
    # Ordenar por total geral (maior primeiro)
    estatisticas_por_area.sort(key=lambda x: x['total_geral'], reverse=True)
    
    # Dados para gráficos (JSON)
    areas_labels = [item['centro_label'] for item in estatisticas_por_area]
    areas_concluidos = [item['concluido_total'] for item in estatisticas_por_area]
    areas_rejeitados = [item['rejeitado_total'] for item in estatisticas_por_area]
    areas_em_processo = [item['em_processo_total'] for item in estatisticas_por_area]
    areas_concluidos_count = [item['concluido_count'] for item in estatisticas_por_area]
    areas_rejeitados_count = [item['rejeitado_count'] for item in estatisticas_por_area]
    
    # Dados para gráfico de linha (reembolsos por mês)
    meses_labels = [item['mes'] for item in reembolsos_por_mes_formatado]
    meses_concluidos = [item['valor_concluido'] for item in reembolsos_por_mes_formatado]
    meses_rejeitados = [item['valor_rejeitado'] for item in reembolsos_por_mes_formatado]
    meses_em_processo = [item['valor_em_processo'] for item in reembolsos_por_mes_formatado]
    
    # Dados para gráfico de pizza (gastos por tipo)
    tipos_labels_chart = [item['tipo'] for item in gastos_por_tipo_formatado]
    tipos_valores = [item['valor'] for item in gastos_por_tipo_formatado]
    
    # Dados para gráfico de Top Áreas por Tipo de Despesa
    # Agregar gastos por centro de custo e tipo de despesa
    gastos_por_area_tipo = ItemReembolso.objects.filter(
        filtros_itens_tipo
    ).values('solicitacao__centro_custo', 'tipo_despesa').annotate(
        total=Sum('valor')
    ).order_by('solicitacao__centro_custo', '-total')
    
    # Organizar dados por área
    areas_por_tipo = {}
    centros_custo_dict = dict(CENTROS_CUSTO)
    
    for item in gastos_por_area_tipo:
        centro_custo = item['solicitacao__centro_custo']
        tipo_despesa = item['tipo_despesa']
        total = float(item['total'])
        
        if centro_custo not in areas_por_tipo:
            areas_por_tipo[centro_custo] = {}
        
        tipo_label = tipos_labels.get(tipo_despesa, tipo_despesa)
        if tipo_label not in areas_por_tipo[centro_custo]:
            areas_por_tipo[centro_custo][tipo_label] = 0
        areas_por_tipo[centro_custo][tipo_label] += total
    
    # Preparar dados para o gráfico: top áreas e seus tipos de despesa
    areas_tipo_despesa_formatado = []
    for centro_custo, tipos in areas_por_tipo.items():
        centro_label = centros_custo_dict.get(centro_custo, centro_custo)
        total_area = sum(tipos.values())
        areas_tipo_despesa_formatado.append({
            'centro_custo': centro_custo,
            'centro_label': centro_label,
            'tipos': tipos,
            'total': total_area
        })
    
    # Ordenar por total e pegar top 10
    areas_tipo_despesa_formatado.sort(key=lambda x: x['total'], reverse=True)
    areas_tipo_despesa_formatado = areas_tipo_despesa_formatado[:10]
    
    # Calcular métricas de gestão (KPIs)
    total_geral_valor = total_concluido + total_em_processo + total_rejeitado
    total_geral_count = count_concluido + count_em_processo + count_rejeitado
    
    # Taxa de aprovação e rejeição
    taxa_aprovacao = (count_concluido / total_geral_count * 100) if total_geral_count > 0 else 0
    taxa_rejeicao = (count_rejeitado / total_geral_count * 100) if total_geral_count > 0 else 0
    taxa_em_processo = (count_em_processo / total_geral_count * 100) if total_geral_count > 0 else 0
    
    # Adicionar taxas e percentuais às estatísticas por área
    for area in estatisticas_por_area:
        total_area = area['count_geral']
        if total_area > 0:
            area['taxa_aprovacao'] = round((area['concluido_count'] / total_area * 100), 2)
            area['taxa_rejeicao'] = round((area['rejeitado_count'] / total_area * 100), 2)
            area['taxa_em_processo'] = round((area['em_processo_count'] / total_area * 100), 2)
        else:
            area['taxa_aprovacao'] = 0
            area['taxa_rejeicao'] = 0
            area['taxa_em_processo'] = 0
    
    # Rankings (apenas áreas com dados)
    area_mais_concluidos = None
    area_mais_rejeitados = None
    area_maior_taxa_rejeicao = None
    
    if estatisticas_por_area:
        areas_com_concluidos = [a for a in estatisticas_por_area if a['concluido_count'] > 0]
        areas_com_rejeitados = [a for a in estatisticas_por_area if a['rejeitado_count'] > 0]
        areas_com_taxa = [a for a in estatisticas_por_area if a['taxa_rejeicao'] > 0]
        
        if areas_com_concluidos:
            area_mais_concluidos = max(areas_com_concluidos, key=lambda x: x['concluido_count'])
        if areas_com_rejeitados:
            area_mais_rejeitados = max(areas_com_rejeitados, key=lambda x: x['rejeitado_count'])
        if areas_com_taxa:
            area_maior_taxa_rejeicao = max(areas_com_taxa, key=lambda x: x['taxa_rejeicao'])
    
    # Ordenar áreas por diferentes critérios para tabelas
    areas_ordenadas_concluidos = sorted(estatisticas_por_area, key=lambda x: x['concluido_count'], reverse=True)
    areas_ordenadas_rejeitados = sorted(estatisticas_por_area, key=lambda x: x['rejeitado_count'], reverse=True)
    areas_ordenadas_taxa_rejeicao = sorted(estatisticas_por_area, key=lambda x: x['taxa_rejeicao'], reverse=True)
    
    # Dados adicionais para gráficos avançados
    # Comparação de custos médios por centro
    custos_medios_por_centro = []
    for area in estatisticas_por_area:
        if area['count_geral'] > 0:
            custo_medio = area['total_geral'] / area['count_geral']
            custos_medios_por_centro.append({
                'centro': area['centro_label'],
                'custo_medio': float(custo_medio),
                'total': area['total_geral'],
                'count': area['count_geral']
            })
    
    # Ordenar por custo médio
    custos_medios_por_centro.sort(key=lambda x: x['custo_medio'], reverse=True)
    
    # Dados para gráfico de radar (performance por área)
    radar_labels = [item['centro_label'] for item in estatisticas_por_area[:10]]  # Top 10 áreas
    radar_data_concluidos = [item['taxa_aprovacao'] for item in estatisticas_por_area[:10]]
    radar_data_rejeitados = [item['taxa_rejeicao'] for item in estatisticas_por_area[:10]]
    
    # Dados para gráfico de barras empilhadas (status por centro)
    stacked_centros = [item['centro_label'] for item in estatisticas_por_area[:15]]  # Top 15
    stacked_concluidos = [item['concluido_total'] for item in estatisticas_por_area[:15]]
    stacked_em_processo = [item['em_processo_total'] for item in estatisticas_por_area[:15]]
    stacked_rejeitados = [item['rejeitado_total'] for item in estatisticas_por_area[:15]]
    
    # Dados para gráfico de diferença de custos entre centros
    diferenca_custos = []
    if len(custos_medios_por_centro) > 1:
        custo_max = max(custos_medios_por_centro, key=lambda x: x['custo_medio'])['custo_medio']
        for item in custos_medios_por_centro:
            diferenca = custo_max - item['custo_medio']
            diferenca_custos.append({
                'centro': item['centro'],
                'diferenca': float(diferenca),
                'custo_medio': item['custo_medio']
            })
    
    context = {
        'total_concluido': float(total_concluido),
        'total_em_processo': float(total_em_processo),
        'total_rejeitado': float(total_rejeitado),
        'count_concluido': count_concluido,
        'count_em_processo': count_em_processo,
        'count_rejeitado': count_rejeitado,
        'pagos_por_area': pagos_por_area_formatado,
        'gastos_por_tipo': gastos_por_tipo_formatado,
        'gastos_por_centro': gastos_por_centro_formatado,
        'reembolsos_por_mes': page_obj_mes,
        'page_obj_mes': page_obj_mes,
        'ultimos_aprovados': ultimos_aprovados_list,
        'ultimos_rejeitados': ultimos_rejeitados_list,
        # Filtros atuais
        'filtros': {
            'data_inicio': data_inicio,
            'data_fim': data_fim,
            'status': status_filtro,
            'centro_custo': centro_custo_filtro,
            'tipo_despesa': tipo_despesa_filtro,
            'id': id_filtro,
        },
        # Labels para exibição
        'status_label': status_labels.get(status_filtro, ''),
        'centro_label': centro_labels.get(centro_custo_filtro, ''),
        'tipo_label': tipo_labels.get(tipo_despesa_filtro, ''),
        # Badges de filtros ativos
        'active_filter_badges': active_filter_badges,
        # URLs de paginação
        'pagination_urls': pagination_urls,
        # Opções para os selects
        'centros_custo': CENTROS_CUSTO,
        'tipos_despesa': _tipos_despesa_choices(ativos_apenas=False),
        'status_choices': [
            ('', 'Todos'),
            ('concluido', 'Concluído'),
            ('em_processo', 'Em Processo'),
            (SolicitacaoReembolso.STATUS_REJEITADO, 'Rejeitado'),
            (SolicitacaoReembolso.STATUS_AGUARDANDO_PAGAMENTO, 'Aguardando Pagamento'),
            (SolicitacaoReembolso.STATUS_PAGO_AGUARDANDO_ASSINATURAS, 'Pago - Aguardando Assinaturas'),
        ],
        # Estatísticas por área
        'estatisticas_por_area': estatisticas_por_area,
        # Dados para gráficos (JSON)
        'areas_labels_json': json.dumps(areas_labels),
        'areas_concluidos_json': json.dumps(areas_concluidos),
        'areas_rejeitados_json': json.dumps(areas_rejeitados),
        'areas_em_processo_json': json.dumps(areas_em_processo),
        'areas_concluidos_count_json': json.dumps(areas_concluidos_count),
        'areas_rejeitados_count_json': json.dumps(areas_rejeitados_count),
        'meses_labels_json': json.dumps(meses_labels),
        'meses_concluidos_json': json.dumps(meses_concluidos),
        'meses_rejeitados_json': json.dumps(meses_rejeitados),
        'meses_em_processo_json': json.dumps(meses_em_processo),
        'tipos_labels_json': json.dumps(tipos_labels_chart),
        'tipos_valores_json': json.dumps(tipos_valores),
        # Dados para gráfico de Top Áreas por Tipo de Despesa
        'areas_tipo_despesa_json': json.dumps(areas_tipo_despesa_formatado),
        # Métricas de gestão (KPIs)
        'total_geral_valor': float(total_geral_valor),
        'total_geral_count': total_geral_count,
        'taxa_aprovacao': round(taxa_aprovacao, 2),
        'taxa_rejeicao': round(taxa_rejeicao, 2),
        'taxa_em_processo': round(taxa_em_processo, 2),
        # Rankings
        'area_mais_concluidos': area_mais_concluidos,
        'area_mais_rejeitados': area_mais_rejeitados,
        'area_maior_taxa_rejeicao': area_maior_taxa_rejeicao,
        # Áreas ordenadas para tabelas
        'areas_ordenadas_concluidos': areas_ordenadas_concluidos,
        'areas_ordenadas_rejeitados': areas_ordenadas_rejeitados,
        'areas_ordenadas_taxa_rejeicao': areas_ordenadas_taxa_rejeicao,
        # Áreas ordenadas em JSON para JavaScript
        'areas_ordenadas_concluidos_json': json.dumps(areas_ordenadas_concluidos),
        'areas_ordenadas_rejeitados_json': json.dumps(areas_ordenadas_rejeitados),
        'areas_ordenadas_taxa_rejeicao_json': json.dumps(areas_ordenadas_taxa_rejeicao),
        # Estatísticas por área para gráficos
        'estatisticas_por_area_json': json.dumps(estatisticas_por_area),
        # Dados para gráficos avançados
        'custos_medios_por_centro': custos_medios_por_centro,
        'diferenca_custos': diferenca_custos,
        'radar_labels_json': json.dumps(radar_labels),
        'radar_data_concluidos_json': json.dumps(radar_data_concluidos),
        'radar_data_rejeitados_json': json.dumps(radar_data_rejeitados),
        'stacked_centros_json': json.dumps(stacked_centros),
        'stacked_concluidos_json': json.dumps(stacked_concluidos),
        'stacked_em_processo_json': json.dumps(stacked_em_processo),
        'stacked_rejeitados_json': json.dumps(stacked_rejeitados),
        'custos_medios_labels_json': json.dumps([item['centro'] for item in custos_medios_por_centro]),
        'custos_medios_valores_json': json.dumps([item['custo_medio'] for item in custos_medios_por_centro]),
        'diferenca_custos_labels_json': json.dumps([item['centro'] for item in diferenca_custos]),
        'diferenca_custos_valores_json': json.dumps([item['diferenca'] for item in diferenca_custos]),
    }
    
    return render(request, "intra/dashboard_gestor.html", context)


@login_required
def dashboard_solicitacoes_json(request):
    """Retorna solicitações filtradas por status em JSON para o modal do dashboard."""
    if not _is_gestor(request.user):
        return JsonResponse({"error": "Acesso restrito a Gestores Administrativos."}, status=403)
    
    status_type = request.GET.get('status_type', 'total')  # total, concluidos, em_processo, rejeitados
    
    # Capturar filtros do GET (mesmos filtros do dashboard)
    data_inicio = request.GET.get('data_inicio', '')
    data_fim = request.GET.get('data_fim', '')
    centro_custo_filtro = request.GET.get('centro_custo', '')
    tipo_despesa_filtro = request.GET.get('tipo_despesa', '')
    id_filtro = request.GET.get('id', '').strip()
    
    # Construir filtros comuns
    filtros_comuns = Q()
    
    if id_filtro:
        try:
            id_valor = int(id_filtro)
            filtros_comuns &= Q(pk=id_valor)
        except ValueError:
            pass
    
    if data_inicio:
        try:
            data_inicio_obj = datetime.strptime(data_inicio, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__gte=data_inicio_obj)
        except ValueError:
            pass
    
    if data_fim:
        try:
            data_fim_obj = datetime.strptime(data_fim, '%Y-%m-%d').date()
            filtros_comuns &= Q(criado_em__date__lte=data_fim_obj)
        except ValueError:
            pass
    
    if centro_custo_filtro:
        filtros_comuns &= Q(centro_custo=centro_custo_filtro)
    
    # Aplicar filtro de tipo de despesa via itens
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
        solicitacoes_ids = ItemReembolso.objects.filter(filtros_itens).values_list('solicitacao_id', flat=True).distinct()
        filtros_comuns &= Q(pk__in=solicitacoes_ids)
    
    # Construir filtros específicos por status
    if status_type == 'concluidos':
        filtros = filtros_comuns & (
            Q(status=SolicitacaoReembolso.STATUS_CONCLUIDO) | Q(concluido=True)
        )
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-concluido_em', '-criado_em')
    elif status_type == 'em_processo':
        filtros = filtros_comuns & (
            (
                Q(status_gestor=SolicitacaoReembolso.STATUS_APROVADO, concluido=False) &
                ~Q(status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO)
            ) | Q(
                status=SolicitacaoReembolso.STATUS_PAGAMENTO_AGENDADO,
                pago=False,
                concluido=False
            )
        ) & _q_excluir_solicitacao_ja_concluida()
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-criado_em')
    elif status_type == 'rejeitados':
        filtros = filtros_comuns & Q(
            status_gestor_admin=SolicitacaoReembolso.STATUS_REJEITADO
        )
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros).order_by('-aprovado_em_gestor_admin', '-criado_em')
    else:  # total
        queryset = SolicitacaoReembolso.objects.select_related("user").prefetch_related(
            "user__perfil_solicitante"
        ).filter(filtros_comuns).order_by('-criado_em')
    
    # Paginação - 10 por página
    page_number = request.GET.get('page', 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    
    paginator = Paginator(queryset, 10)
    try:
        page_obj = paginator.get_page(page_number)
    except:
        page_obj = paginator.get_page(1)
    
    # Serializar dados
    solicitacoes = []
    for sol in page_obj:
        perfil = sol.user.perfil_solicitante if hasattr(sol.user, 'perfil_solicitante') else None
        nome_solicitante = perfil.nome_solicitante if perfil else sol.user.get_full_name() or sol.user.email
        
        # Converter datas para timezone local (como feito em outras views)
        criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
        concluido_em_brasilia = localtime(sol.concluido_em) if sol.concluido_em else None
        aprovado_em_gestor_admin_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        
        # Determinar data apropriada
        if status_type == 'concluidos':
            if concluido_em_brasilia:
                data_exibicao = concluido_em_brasilia.strftime("%d/%m/%Y %H:%M")
            elif criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        elif status_type == 'rejeitados':
            if aprovado_em_gestor_admin_brasilia:
                data_exibicao = aprovado_em_gestor_admin_brasilia.strftime("%d/%m/%Y %H:%M")
            elif criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        else:
            if criado_em_brasilia:
                data_exibicao = criado_em_brasilia.strftime("%d/%m/%Y %H:%M")
            else:
                data_exibicao = "—"
        
        # Determinar status descritivo
        status_descritivo = _get_status_descritivo(sol)
        
        solicitacoes.append({
            'pk': sol.pk,
            'nome_solicitante': nome_solicitante,
            'data_exibicao': data_exibicao,
            'centro_custo': sol.centro_custo or '-',
            'valor_total': float(sol.valor_total),
            'status_descritivo': status_descritivo,
        })
    
    return JsonResponse({
        'solicitacoes': solicitacoes,
        'total': paginator.count,
        'page': page_obj.number,
        'num_pages': paginator.num_pages,
        'has_previous': page_obj.has_previous(),
        'has_next': page_obj.has_next(),
        'previous_page_number': page_obj.previous_page_number() if page_obj.has_previous() else None,
        'next_page_number': page_obj.next_page_number() if page_obj.has_next() else None,
    })
