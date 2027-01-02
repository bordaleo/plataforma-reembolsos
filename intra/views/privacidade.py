"""Aviso de privacidade, dados da própria pessoa e exclusão pelo financeiro."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .. import consultas, privacidade
from ..comum import _is_gestor
from ..emails import avisar_exclusao_pedida, avisar_exclusao_respondida
from ..models import ConsultaDados, PedidoExclusao, SolicitacaoReembolso
from ..tentativas import erro_na_senha
from ..textos import ate, numero

User = get_user_model()


def aviso(request):
    return render(request, "intra/privacidade.html", {
        "contato": settings.PRIVACIDADE_CONTATO,
        "anos": settings.PRAZO_GUARDA_ANOS,
        "dias_das_copias": settings.COPIA_DIAS if settings.COPIA_CHAVES_SECRETAS and settings.COPIA_DESTINO else None,
        "docusign": settings.ASSINATURA_PROVEDOR == "docusign",
    })


@login_required
def meus_dados(request):
    pedidos = PedidoExclusao.objects.filter(user=request.user)
    return render(request, "intra/meus_dados.html", {
        "exclusao": pedidos.filter(situacao=PedidoExclusao.ABERTO).first(),
        "recusada": pedidos.filter(situacao=PedidoExclusao.RECUSADO).first(),
        "total_pedidos": SolicitacaoReembolso.objects.filter(user=request.user).count(),
        "resumo": privacidade.resumo(request.user),
    })


def _baixar(user):
    resposta = FileResponse(privacidade.copia(user), as_attachment=True, filename="meus-dados.zip")
    resposta["Cache-Control"] = "private, no-store"
    return resposta


@login_required
@require_POST
def baixar(request):
    return _baixar(request.user)


@login_required
@require_POST
def pedir_exclusao(request):
    erro = erro_na_senha(request.user, request.POST.get("senha"))
    if erro:
        messages.error(request, erro)
        return redirect("intra:meus_dados")
    _, novo = privacidade.pedir_exclusao(request.user)
    if novo:
        avisar_exclusao_pedida(request, request.user)
    messages.success(request, "Pedido enviado ao financeiro. Você recebe a resposta por e-mail.")
    return redirect("intra:meus_dados")


@login_required
@require_POST
def cancelar_exclusao(request):
    cancelados, _ = PedidoExclusao.objects.filter(user=request.user, situacao=PedidoExclusao.ABERTO).delete()
    if cancelados:
        messages.success(request, "Pedido de exclusão cancelado. Sua conta continua igual.")
    else:
        messages.error(request, "Não há pedido de exclusão em aberto.")
    return redirect("intra:meus_dados")


@login_required
@require_POST
def cadastro_dados(request, user_id):
    """O financeiro baixa, exclui ou recusa a exclusão dos dados de uma pessoa."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito ao financeiro.")
    pessoa = get_object_or_404(User, pk=user_id)
    if privacidade.foi_excluida(pessoa):
        messages.error(request, "Esta pessoa já foi excluída.")
        return redirect("intra:gestao_cadastros")
    acao, volta = request.POST.get("acao"), reverse("intra:gestao_cadastro_editar", args=[user_id])
    if acao == "baixar":
        resposta = _baixar(pessoa)
        consultas.registrar(request.user, pessoa, ConsultaDados.COPIA)
        return resposta
    if acao == "recusar":
        motivo = ate(500, request.POST.get("motivo"))
        if not motivo:
            messages.error(request, "Escreva o motivo, para a pessoa entender a resposta.")
        elif privacidade.recusar_exclusao(pessoa, request.user, motivo):
            avisar_exclusao_respondida(request, pessoa.email, motivo=motivo)
            messages.success(request, "Pedido recusado. Nada foi apagado.")
        else:
            messages.error(request, "Não há pedido de exclusão em aberto.")
        return redirect(volta)
    if acao != "excluir":
        messages.error(request, "Ação inválida.")
        return redirect(volta)
    erro = erro_na_senha(request.user, request.POST.get("senha"))
    if erro:
        messages.error(request, erro)
        return redirect(volta)
    email = pessoa.email
    try:
        feito = privacidade.excluir(pessoa, request.user, pedido=numero(request.POST.get("pedido")))
    except privacidade.NaoPodeExcluir as e:
        messages.error(request, str(e))
        existe = type(pessoa).objects.filter(pk=pessoa.pk).exists()
        return redirect(volta if existe else "intra:gestao_cadastros")
    avisar_exclusao_respondida(request, email, guardados=feito["guarda"], decididos=feito["decidiu"])
    texto = "Dados pessoais excluídos."
    if feito["guarda"]:
        texto += f" {feito['guarda']} pedido(s) que estão ou já estiveram pagos continuam guardados."
    if feito["docusign"]:
        texto += f" {feito['docusign']} documento(s) têm cópia no DocuSign: exclua lá também, se for o caso."
    messages.success(request, texto)
    return redirect("intra:gestao_cadastros")
