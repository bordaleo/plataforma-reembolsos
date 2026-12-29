"""Cadastros de pessoas, para o financeiro."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, InvalidPage, Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.timezone import localtime

from .. import cadastro, consultas, convites, gestores, privacidade, segundo_fator, tentativas
from ..comum import _is_gestor
from ..emails import _enviar_email_nova_solicitacao_gestor, avisar_troca
from ..forms import AdminAlterarSenhaForm, AdminEditarAcessoForm, EditarPagamentoForm
from ..models import (
    ConsultaDados,
    MudancaAcesso,
    PedidoExclusao,
    PerfilSolicitante,
    SolicitacaoReembolso,
)
from ..permissao import pode_mudar_entrada
from ..pessoas import EXCLUIDA
from ..situacao import _get_status_descritivo

User = get_user_model()
EXCLUIDOS = "Os dados desta pessoa foram excluídos."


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
        .exclude(EXCLUIDA)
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
        "teto_em": tentativas.teto_cheio_em(),
        "convidaveis": set(convites.pode_convidar().filter(pk__in=[u.pk for u in page_obj]).values_list("pk", flat=True)),
        "sem_convite": 0 if settings.DEMO else convites.faltam().count(),
        "convites_na_fila": 0 if settings.DEMO else convites.na_fila().count(),
        "convites_por_dia": convites.POR_DIA,
        "exclusoes": PedidoExclusao.objects.filter(situacao=PedidoExclusao.ABERTO, user__isnull=False)
        .select_related("user__perfil_solicitante").order_by("criado_em"),
    })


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


def _opcoes_do_acesso(quem, pessoa):
    return {
        "usuario": pessoa,
        "muda_email": pode_mudar_entrada(quem, pessoa),
        "pede_senha": pessoa.pk == quem.pk,
    }


def _trocar_senha(request, user_id):
    """Devolve o formulário se houver erro, ou None quando já respondeu com um aviso."""
    with transaction.atomic():
        pessoa, _ = cadastro.travar(user_id, request.user)
        if not _ainda_financeiro(request):
            return None
        if pessoa and pessoa.pk == request.user.pk:
            messages.error(request, "Troque a sua própria senha em Meu perfil.")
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
        MudancaAcesso.objects.create(pessoa=pessoa, quem=request.user, o_que=MudancaAcesso.SENHA)
    aviso = _aviso_enviado(avisar_troca(request.user, pessoa.email, MudancaAcesso.SENHA))
    if not pessoa.is_active:
        aviso += " A conta está desativada: a pessoa só entra depois que o administrador reativar."
    messages.success(request, "Senha alterada com sucesso." + aviso)
    return None


def _editar_acesso(request, user_id):
    """E-mail, tipo, nome e CNPJ. Devolve o mesmo que `_trocar_senha`."""
    antes = User.objects.values_list("email", flat=True).filter(pk=user_id).first() or ""
    esperavam = []
    with transaction.atomic():
        if gestores.normalizar(request.POST.get("email")) != gestores.normalizar(antes):
            gestores.travar(antes, request.POST.get("email"), pedidos=True)
        pessoa, perfil = cadastro.travar(user_id, request.user)
        if not _ainda_financeiro(request):
            return None
        if not pessoa:
            messages.error(request, EXCLUIDOS)
            return None
        if pessoa.email != antes:
            messages.error(request, "O e-mail desta conta mudou agora, e nada foi salvo. Confira e tente de novo.")
            return None
        form = AdminEditarAcessoForm(request.POST, instance=perfil, **_opcoes_do_acesso(request.user, pessoa))
        if not form.is_valid():
            return form
        form.save()
        mudou = pessoa.email.lower() != antes.lower()
        if mudou:
            MudancaAcesso.objects.create(pessoa=pessoa, quem=request.user, o_que=MudancaAcesso.EMAIL)
            esperavam = gestores.trocar_email(pessoa, antes)
        convite_morto = mudou and convites.esquecer(pessoa)
    for sol in esperavam:
        _enviar_email_nova_solicitacao_gestor(sol, request, pessoa.email)
    aviso = _aviso_enviado(avisar_troca(request.user, antes, MudancaAcesso.EMAIL, pessoa.email)) if mudou else ""
    if mudou and (falta := gestores.aviso_dos_proprios(pessoa)):
        aviso += f" {falta}"
    if convite_morto:
        aviso += " O convite mandado ao e-mail antigo não vale mais: convide de novo."
    messages.success(request, "Dados de acesso atualizados com sucesso." + aviso)
    return None


def _editar_pagamento(request, user_id):
    """PIX ou conta. O valor não vai para o registro nem para o e-mail. Devolve o mesmo que `_trocar_senha`."""
    with transaction.atomic():
        pessoa, perfil = cadastro.travar(user_id, request.user)
        if not _ainda_financeiro(request):
            return None
        if not pessoa:
            messages.error(request, EXCLUIDOS)
            return None
        form, mudou = cadastro.salvar_pagamento(perfil, request.POST)
        if not form.is_valid():
            return form
        de_outra = mudou and pessoa.pk != request.user.pk
        if de_outra:
            MudancaAcesso.objects.create(pessoa=pessoa, quem=request.user, o_que=MudancaAcesso.PAGAMENTO)
    aviso = _aviso_enviado(avisar_troca(request.user, pessoa.email, MudancaAcesso.PAGAMENTO)) if de_outra else ""
    messages.success(request, "Dados de pagamento atualizados com sucesso." + aviso)
    return None


def _tirar_celular(request, user_id):
    """A pessoa perdeu o celular e os códigos de reserva. Entra só com a senha até cadastrar outro."""
    with transaction.atomic():
        pessoa, _ = cadastro.travar(user_id, request.user)
        if not _ainda_financeiro(request):
            return
        if not pessoa or pessoa.pk == request.user.pk or not pode_mudar_entrada(request.user, pessoa):
            messages.error(request, "O código do celular desta conta não pode ser desligado por aqui.")
            return
        if not segundo_fator.tirar(pessoa, request.user):
            messages.info(request, "O código do celular desta conta já estava desligado.")
            return
    aviso = _aviso_enviado(avisar_troca(request.user, pessoa.email, MudancaAcesso.CELULAR_TIRADO))
    messages.success(request, "Código do celular desligado." + aviso)


def _de_volta(user_id):
    if User.objects.filter(pk=user_id).exists():
        return redirect("intra:gestao_cadastro_editar", user_id=user_id)
    return redirect("intra:gestao_cadastros")  # a exclusão terminou neste instante


@login_required
def gestao_cadastro_editar(request, user_id):
    """Permite ao gestor administrativo editar o perfil completo de um usuário."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    usuario = get_object_or_404(User, pk=user_id)
    if privacidade.foi_excluida(usuario):
        messages.error(request, EXCLUIDOS)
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
            return _de_volta(usuario.pk)
        for field_errors in senha_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        senha_form = AdminAlterarSenhaForm(user=usuario)

    if request.method == "POST" and "tirar_celular" in request.POST:
        _tirar_celular(request, usuario.pk)
        return _de_volta(usuario.pk)

    # Editar dados de acesso (e-mail, tipo, nome/CNPJ)
    if request.method == "POST" and "editar_acesso" in request.POST:
        try:
            acesso_form = _editar_acesso(request, usuario.pk)
        except IntegrityError:  # outra conta recebeu o mesmo e-mail neste instante
            messages.error(request, "Já existe um usuário com este e-mail.")
            acesso_form = None
        if acesso_form is None:
            return _de_volta(usuario.pk)
        perfil.refresh_from_db()  # fora do formulário, a tela mostra o que está gravado
        for field_errors in acesso_form.errors.values():
            for error in field_errors:
                messages.error(request, error)
    else:
        acesso_form = AdminEditarAcessoForm(instance=perfil, **_opcoes_do_acesso(request.user, usuario))

    # Editar pagamento
    if request.method == "POST" and "editar_pagamento" in request.POST:
        form = _editar_pagamento(request, usuario.pk)
        if form is None:
            return _de_volta(usuario.pk)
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
        "propria": usuario.pk == request.user.pk,
        "pode_convidar": not settings.DEMO and convites.pode_convidar().filter(pk=usuario.pk).exists(),
        "celular": segundo_fator.do_usuario(usuario),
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
        "pedidos_excluidos": usuario.pedidos_excluidos.all(),
        "total_consultas": usuario.consultas_recebidas.count(),
        "solicitacoes_em_processo": solicitacoes_em_processo,
        "solicitacoes_rejeitadas": solicitacoes_rejeitadas,
        "solicitacoes_concluidas": solicitacoes_concluidas,
    })
