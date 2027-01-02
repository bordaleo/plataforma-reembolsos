import re

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, validate_email
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .. import gestores
from ..emails import avisar_os_que_esperam
from ..forms import EmailQueRecebe
from ..models import GestorAutorizado, RegraUsuario
from ..permissao import tem_papel


def _so_financeiro(view):
    @login_required
    def protegida(request):
        if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
            raise PermissionDenied("Acesso restrito ao financeiro.")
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
    """Devolve por que não autorizou, ou vazio."""
    try:
        esperavam = gestores.autorizar(email, request.user)
    except gestores.NaoPodeAutorizar as erro:
        return str(erro)
    avisar_os_que_esperam(esperavam, request, email)
    return ""


@_so_financeiro
@require_POST
def gestores_adicionar(request):
    """Autoriza um ou vários e-mails, separados por espaço, vírgula ou linha."""
    novos, invalidos, recusados = [], [], []
    for email in re.split(r"[\s,;]+", request.POST.get("emails", "").lower()):
        email = EmailQueRecebe().to_python(email).strip("<>")
        if not email or email in novos:
            continue
        try:
            validate_email(email)
            MaxLengthValidator(GestorAutorizado._meta.get_field("email").max_length)(email)
        except ValidationError:
            invalidos.append(email)
            continue
        erro = _autorizar_e_avisar(request, email)
        if erro:
            recusados.append(erro)
        else:
            novos.append(email)
    partes = []
    if novos:
        partes.append(f"{len(novos)} e-mail(s) autorizado(s) como gestor.")
    if invalidos:
        partes.append("Não reconheci como e-mail: " + ", ".join(email[:80] for email in invalidos[:10]) + ".")
    partes += list(dict.fromkeys(recusados))
    # A janela de avisos mostra uma mensagem só, por isso vai tudo junto.
    if invalidos or recusados or not novos:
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
        if erro := _autorizar_e_avisar(request, email):
            messages.error(request, erro)
        else:
            messages.success(request, f"{email} agora é gestor.")
    elif acao == "recusar":
        try:
            devolvidos = gestores.recusar(email, request.user)
        except gestores.NaoPodeAutorizar as erro:
            messages.error(request, str(erro))
            return redirect("intra:gestores")
        gestores.avisar_devolucao(request, devolvidos)
        texto = f"{email} não é gestor."
        if devolvidos:
            texto += f" {len(devolvidos)} pedido(s) voltaram para quem fez, para indicar outra pessoa."
        messages.success(request, texto)
    else:
        messages.error(request, "Ação inválida.")
    return redirect("intra:gestores")
