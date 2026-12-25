"""Cadastros de pessoas, para o financeiro, e busca de gestores."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, InvalidPage, Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localtime

from .. import consultas, privacidade
from ..comum import _is_gestor
from ..emails import avisar_acesso_trocado
from ..forms import AdminAlterarSenhaForm, AdminEditarAcessoForm, EditarPagamentoForm
from ..models import (
    ConsultaDados,
    MudancaAcesso,
    PedidoExclusao,
    PerfilSolicitante,
    RegraUsuario,
    SolicitacaoReembolso,
)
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


def _travar_conta(user_id):
    """A conta como está agora, parada até o fim da transação. None se já foi excluída."""
    pessoa = get_object_or_404(User.objects.select_for_update(), pk=user_id)
    return None if privacidade.foi_excluida(pessoa) else pessoa


def _ainda_financeiro(request):
    """Quem pediu a troca pode ter perdido o papel enquanto esperava a trava."""
    quem = User.objects.filter(pk=request.user.pk, is_active=True).first()
    if quem and _is_gestor(quem):
        return True
    messages.error(request, "Acesso restrito ao gestor administrativo.")
    return False


def _aviso_enviado(enviado):
    if settings.DEMO:
        return " Na demonstração, o aviso por e-mail não é enviado."
    return " A pessoa foi avisada por e-mail." if enviado else " O aviso por e-mail não saiu: conte à pessoa."


def _trocar_senha(request, user_id):
    """Devolve o formulário se houver erro, ou None quando já respondeu com um aviso."""
    with transaction.atomic():
        pessoa = _travar_conta(user_id)
        if not _ainda_financeiro(request):
            return None
        if not pessoa or not pode_mudar_entrada(request.user, pessoa):
            messages.error(request, "A senha desta conta não pode ser trocada por aqui.")
            return None
        form = AdminAlterarSenhaForm(user=pessoa, data=request.POST)
        if not form.is_valid():
            return form
        pessoa.set_password(form.cleaned_data["nova_senha"])
        # Só a senha: o resto da conta pode ter mudado no painel.
        pessoa.save(update_fields=["password"])
        de_outra = pessoa.pk != request.user.pk
        if de_outra:
            MudancaAcesso.objects.create(pessoa=pessoa, quem=request.user, o_que=MudancaAcesso.SENHA)
    aviso = _aviso_enviado(avisar_acesso_trocado(request.user, pessoa.email)) if de_outra else ""
    messages.success(request, "Senha alterada com sucesso." + aviso)
    return None


def _editar_acesso(request, user_id, perfil):
    """E-mail, tipo, nome e CNPJ. Devolve o mesmo que `_trocar_senha`."""
    with transaction.atomic():
        pessoa = _travar_conta(user_id)
        if not _ainda_financeiro(request):
            return None
        if not pessoa:
            messages.error(request, "Os dados desta pessoa foram excluídos.")
            return None
        antes = pessoa.email
        form = AdminEditarAcessoForm(
            request.POST, instance=perfil, usuario=pessoa, muda_email=pode_mudar_entrada(request.user, pessoa)
        )
        if not form.is_valid():
            return form
        form.save()
        de_outra = pessoa.pk != request.user.pk and pessoa.email.lower() != antes.lower()
        if de_outra:
            MudancaAcesso.objects.create(pessoa=pessoa, quem=request.user, o_que=MudancaAcesso.EMAIL)
    aviso = _aviso_enviado(avisar_acesso_trocado(request.user, antes, pessoa.email)) if de_outra else ""
    messages.success(request, "Dados de acesso atualizados com sucesso." + aviso)
    return None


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
        senha_form = _trocar_senha(request, usuario.pk)
        if senha_form is None:
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        for field_errors in senha_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        senha_form = AdminAlterarSenhaForm(user=usuario)

    # Editar dados de acesso (e-mail, tipo, nome/CNPJ)
    if request.method == "POST" and "editar_acesso" in request.POST:
        try:
            acesso_form = _editar_acesso(request, usuario.pk, perfil)
        except IntegrityError:  # outra conta recebeu o mesmo e-mail neste instante
            messages.error(request, "Já existe um usuário com este e-mail.")
            acesso_form = None
        if acesso_form is None:
            return redirect("intra:gestao_cadastro_editar", user_id=usuario.pk)
        perfil.refresh_from_db()  # fora do formulário, a tela mostra o que está gravado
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
        perfil.refresh_from_db()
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

    mudancas = usuario.mudancas_de_acesso.select_related("quem__perfil_solicitante")
    total_mudancas = mudancas.count()
    if request.GET.get("trocas") != "todas":
        mudancas = mudancas[:consultas.ULTIMAS]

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
        "mudancas": mudancas,
        "total_mudancas": total_mudancas,
        "total_consultas": usuario.consultas_recebidas.count(),
        "solicitacoes_em_processo": solicitacoes_em_processo,
        "solicitacoes_rejeitadas": solicitacoes_rejeitadas,
        "solicitacoes_concluidas": solicitacoes_concluidas,
    })
