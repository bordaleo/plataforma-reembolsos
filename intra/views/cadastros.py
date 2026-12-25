"""Cadastros de pessoas, para o financeiro, e busca de gestores."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, InvalidPage, Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localtime

from .. import consultas, privacidade
from ..comum import _is_gestor
from ..forms import AdminAlterarSenhaForm, AdminEditarAcessoForm, EditarPagamentoForm
from ..models import ConsultaDados, PedidoExclusao, PerfilSolicitante, RegraUsuario, SolicitacaoReembolso
from ..permissao import pode_mudar_entrada
from ..situacao import _get_status_descritivo

User = get_user_model()


@login_required
def buscar_gestores_json(request):
    """Retorna lista de gestores para autocomplete."""
    query = request.GET.get("q", "").strip()
    
    # Busca usuários com papel de Gestor (aprovador do primeiro nível).
    gestores_query = User.objects.filter(
        regras_usuario__role=RegraUsuario.ROLE_GESTOR
    )
    
    if len(query) >= 2:
        # Filtra por nome ou email se houver query
        gestores_query = gestores_query.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(email__icontains=query)
        )
    
    gestores = gestores_query.distinct()[:20]  # Aumentado para 20 quando vazio
    
    resultados = []
    for gestor in gestores:
        # Montar nome completo
        partes_nome = []
        if gestor.first_name:
            partes_nome.append(gestor.first_name.strip())
        if gestor.last_name:
            partes_nome.append(gestor.last_name.strip())
        nome_completo = " ".join(partes_nome).strip()
        
        # Se não tiver nome, usar email
        if not nome_completo:
            nome_completo = gestor.email
        
        resultados.append({
            "id": gestor.id,
            "nome": nome_completo,
            "email": gestor.email,
            "display": f"{nome_completo} ({gestor.email})"
        })
    
    return JsonResponse({"gestores": resultados})


@login_required
def gestao_cadastros(request):
    """Lista todos os cadastros para o gestor administrativo gerenciar."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    q = (request.GET.get("q") or "").strip()
    tipo = (request.GET.get("tipo") or "").strip()

    usuarios = (
        User.objects.select_related("perfil_solicitante")
        .prefetch_related("regras_usuario")
        .exclude(is_active=False, username__startswith=privacidade.SEM_CONTA)
        .order_by("email")
    )

    if q:
        usuarios = usuarios.filter(
            Q(email__icontains=q)
            | Q(perfil_solicitante__nome_solicitante__icontains=q)
            | Q(perfil_solicitante__cnpj__icontains=q)
        )

    if tipo == "PJ":
        usuarios = usuarios.filter(perfil_solicitante__tipo_pessoa="PJ")
    elif tipo == "PF":
        usuarios = usuarios.filter(
            Q(perfil_solicitante__tipo_pessoa="PF")
            | Q(perfil_solicitante__tipo_pessoa="")
            | Q(perfil_solicitante__isnull=True)
        )

    page_number = request.GET.get("page", 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1

    paginator = Paginator(usuarios, 20)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)

    return render(request, "intra/gestao_cadastros.html", {
        "page_obj": page_obj,
        "q": q,
        "tipo": tipo,
        "total": paginator.count,
        "exclusoes": PedidoExclusao.objects.filter(situacao=PedidoExclusao.ABERTO)
        .select_related("user__perfil_solicitante").order_by("criado_em"),
    })


@login_required
def gestao_cadastro_editar(request, user_id):
    """Permite ao gestor administrativo editar o perfil completo de um usuário."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    usuario = get_object_or_404(User, pk=user_id)
    if privacidade.foi_excluida(usuario):
        messages.error(request, "Os dados desta pessoa foram excluídos.")
        return redirect("intra:gestao_cadastros")
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=usuario)

    # Cadastros antigos sem tipo são tratados como Pessoa Física
    if not (perfil.tipo_pessoa or "").strip():
        perfil.tipo_pessoa = "PF"
        perfil.save(update_fields=["tipo_pessoa"])

    muda_entrada = pode_mudar_entrada(request.user, usuario)

    # Alterar senha (admin)
    if request.method == "POST" and "alterar_senha" in request.POST:
        if not muda_entrada:
            messages.error(request, "A senha desta conta só muda no painel de administração.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        senha_form = AdminAlterarSenhaForm(user=usuario, data=request.POST)
        if senha_form.is_valid():
            usuario.set_password(senha_form.cleaned_data["nova_senha"])
            usuario.save()
            messages.success(request, "Senha alterada com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in senha_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        senha_form = AdminAlterarSenhaForm(user=usuario)

    # Editar dados de acesso (e-mail, tipo, nome/CNPJ)
    if request.method == "POST" and "editar_acesso" in request.POST:
        acesso_form = AdminEditarAcessoForm(request.POST, instance=perfil, usuario=usuario, muda_email=muda_entrada)
        if acesso_form.is_valid():
            acesso_form.save()
            messages.success(request, "Dados de acesso atualizados com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in acesso_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        acesso_form = AdminEditarAcessoForm(instance=perfil, usuario=usuario, muda_email=muda_entrada)

    # Editar pagamento
    if request.method == "POST" and "editar_pagamento" in request.POST:
        form = EditarPagamentoForm(request.POST, instance=perfil)
        if form.is_valid():
            form.save()
            messages.success(request, "Dados de pagamento atualizados com sucesso.")
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        form = EditarPagamentoForm(instance=perfil)

    # Solicitações do usuário (em processo, rejeitadas, concluídas)
    solicitacoes = list(
        SolicitacaoReembolso.objects.filter(user=usuario)
        .prefetch_related("itens")
        .order_by("-criado_em")
    )
    solicitacoes_em_processo = []
    solicitacoes_rejeitadas = []
    solicitacoes_concluidas = []

    for sol in solicitacoes:
        sol.criado_em_brasilia = localtime(sol.criado_em)
        sol.status_descritivo = _get_status_descritivo(sol)
        status = sol.status_descritivo
        if status in ("rejeitado_gestor", "rejeitado_gestor_admin"):
            solicitacoes_rejeitadas.append(sol)
        elif status == "concluido":
            solicitacoes_concluidas.append(sol)
        elif status != "rascunho":
            solicitacoes_em_processo.append(sol)

    if consultas.tem_dados(PerfilSolicitante.objects.get(pk=perfil.pk)):
        consultas.registrar(request.user, usuario, ConsultaDados.CADASTRO)

    return render(request, "intra/gestao_cadastro_editar.html", {
        "usuario": usuario,
        "muda_entrada": muda_entrada,
        "perfil": perfil,
        "acesso_form": acesso_form,
        "form": form,
        "senha_form": senha_form,
        "exclusao": usuario.pedidos_exclusao.filter(situacao=PedidoExclusao.ABERTO).first(),
        "impedimentos": privacidade.impedimentos(usuario, request.user),
        "resumo": privacidade.resumo(usuario),
        "consultas": consultas.de(usuario, todas=request.GET.get("consultas") == "todas"),
        "total_consultas": usuario.consultas_recebidas.count(),
        "solicitacoes_em_processo": solicitacoes_em_processo,
        "solicitacoes_rejeitadas": solicitacoes_rejeitadas,
        "solicitacoes_concluidas": solicitacoes_concluidas,
    })
