import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import gestores
from .models import GestorAutorizado, RegraUsuario
from .permissao import tem_papel


def _so_financeiro(view):
    @login_required
    def protegida(request):
        if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
            return HttpResponse("Acesso restrito ao financeiro.", status=403)
        return view(request)

    return protegida


@_so_financeiro
def gestores_view(request):
    """Lista de gestores: confirmar indicações, autorizar e-mails e remover."""
    linhas = gestores.listar()
    return render(
        request,
        "intra/gestores.html",
        {
            "pendentes": [r for r in linhas if r.situacao == GestorAutorizado.PENDENTE],
            "autorizados": [r for r in linhas if r.situacao == GestorAutorizado.AUTORIZADO],
            "recusados": [r for r in linhas if r.situacao == GestorAutorizado.RECUSADO],
        },
    )


def _autorizar_e_avisar(request, email):
    from .views import _enviar_email_nova_solicitacao_gestor

    for sol in gestores.autorizar(email, request.user):
        _enviar_email_nova_solicitacao_gestor(sol, request, email)


@_so_financeiro
@require_POST
def gestores_adicionar(request):
    """Autoriza um ou vários e-mails, separados por espaço, vírgula ou linha."""
    novos, invalidos, financeiro = [], [], []
    for email in re.split(r"[\s,;]+", request.POST.get("emails", "").lower()):
        email = email.strip("<>")
        if not email or email in novos:
            continue
        try:
            validate_email(email)
        except ValidationError:
            invalidos.append(email)
            continue
        if gestores.eh_so_financeiro(email):
            financeiro.append(email)
            continue
        _autorizar_e_avisar(request, email)
        novos.append(email)
    partes = []
    if novos:
        partes.append(f"{len(novos)} e-mail(s) autorizado(s) como gestor.")
    if invalidos:
        partes.append("Não reconheci como e-mail: " + ", ".join(invalidos[:10]) + ".")
    if financeiro:
        partes.append(
            "Já são do financeiro e fazem a segunda aprovação: " + ", ".join(financeiro) + "."
        )
    # A janela de avisos mostra uma mensagem só, por isso vai tudo junto.
    if invalidos or financeiro or not novos:
        messages.error(request, " ".join(partes) or "Informe ao menos um e-mail.")
    else:
        messages.success(request, " ".join(partes))
    return redirect("intra:gestores")


@_so_financeiro
@require_POST
def gestores_decidir(request):
    """Confirma, recusa ou remove um gestor."""
    email = gestores.normalizar(request.POST.get("email"))
    acao = request.POST.get("acao")
    if email not in {r.email for r in gestores.listar()}:
        messages.error(request, "Este e-mail não está na lista.")
    elif acao == "autorizar":
        _autorizar_e_avisar(request, email)
        messages.success(request, f"{email} agora é gestor.")
    elif acao == "recusar":
        devolvidos = gestores.recusar(email, request.user)
        gestores.avisar_devolucao(request, devolvidos)
        texto = f"{email} não é gestor."
        if devolvidos:
            texto += f" {len(devolvidos)} pedido(s) voltaram para quem fez, para indicar outra pessoa."
        messages.success(request, texto)
    else:
        messages.error(request, "Ação inválida.")
    return redirect("intra:gestores")
