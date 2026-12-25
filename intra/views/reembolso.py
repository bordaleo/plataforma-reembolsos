"""Criar, editar e excluir pedidos."""
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from .. import assinaturas, consultas, empresa, gestores, privacidade
from ..comum import _is_gestor, _safe_next_url
from ..emails import (
    _moeda,
    _enviar_email_nova_solicitacao_gestor,
    _enviar_email_nova_solicitacao_gestor_admin,
)
from ..formulario import (
    _anexos_atuais,
    _aplicar_dados_pagamento_solicitacao,
    _build_contexto_formulario_reembolso,
    _capturar_dados_pagamento_post,
    _dados_recusados,
    _erros_do_pedido,
    _erros_dos_valores,
    _manter_valor_sem_mudanca,
    _parse_itens_reembolso_post,
    _pode_editar_solicitacao_reembolso,
    _salvar_itens_reembolso,
    MAIOR_VALOR,
    ZERO,
)
from ..models import ConsultaDados, HistoricoReembolso, SolicitacaoReembolso
from ..situacao import _aplicar_status_admin, _get_status_descritivo, STATUS_ADMIN_LABELS


def _ler_formulario(request, rascunho=False):
    """Centro de custo, itens, valor total e dados de pagamento enviados."""
    itens, valor_total = _parse_itens_reembolso_post(request, rascunho=rascunho)
    return (
        request.POST.get("centro_custo", "").strip(),
        itens,
        valor_total,
        _capturar_dados_pagamento_post(request),
    )


def _mostrar_erros(request, erros, centro_custo, dados_pagamento, **contexto):
    """Volta ao formulário com os avisos e o que a pessoa tinha preenchido."""
    for erro in erros:
        messages.error(request, erro)
    dados_post = {
        "centro_custo": centro_custo,
        **dados_pagamento,
        "status_descritivo": request.POST.get("status_descritivo") or request.POST.get("status_admin", ""),
    }
    return render(request, "intra/reembolso.html", _build_contexto_formulario_reembolso(
        request, dados_post=dados_post, **contexto
    ))


def _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos):
    sol.centro_custo = centro_custo
    sol.cod_despesa = ""  # o código fica em cada item
    sol.valor_total = valor_total
    _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
    sol.save()
    _salvar_itens_reembolso(sol, itens, request, anexos_existentes=anexos)


def _tem_anexo_novo(request):
    return any(campo.startswith("anexo_") for campo in request.FILES)


# --- Edição pelo financeiro ---


def _alteracoes_do_financeiro(sol, request, centro_custo, itens, valor_total, dados_pagamento):
    """O que mudou, em texto, para o histórico."""
    def de_para(nome, antes, depois):
        return f"{nome}: '{antes or '—'}' → '{depois or '—'}'"

    alteracoes = []
    if sol.centro_custo != centro_custo:
        alteracoes.append(f"Centro de custo: '{sol.centro_custo}' → '{centro_custo}'")
    if sol.valor_total != valor_total:
        alteracoes.append(f"Valor total: R$ {sol.valor_total:.2f} → R$ {valor_total:.2f}")
    if (sol.nome_gestor or "") != dados_pagamento["nome_gestor"]:
        alteracoes.append(de_para("Gestor", sol.nome_gestor, dados_pagamento["nome_gestor"]))
    if (sol.forma_pagamento or "") != dados_pagamento["forma_pagamento"]:
        alteracoes.append(de_para("Forma de pagamento", sol.forma_pagamento, dados_pagamento["forma_pagamento"]))
    if sol.itens.count() != len(itens):
        alteracoes.append(f"Quantidade de itens: {sol.itens.count()} → {len(itens)}")
    if _tem_anexo_novo(request):
        alteracoes.append("Anexo(s) atualizado(s)")
    return alteracoes


@login_required
@ensure_csrf_cookie
def reembolso_admin_editar(request, pk):
    """Permite ao gestor administrativo modificar qualquer campo da solicitação."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)

    sol = get_object_or_404(SolicitacaoReembolso.objects.prefetch_related("itens"), pk=pk)
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        messages.error(request, "Não é possível modificar um rascunho pelo painel administrativo.")
        return redirect("intra:aprovar_reembolsos")

    next_url = _safe_next_url(
        request.POST.get("next") or request.GET.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )
    contexto = {"solicitacao_editar": sol, "eh_edicao_admin": True, "next_url": next_url}
    if request.method != "POST":
        consultas.registrar_pedido(request.user, sol, ConsultaDados.EDICAO)
        return render(request, "intra/reembolso.html", _build_contexto_formulario_reembolso(request, **contexto))

    centro_custo, itens, _, dados_pagamento = _ler_formulario(request)
    valor_total = _manter_valor_sem_mudanca(request, itens, sol)
    nome_gestor = dados_pagamento["nome_gestor"]
    anexos = _anexos_atuais(sol)
    erros = _erros_do_pedido(
        request, centro_custo, itens, dados_pagamento, sol.user, anexos,
        gestor_ja_aceito=nome_gestor == (sol.nome_gestor or ""),
    )
    if erros:
        consultas.registrar_pedido(request.user, sol, ConsultaDados.EDICAO)
        return _mostrar_erros(request, erros, centro_custo, dados_pagamento, **contexto)

    retrato_antes = assinaturas.retrato(sol)
    alteracoes = _alteracoes_do_financeiro(sol, request, centro_custo, itens, valor_total, dados_pagamento)
    status_atual = _get_status_descritivo(sol)
    status_alvo = "" if empresa.bloqueia_proprio_pedido(request.user, sol) else (request.POST.get("status_admin") or request.POST.get("status_descritivo") or "").strip()

    with transaction.atomic():
        if status_alvo in STATUS_ADMIN_LABELS and status_alvo != status_atual:
            _aplicar_status_admin(sol, status_alvo, request.user)
            alteracoes.append(
                f"Status: '{STATUS_ADMIN_LABELS.get(status_atual, status_atual)}' → '{STATUS_ADMIN_LABELS[status_alvo]}'"
            )
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
        if status_alvo in STATUS_ADMIN_LABELS:
            sol.refresh_from_db()
            if _get_status_descritivo(sol) != status_alvo:
                _aplicar_status_admin(sol, status_alvo, request.user)
                sol.save()
        descricao = "Solicitação modificada pelo gestor administrativo."
        if alteracoes:
            descricao += " Alterações: " + "; ".join(alteracoes)
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao="Modificada pelo gestor administrativo",
            descricao=descricao,
            usuario=request.user,
        )

    assinaturas.substituir_se_mudou(sol, retrato_antes, request)
    aviso_gestor = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE and nome_gestor:
        if not gestores.pode_aprovar(nome_gestor):
            gestores.pedir_confirmacao(request, sol)
            aviso_gestor = f" Falta confirmar {nome_gestor} em Gestores para o pedido seguir."
    messages.success(request, f"Solicitação #{sol.pk} modificada com sucesso.{aviso_gestor}")
    return redirect(next_url)


@login_required
def reembolso_admin_excluir(request, pk):
    """Exclui permanentemente uma solicitação (apenas gestor administrativo)."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return HttpResponse("Método não permitido.", status=405)

    sol = get_object_or_404(SolicitacaoReembolso, pk=pk)
    next_url = _safe_next_url(
        request.POST.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )
    sol_pk = sol.pk
    solicitante = sol.user.email if sol.user_id else "—"
    with transaction.atomic():
        privacidade.apagar_pedido(sol)
    messages.success(
        request,
        f"Solicitação #{sol_pk} ({solicitante}) excluída com sucesso.",
    )
    return redirect(next_url)


# --- Pedido de quem gastou ---


def _alteracoes_do_reenvio(sol, centro_custo, itens, valor_total, dados_pagamento):
    """O que mudou num pedido rejeitado, em texto, para o histórico."""
    nome_gestor, forma = dados_pagamento["nome_gestor"], dados_pagamento["forma_pagamento"]
    alteracoes = []
    if sol.centro_custo != centro_custo:
        alteracoes.append(f"Centro de custo alterado de '{sol.centro_custo}' para '{centro_custo}'")
    if sol.valor_total != valor_total:
        alteracoes.append(f"Valor total alterado de R$ {sol.valor_total:.2f} para R$ {valor_total:.2f}")
    if (sol.nome_gestor or "") != nome_gestor:
        alteracoes.append(f"Nome do gestor alterado de '{sol.nome_gestor or '—'}' para '{nome_gestor or '—'}'")
    if (sol.forma_pagamento or "") != forma:
        alteracoes.append(f"Forma de pagamento alterada de '{sol.forma_pagamento or '—'}' para '{forma or '—'}'")
    antes, depois = sol.itens.count(), len(itens)
    if antes != depois:
        alteracoes.append(f"Número de itens alterado de {antes} para {depois}")
        acao = "adicionado" if depois > antes else "removido"
        alteracoes.append(f"Item(ns) {acao}(s): {abs(depois - antes)}")
    return alteracoes


def _itens_iguais(sol, itens):
    def resumo(tipo, codigo, data, descricao, valor):
        return tipo, codigo, data, descricao or "", valor

    antes = [resumo(i.tipo_despesa, i.cod_despesa, i.data_despesa, i.descricao, i.valor) for i in sol.itens.all()]
    depois = [
        resumo(i["tipo_despesa"], i["cod_despesa"], i["data_despesa"], i["descricao"], i["valor"]) for i in itens
    ]
    return antes == depois


def _reabrir(sol):
    """Volta o pedido para a fila. Se quem rejeitou foi o financeiro, a aprovação do gestor continua valendo."""
    so_financeiro = _volta_ao_financeiro(sol)
    sol.status = sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
    if so_financeiro:
        sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
    else:
        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
        sol.aprovado_por_gestor = None
        sol.aprovado_em_gestor = None
    sol.motivo_rejeicao_gestor = sol.motivo_rejeicao_gestor_admin = ""
    sol.aprovado_por_gestor_admin = None
    sol.aprovado_em_gestor_admin = None
    sol.pago = sol.concluido = False
    sol.pago_em = sol.concluido_em = None
    sol.envelope_id_docusign = sol.status_docusign = ""
    sol.criado_em = timezone.now()


def _volta_ao_financeiro(sol):
    return sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO


def _motivo_da_rejeicao(sol):
    if sol.motivo_rejeicao_gestor:
        return f" Motivo da rejeição pelo gestor: {sol.motivo_rejeicao_gestor.rstrip('.')}."
    if sol.motivo_rejeicao_gestor_admin:
        return f" Motivo da rejeição pelo gestor administrativo: {sol.motivo_rejeicao_gestor_admin.rstrip('.')}."
    return ""


def _avisar_quem_decide(request, sol, volta_ao_financeiro):
    """Avisa o próximo a decidir. Devolve um complemento para a mensagem da tela."""
    if volta_ao_financeiro:
        _enviar_email_nova_solicitacao_gestor_admin(sol, request)
    elif sol.nome_gestor and not gestores.pode_aprovar(sol.nome_gestor):
        gestores.pedir_confirmacao(request, sol)
        return (
            f" {sol.nome_gestor} ainda não é gestor na plataforma: o financeiro foi "
            "avisado e o pedido segue assim que ele confirmar."
        )
    elif sol.nome_gestor:
        _enviar_email_nova_solicitacao_gestor(sol, request, sol.nome_gestor)
    return ""


def _salvar_rascunho(request, sol):
    centro_custo, itens, valor_total, dados_pagamento = _ler_formulario(request, rascunho=True)
    erros = _erros_dos_valores(itens)
    if valor_total > MAIOR_VALOR:
        valor_total = ZERO  # não cabe no banco; a conta é refeita no envio
    recusados = _dados_recusados(dados_pagamento)
    dados_pagamento.update(dict.fromkeys(recusados, ""))
    anexos = _anexos_atuais(sol) if sol else {}
    sol = sol or SolicitacaoReembolso(user=request.user)
    sol.status = sol.status_gestor = sol.status_gestor_admin = SolicitacaoReembolso.STATUS_RASCUNHO
    with transaction.atomic():
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
    for erro in erros:
        messages.warning(request, f"{erro} No rascunho ficou zero.")
    for erro in recusados.values():
        messages.warning(request, f"{erro} No rascunho ficou vazio.")
    messages.success(
        request,
        f"Rascunho #{sol.pk} salvo! Você pode continuar depois em Meus Reembolsos, clicando em Continuar.",
    )
    return redirect("intra:meus_reembolsos")


def _enviar_pedido(request, editado):
    """Envia um pedido novo, um rascunho ou um pedido rejeitado que foi corrigido."""
    eh_rascunho = bool(editado) and editado.status == SolicitacaoReembolso.STATUS_RASCUNHO
    reenvio = bool(editado) and not eh_rascunho
    volta_ao_financeiro = reenvio and _volta_ao_financeiro(editado)
    centro_custo, itens, valor_total, dados_pagamento = _ler_formulario(request)
    anexos = _anexos_atuais(editado) if editado else {}

    erros = _erros_do_pedido(
        request, centro_custo, itens, dados_pagamento, request.user, anexos,
        gestor_ja_aceito=volta_ao_financeiro,
    )
    limite = empresa.atual().limite_por_pedido
    if limite is not None and valor_total > limite:
        erros.append(f"O pedido passa do limite de {_moeda(limite)}.")
    if erros:
        return _mostrar_erros(
            request, erros, centro_custo, dados_pagamento, solicitacao_editar=editado, eh_rascunho=eh_rascunho
        )

    historico = ""
    if reenvio:
        alteracoes = _alteracoes_do_reenvio(editado, centro_custo, itens, valor_total, dados_pagamento)
        if not alteracoes and _itens_iguais(editado, itens) and not _tem_anexo_novo(request):
            messages.warning(
                request, "Nenhuma alteração detectada. Faça alguma mudança antes de reenviar a solicitação."
            )
            return redirect(f"{reverse('intra:reembolso')}?editar={editado.pk}")
        historico = "Solicitação editada e reenviada após rejeição." + _motivo_da_rejeicao(editado)
        if alteracoes:
            historico += " Alterações realizadas: " + "; ".join(alteracoes)

    sol = editado or SolicitacaoReembolso(user=request.user)
    with transaction.atomic():
        if editado:
            _reabrir(sol)
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
        if historico:
            HistoricoReembolso.objects.create(
                solicitacao=sol, acao="Solicitação editada", descricao=historico, usuario=request.user
            )

    aviso = _avisar_quem_decide(request, sol, volta_ao_financeiro)
    acao = "editada e reenviada" if reenvio else "enviada"
    messages.success(
        request, f"Solicitação de reembolso {acao} com sucesso! ID da solicitação: #{sol.pk}.{aviso}"
    )
    return redirect("intra:meus_reembolsos" if editado else "intra:reembolso")


@login_required
def reembolso(request):
    """Formulário de reembolso: pedido novo, rascunho ou pedido rejeitado."""
    editado = None
    editar_id = request.GET.get("editar", "").strip() or request.POST.get("editar_id", "").strip()
    if editar_id:
        editado = SolicitacaoReembolso.objects.filter(
            pk=int(editar_id) if editar_id.isdecimal() else None, user=request.user
        ).first()
        erro = ""
        if not editado:
            erro = "Solicitação não encontrada."
        elif not _pode_editar_solicitacao_reembolso(editado):
            erro = "Esta solicitação não pode ser editada."
        if erro:
            messages.error(request, erro)
            return redirect("intra:meus_reembolsos")

    if request.method == "POST":
        if request.POST.get("acao") == "rascunho":
            return _salvar_rascunho(request, editado)
        return _enviar_pedido(request, editado)

    return render(request, "intra/reembolso.html", _build_contexto_formulario_reembolso(
        request,
        solicitacao_editar=editado,
        eh_rascunho=bool(editado) and editado.status == SolicitacaoReembolso.STATUS_RASCUNHO,
    ))
