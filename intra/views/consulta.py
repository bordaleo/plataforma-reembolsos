"""Consulta de um pedido: detalhe, comprovantes e PDF."""
import logging

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.timezone import localtime
from django.views.decorators.clickjacking import xframe_options_sameorigin

from .. import assinaturas
from ..catalogo import _tipos_despesa_labels
from ..comum import _is_gestor
from ..docusign_integration import baixar_pdf_assinado
from ..models import CentroCusto, PerfilSolicitante, SolicitacaoReembolso
from ..pdf_reembolso import gerar_pdf
from ..pedido_assinatura import _get_status_assinatura_docusign
from ..permissao import pode_ver_solicitacao
from ..situacao import _formatar_acao_historico, _get_status_descritivo
from .anexos import url_do_anexo

logger = logging.getLogger(__name__)


@login_required
@xframe_options_sameorigin
def reembolso_pdf(request, pk):
    """Gera PDF da solicitação de reembolso (solicitante, gestor ou gestor administrativo).
    Se houver envelope_id do DocuSign, retorna o PDF assinado."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ver_solicitacao(request.user, sol):
        return HttpResponse("Não autorizado.", status=403)
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return HttpResponse("Rascunhos não possuem PDF.", status=404)
    
    # Assinatura no sistema: sempre o documento guardado, com o comprovante
    documento = None if sol.envelope_id_docusign else assinaturas.documento_atual(sol)
    if documento:
        try:
            pdf_bytes = assinaturas.pdf_final(sol, documento)
        except assinaturas.ErroAssinatura as e:
            return HttpResponse(str(e), status=503)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="reembolso_{sol.pk}.pdf"'
        return response

    # Se houver envelope_id do DocuSign, tentar baixar o PDF assinado
    if sol.envelope_id_docusign:
        try:
            pdf_bytes = baixar_pdf_assinado(sol.envelope_id_docusign)
            nome_arquivo = f"reembolso_{sol.pk}_{sol.criado_em.strftime('%Y%m%d')}_assinado.pdf"
            response = HttpResponse(pdf_bytes, content_type="application/pdf")
            response["Content-Disposition"] = f'inline; filename="{nome_arquivo}"'
            return response
        except Exception as e:
            logger.warning(f"Erro ao baixar PDF assinado do DocuSign: {e}. Retornando PDF original.")
            # Se falhar, continua com o PDF original
    
    # PDF original (sem assinatura ou se falhou ao baixar do DocuSign)
    pdf_bytes = gerar_pdf(sol)
    nome_arquivo = f"reembolso_{sol.pk}_{sol.criado_em.strftime('%Y%m%d')}.pdf"
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = f'inline; filename="{nome_arquivo}"'
    return response


@login_required
def reembolso_detalhe_gestor_json(request, pk):
    """Retorna dados completos da solicitação de reembolso em JSON (para gestor visualizar)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ver_solicitacao(request.user, sol):
        return JsonResponse({"error": "Você não tem acesso a esta solicitação."}, status=403)
    is_gestor_admin = _is_gestor(request.user)
    tipos_labels = _tipos_despesa_labels()
    criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
    
    # Coletar códigos de despesa dos itens com descrições
    codigos_despesa = []
    codigos_despesa_com_descricao = []
    for item in sol.itens.all():
        if item.cod_despesa and item.cod_despesa not in codigos_despesa:
            codigos_despesa.append(item.cod_despesa)
            # Buscar descrição do código
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    codigos_despesa_com_descricao.append(f"{item.cod_despesa} - {centro_custo.DESCRICAO}")
                else:
                    codigos_despesa_com_descricao.append(item.cod_despesa)
            except:
                codigos_despesa_com_descricao.append(item.cod_despesa)
    
    itens = []
    for item in sol.itens.all():
        # Buscar descrição do código no orçamento
        cod_despesa_com_descricao = item.cod_despesa or ""
        if item.cod_despesa:
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    cod_despesa_com_descricao = f"{item.cod_despesa} - {centro_custo.DESCRICAO}"
            except:
                pass
        
        # Buscar anexo do item
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = url_do_anexo(item)
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        itens.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "valor": float(item.valor),
            "cod_despesa": item.cod_despesa or "",
            "cod_despesa_com_descricao": cod_despesa_com_descricao,
            "data_despesa": item.data_despesa.strftime("%d/%m/%Y") if item.data_despesa else "",
            "anexo_url": anexo_url,
            "anexo_nome": anexo_nome,
        })
    
    # Manter anexos separados para compatibilidade (mas agora cada item já tem seu anexo)
    anexos = []
    for item in sol.itens.all():
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = url_do_anexo(item)
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        anexos.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "url": anexo_url,
            "nome": anexo_nome,
        })
    
    # Buscar dados do perfil do solicitante
    perfil = None
    try:
        perfil = PerfilSolicitante.objects.get(user=sol.user)
    except PerfilSolicitante.DoesNotExist:
        pass
    
    dados_solicitante = {}
    if perfil:
        dados_solicitante = {
            "nome": perfil.nome_solicitante or "",
            "email": sol.user.email or "",
            "banco": perfil.banco or "",
            "agencia": perfil.agencia or "",
            "conta_tipo": perfil.get_conta_tipo_display() if perfil.conta_tipo else "",
            "conta_numero": perfil.conta_numero or "",
            "chave_pix": perfil.chave_pix or "",
        }
    else:
        dados_solicitante = {
            "nome": "",
            "email": sol.user.email or "",
            "banco": "",
            "agencia": "",
            "conta_tipo": "",
            "conta_numero": "",
            "chave_pix": "",
        }
    
    # Informações de aprovação/rejeição do gestor
    aprovacao_gestor_info = {}
    if sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
        aprovado_por_nome = ""
        aprovado_por_email = ""
        if sol.aprovado_por_gestor:
            aprovado_por_email = sol.aprovado_por_gestor.email or ""
            try:
                perfil_aprovador = PerfilSolicitante.objects.get(user=sol.aprovado_por_gestor)
                aprovado_por_nome = perfil_aprovador.nome_solicitante or ""
            except PerfilSolicitante.DoesNotExist:
                pass
        
        aprovado_em_brasilia = localtime(sol.aprovado_em_gestor) if sol.aprovado_em_gestor else None
        
        aprovacao_gestor_info = {
            "aprovado_por_nome": aprovado_por_nome,
            "aprovado_por_email": aprovado_por_email,
            "aprovado_em": aprovado_em_brasilia.strftime("%d/%m/%Y %H:%M") if aprovado_em_brasilia else "",
            "motivo_rejeicao": sol.motivo_rejeicao_gestor if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO else "",
        }
    
    # Informações de aprovação/rejeição do gestor administrativo
    aprovacao_gestor_admin_info = {}
    if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
        aprovado_por_nome = ""
        aprovado_por_email = ""
        if sol.aprovado_por_gestor_admin:
            aprovado_por_email = sol.aprovado_por_gestor_admin.email or ""
            try:
                perfil_aprovador = PerfilSolicitante.objects.get(user=sol.aprovado_por_gestor_admin)
                aprovado_por_nome = perfil_aprovador.nome_solicitante or ""
            except PerfilSolicitante.DoesNotExist:
                pass
        
        aprovado_em_brasilia = localtime(sol.aprovado_em_gestor_admin) if sol.aprovado_em_gestor_admin else None
        
        aprovacao_gestor_admin_info = {
            "aprovado_por_nome": aprovado_por_nome,
            "aprovado_por_email": aprovado_por_email,
            "aprovado_em": aprovado_em_brasilia.strftime("%d/%m/%Y %H:%M") if aprovado_em_brasilia else "",
            "motivo_rejeicao": sol.motivo_rejeicao_gestor_admin if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO else "",
        }
    
    # Para compatibilidade, manter aprovacao_info com base no status final
    aprovacao_info = {}
    if sol.status != SolicitacaoReembolso.STATUS_PENDENTE:
        if sol.status_gestor_admin != SolicitacaoReembolso.STATUS_PENDENTE:
            aprovacao_info = aprovacao_gestor_admin_info
        elif sol.status_gestor != SolicitacaoReembolso.STATUS_PENDENTE:
            aprovacao_info = aprovacao_gestor_info
    
    # Consultar status DocuSign primeiro se aprovado pelo gestor administrativo (para atualizar status)
    status_docusign_info = None
    if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
        status_docusign_info = _get_status_assinatura_docusign(sol)
        # Atualizar status_docusign no objeto se foi atualizado
        if status_docusign_info:
            sol.status_docusign = status_docusign_info.get('status', sol.status_docusign)
    
    # Calcular status descritivo (agora com status DocuSign atualizado)
    status_descritivo = _get_status_descritivo(sol)
    
    # Determinar motivo de rejeição (se houver)
    motivo_rejeicao = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor or ""
    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor_admin or ""
    
    # Buscar histórico de alterações
    historico = []
    for hist in sol.historico.all():
        historico.append({
            "acao": _formatar_acao_historico(hist.acao),
            "descricao": hist.descricao,
            "usuario": hist.usuario.get_full_name() if hist.usuario and hist.usuario.get_full_name() else (hist.usuario.email if hist.usuario else "Sistema"),
            "data": localtime(hist.criado_em).strftime("%d/%m/%Y %H:%M") if hist.criado_em else ""
        })
    
    return JsonResponse({
        "pk": sol.pk,
        "centro_custo": sol.centro_custo or "",
        "cod_despesa": list(set(codigos_despesa)) if codigos_despesa else [],  # Lista única de códigos
        "cod_despesa_com_descricao": codigos_despesa_com_descricao,  # Códigos com descrição
        "valor_total": float(sol.valor_total),
        "criado_em": criado_em_brasilia.strftime("%d/%m/%Y %H:%M") if criado_em_brasilia else "",
        "status": sol.status,
        "status_gestor": sol.status_gestor,
        "status_gestor_admin": sol.status_gestor_admin,
        "status_descritivo": status_descritivo,
        "status_docusign": status_docusign_info,
        "motivo_rejeicao": motivo_rejeicao,
        "itens": itens,
        "anexos": anexos,
        "solicitante": dados_solicitante,
        "aprovacao": aprovacao_info,
        "aprovacao_gestor": aprovacao_gestor_info,
        "aprovacao_gestor_admin": aprovacao_gestor_admin_info,
        "forma_pagamento": sol.forma_pagamento or "",
        "pix_chave": sol.pix_chave or "",
        "pix_banco": sol.pix_banco or "",
        "pix_cpf": sol.pix_cpf or "",
        "transf_banco": sol.transf_banco or "",
        "transf_agencia": sol.transf_agencia or "",
        "transf_conta_tipo": sol.transf_conta_tipo or "",
        "transf_conta_numero": sol.transf_conta_numero or "",
        "transf_cpf": sol.transf_cpf or "",
        "nome_gestor": sol.nome_gestor or "",  # Nome do gestor indicado na solicitação
        "data_pagamento_programada": sol.data_pagamento_programada.strftime("%d/%m/%Y") if (sol.data_pagamento_programada and is_gestor_admin) else None,  # Data programada para pagamento (apenas para gestor admin)
        "historico": historico,
        "is_gestor_admin": is_gestor_admin,  # Flag para identificar se é gestor administrativo
    })


@login_required
def reembolso_anexos_json(request, pk):
    """Retorna anexos da solicitação de reembolso em JSON (para gestor visualizar)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if not pode_ver_solicitacao(request.user, sol):
        return JsonResponse({"error": "Você não tem acesso a esta solicitação."}, status=403)
    tipos_labels = _tipos_despesa_labels()
    anexos = []
    for item in sol.itens.all():
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = url_do_anexo(item)
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        anexos.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "url": anexo_url,
            "nome": anexo_nome,
        })
    return JsonResponse({"anexos": anexos})


@login_required
def reembolso_detalhe_json(request, pk):
    """Retorna dados da solicitação de reembolso em JSON (para popup de visualização)."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    if sol.user_id != request.user.id:
        return JsonResponse({"error": "Não autorizado."}, status=403)
    tipos_labels = _tipos_despesa_labels()
    itens = []
    for item in sol.itens.all():
        # Buscar descrição do código no orçamento
        cod_despesa_com_descricao = item.cod_despesa or ""
        if item.cod_despesa:
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    cod_despesa_com_descricao = f"{item.cod_despesa} - {centro_custo.DESCRICAO}"
            except:
                pass
        
        # Buscar anexo do item
        anexo_url = None
        anexo_nome = None
        if item.anexo:
            anexo_url = url_do_anexo(item)
            anexo_nome = item.anexo.name.split('/')[-1] if item.anexo.name else None
        
        itens.append({
            "tipo_despesa": tipos_labels.get(item.tipo_despesa, item.tipo_despesa),
            "descricao": item.descricao or "",
            "valor": float(item.valor),
            "km": float(item.km) if item.km is not None else None,
            "cod_despesa": item.cod_despesa or "",
            "cod_despesa_com_descricao": cod_despesa_com_descricao,
            "data_despesa": item.data_despesa.strftime("%d/%m/%Y") if item.data_despesa else "",
            "anexo_url": anexo_url,
            "anexo_nome": anexo_nome,
        })
    # Coletar códigos de despesa únicos dos itens com descrições
    codigos_despesa = []
    codigos_despesa_com_descricao = []
    for item in sol.itens.all():
        if item.cod_despesa and item.cod_despesa not in codigos_despesa:
            codigos_despesa.append(item.cod_despesa)
            # Buscar descrição do código
            try:
                centro_custo = CentroCusto.objects.filter(CODIGO=item.cod_despesa).first()
                if centro_custo and centro_custo.DESCRICAO:
                    codigos_despesa_com_descricao.append(f"{item.cod_despesa} - {centro_custo.DESCRICAO}")
                else:
                    codigos_despesa_com_descricao.append(item.cod_despesa)
            except:
                codigos_despesa_com_descricao.append(item.cod_despesa)
    criado_em_brasilia = localtime(sol.criado_em) if sol.criado_em else None
    
    # Consultar status DocuSign primeiro se aprovado pelo gestor administrativo (para atualizar status)
    status_docusign_info = None
    if sol.status_gestor_admin == SolicitacaoReembolso.STATUS_APROVADO:
        status_docusign_info = _get_status_assinatura_docusign(sol)
        # Atualizar status_docusign no objeto se foi atualizado
        if status_docusign_info:
            sol.status_docusign = status_docusign_info.get('status', sol.status_docusign)
    
    # Calcular status descritivo (agora com status DocuSign atualizado)
    status_descritivo = _get_status_descritivo(sol)
    
    # Determinar motivo de rejeição (se houver)
    motivo_rejeicao = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor or ""
    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
        motivo_rejeicao = sol.motivo_rejeicao_gestor_admin or ""
    
    # Buscar histórico de alterações
    historico = []
    for hist in sol.historico.all():
        historico.append({
            "acao": _formatar_acao_historico(hist.acao),
            "descricao": hist.descricao,
            "usuario": hist.usuario.get_full_name() if hist.usuario and hist.usuario.get_full_name() else (hist.usuario.email if hist.usuario else "Sistema"),
            "data": localtime(hist.criado_em).strftime("%d/%m/%Y %H:%M") if hist.criado_em else ""
        })
    
    return JsonResponse({
        "pk": sol.pk,
        "centro_custo": sol.centro_custo,
        "cod_despesa": ', '.join(codigos_despesa_com_descricao) if codigos_despesa_com_descricao else '—',
        "valor_total": float(sol.valor_total),
        "criado_em": criado_em_brasilia.strftime("%d/%m/%Y %H:%M") if criado_em_brasilia else "",
        "status": sol.status,
        "status_descritivo": status_descritivo,
        "status_docusign": status_docusign_info,
        "motivo_rejeicao": motivo_rejeicao,
        "itens": itens,
        "forma_pagamento": sol.forma_pagamento or "",
        "pix_chave": sol.pix_chave or "",
        "pix_banco": sol.pix_banco or "",
        "pix_cpf": sol.pix_cpf or "",
        "transf_banco": sol.transf_banco or "",
        "transf_agencia": sol.transf_agencia or "",
        "transf_conta_tipo": sol.transf_conta_tipo or "",
        "transf_conta_numero": sol.transf_conta_numero or "",
        "transf_cpf": sol.transf_cpf or "",
        "nome_gestor": sol.nome_gestor or "",  # Nome do gestor indicado na solicitação
        "historico": historico,
    })
