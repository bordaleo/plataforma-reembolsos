"""Carga por planilha, para o financeiro: baixar o modelo, conferir e gravar."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render

from .. import carga, convites, segundo_plano
from ..emails import _enviar_email_nova_solicitacao_gestor
from ..models import RegraUsuario
from ..permissao import tem_papel
from .convites import pedir_e_enviar

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
User = get_user_model()
MAIS_ERROS = 100


def _so_financeiro(view):
    @login_required
    def protegida(request):
        if not tem_papel(request.user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO):
            raise PermissionDenied("Acesso restrito ao financeiro.")
        return view(request)

    return protegida


@_so_financeiro
def modelo(request):
    return HttpResponse(carga.modelo(), content_type=XLSX, headers={
        "Content-Disposition": 'attachment; filename="modelo-de-cadastros.xlsx"'
    })


def _quantos(numero, um, varios):
    return f"{numero} {um if numero == 1 else varios}"


def _avisar_gestores(request, esperavam):
    for sol, email in esperavam:
        _enviar_email_nova_solicitacao_gestor(sol, request, email)


def _gravar(request):
    plano, esperavam = carga.gravar(*carga.abrir_selo(request.POST["conferida"], request.user), request.user)
    if not plano.tem_novo:
        messages.info(request, "Tudo desta planilha já estava cadastrado. Nada foi repetido.")
        return
    antigas = convites.da_carga(plano)
    if esperavam:
        segundo_plano.depois(_avisar_gestores, request, esperavam)
    partes = [
        _quantos(len(plano.pessoas), "pessoa", "pessoas"), _quantos(len(plano.programas), "programa", "programas"),
        _quantos(len(plano.codigos), "código", "códigos"),
    ]
    texto = f"Cadastrados: {', '.join(partes)}."
    if plano.viram_gestor:
        texto += f" {_quantos(len(plano.viram_gestor), 'pessoa que já tinha conta virou gestora', 'pessoas que já tinham conta viraram gestoras')}."
    if "convidar" in request.POST and not settings.DEMO:
        novas = User.objects.filter(email__in=[email for _, email, _ in plano.pessoas])
        texto += f" {pedir_e_enviar(request, [*novas, *antigas])[1]}"
    messages.success(request, texto.strip())
    if plano.passam:
        messages.warning(request, " ".join(plano.passam))


@_so_financeiro
def carregar(request):
    contexto = {"limite": carga.MAIS_LINHAS, "gestores": carga.MAIS_GESTORES}
    if request.method == "POST":
        try:
            if "conferida" in request.POST:
                _gravar(request)
                return redirect("intra:carga")
            if not request.FILES.get("planilha"):
                raise carga.NaoDa("Escolha a planilha.")
            dados, erros, avisos = carga.ler(request.FILES["planilha"])
            plano = carga.conferir(dados, erros, avisos)
            if plano.tem_novo and not plano.erros:
                contexto["conferida"] = carga.selar(dados, plano, request.user)
        except carga.NaoDa as erro:
            messages.error(request, str(erro))
            return redirect("intra:carga")
        contexto |= {"plano": plano, "erros": plano.erros[:MAIS_ERROS], "arquivo": request.FILES["planilha"].name}
        if "conferida" in contexto and not settings.DEMO:
            contexto["convites"] = len(plano.pessoas) + convites.da_carga(plano).count()
    return render(request, "intra/carga.html", contexto)
