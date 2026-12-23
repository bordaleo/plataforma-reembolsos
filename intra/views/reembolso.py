"""Criar, editar e excluir pedidos."""
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from .. import assinaturas, gestores
from ..catalogo import _programas_formulario, _tipos_despesa_choices, _tipos_despesa_flags
from ..comum import _is_gestor, _safe_next_url
from ..emails import (
    _enviar_email_nova_solicitacao_gestor,
    _enviar_email_nova_solicitacao_gestor_admin,
)
from ..formulario import (
    _aplicar_dados_pagamento_solicitacao,
    _build_contexto_formulario_reembolso,
    _capturar_dados_pagamento_post,
    _item_tem_anexo_obrigatorio,
    _parse_itens_reembolso_post,
    _pode_editar_solicitacao_reembolso,
    _salvar_itens_reembolso,
)
from ..models import (
    CentroCusto,
    HistoricoReembolso,
    ItemReembolso,
    PerfilSolicitante,
    SolicitacaoReembolso,
)
from ..situacao import _aplicar_status_admin, _get_status_descritivo, STATUS_ADMIN_LABELS


@login_required
@ensure_csrf_cookie
def reembolso_admin_editar(request, pk):
    """Permite ao gestor administrativo modificar qualquer campo da solicitação."""
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)

    sol = get_object_or_404(
        SolicitacaoReembolso.objects.prefetch_related("itens"),
        pk=pk,
    )
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        messages.error(request, "Não é possível modificar um rascunho pelo painel administrativo.")
        return redirect("intra:aprovar_reembolsos")

    next_url = _safe_next_url(
        request.POST.get("next") or request.GET.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )

    if request.method == "POST":
        centro_custo = request.POST.get("centro_custo", "").strip()
        itens_dados, valor_total = _parse_itens_reembolso_post(request, rascunho=False)
        dados_pagamento = _capturar_dados_pagamento_post(request)
        nome_gestor = dados_pagamento.get("nome_gestor") or ""

        erro_validacao = False
        if not centro_custo:
            messages.error(request, "Informe o centro de custo.")
            erro_validacao = True
        if not itens_dados:
            messages.error(request, "Informe ao menos um item de despesa.")
            erro_validacao = True
        if nome_gestor:
            try:
                validate_email(nome_gestor)
            except ValidationError:
                messages.error(request, "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a).")
                erro_validacao = True
            if nome_gestor.lower() == (sol.user.email or "").strip().lower():
                messages.error(request, "O Gestor(a)/Aprovador(a) não pode ser quem fez o pedido.")
                erro_validacao = True
            elif nome_gestor != (sol.nome_gestor or "") and gestores.motivo_para_nao_indicar(nome_gestor):
                messages.error(request, gestores.motivo_para_nao_indicar(nome_gestor))
                erro_validacao = True

        import re

        def validar_cpf_cnpj(valor):
            if not valor:
                return True
            numeros = re.sub(r"\D", "", valor)
            return len(numeros) == 11 or len(numeros) == 14

        forma_pagamento = dados_pagamento.get("forma_pagamento") or ""
        if forma_pagamento == "PIX" and dados_pagamento.get("pix_cpf"):
            if not validar_cpf_cnpj(dados_pagamento["pix_cpf"]):
                messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                erro_validacao = True
        if forma_pagamento == "TRANSFERENCIA" and dados_pagamento.get("transf_cpf"):
            if not validar_cpf_cnpj(dados_pagamento["transf_cpf"]):
                messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                erro_validacao = True

        for item in itens_dados:
            if not (item.get("descricao") or "").strip():
                messages.error(request, "O campo 'Descrição' é obrigatório para todos os itens de despesa.")
                erro_validacao = True
                break

        if erro_validacao:
            itens_post = []
            for item in itens_dados:
                itens_post.append({
                    "idx": item["idx"],
                    "tipo_despesa": item.get("tipo_despesa") or "",
                    "cod_despesa": item.get("cod_despesa") or "",
                    "data_despesa": (
                        item["data_despesa"].isoformat() if item.get("data_despesa") else ""
                    ),
                    "descricao": item.get("descricao") or "",
                    "valor": item.get("valor") or "",
                    "km": item.get("km") if item.get("km") is not None else "",
                })
            context = _build_contexto_formulario_reembolso(
                request,
                solicitacao_editar=sol,
                eh_edicao_admin=True,
                next_url=next_url,
                dados_post={
                    "centro_custo": request.POST.get("centro_custo", ""),
                    "nome_gestor": nome_gestor,
                    "forma_pagamento": forma_pagamento,
                    "pix_chave": dados_pagamento.get("pix_chave") or "",
                    "pix_banco": dados_pagamento.get("pix_banco") or "",
                    "pix_cpf": dados_pagamento.get("pix_cpf") or "",
                    "transf_banco": dados_pagamento.get("transf_banco") or "",
                    "transf_agencia": dados_pagamento.get("transf_agencia") or "",
                    "transf_conta_tipo": dados_pagamento.get("transf_conta_tipo") or "",
                    "transf_conta_numero": dados_pagamento.get("transf_conta_numero") or "",
                    "transf_cpf": dados_pagamento.get("transf_cpf") or "",
                    "itens": itens_post,
                    "status_descritivo": request.POST.get("status_descritivo") or request.POST.get("status_admin", ""),
                },
            )
            return render(request, "intra/reembolso.html", context)

        retrato_antes = assinaturas.retrato(sol)
        anexos_existentes = {}
        for idx, item_antigo in enumerate(sol.itens.all()):
            if item_antigo.anexo:
                anexos_existentes[idx] = item_antigo.anexo

        alteracoes = []
        if sol.centro_custo != centro_custo:
            alteracoes.append(f"Centro de custo: '{sol.centro_custo}' → '{centro_custo}'")
        if float(sol.valor_total) != float(valor_total):
            alteracoes.append(f"Valor total: R$ {sol.valor_total:.2f} → R$ {valor_total:.2f}")
        if (sol.nome_gestor or "") != nome_gestor:
            alteracoes.append(f"Gestor: '{sol.nome_gestor or '—'}' → '{nome_gestor or '—'}'")
        if (sol.forma_pagamento or "") != forma_pagamento:
            alteracoes.append(
                f"Forma de pagamento: '{sol.forma_pagamento or '—'}' → '{forma_pagamento or '—'}'"
            )
        if sol.itens.count() != len(itens_dados):
            alteracoes.append(f"Quantidade de itens: {sol.itens.count()} → {len(itens_dados)}")
        if any(k.startswith("anexo_") for k in request.FILES.keys()):
            alteracoes.append("Anexo(s) atualizado(s)")

        status_atual = _get_status_descritivo(sol)
        status_alvo = (
            request.POST.get("status_admin")
            or request.POST.get("status_descritivo")
            or ""
        ).strip()
        if status_alvo in STATUS_ADMIN_LABELS and status_alvo != status_atual:
            _aplicar_status_admin(sol, status_alvo, request.user)
            alteracoes.append(
                f"Status: '{STATUS_ADMIN_LABELS.get(status_atual, status_atual)}' → '{STATUS_ADMIN_LABELS.get(status_alvo, status_alvo)}'"
            )

        sol.centro_custo = centro_custo
        sol.cod_despesa = ""
        sol.valor_total = valor_total
        _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
        sol.save()
        if status_alvo in STATUS_ADMIN_LABELS:
            sol.refresh_from_db()
            if _get_status_descritivo(sol) != status_alvo:
                _aplicar_status_admin(sol, status_alvo, request.user)
                sol.save()

        erro_itens = _salvar_itens_reembolso(
            sol,
            itens_dados,
            request,
            anexos_existentes=anexos_existentes,
            exigir_descricao=True,
            exigir_anexo=True,
        )
        if erro_itens:
            messages.error(request, erro_itens)
            return redirect(reverse("intra:reembolso_admin_editar", args=[sol.pk]) + f"?next={next_url}")

        descricao_historico = "Solicitação modificada pelo gestor administrativo."
        if alteracoes:
            descricao_historico += " Alterações: " + "; ".join(alteracoes)
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao="Modificada pelo gestor administrativo",
            descricao=descricao_historico,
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

    context = _build_contexto_formulario_reembolso(
        request,
        solicitacao_editar=sol,
        eh_edicao_admin=True,
        next_url=next_url,
    )
    return render(request, "intra/reembolso.html", context)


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
    sol.delete()
    messages.success(
        request,
        f"Solicitação #{sol_pk} ({solicitante}) excluída com sucesso.",
    )
    return redirect(next_url)


@login_required
def reembolso(request):
    """Página de solicitação de reembolso com formulário."""
    # Buscar perfil do solicitante para pré-preencher dados de pagamento
    perfil = None
    try:
        perfil = PerfilSolicitante.objects.get(user=request.user)
    except PerfilSolicitante.DoesNotExist:
        pass
    
    # Verificar se é edição de uma solicitação rejeitada ou rascunho
    solicitacao_editar = None
    eh_rascunho = False
    editar_id = request.GET.get("editar", "").strip() or request.POST.get("editar_id", "").strip()
    abrir_modal_sem_alteracoes = request.GET.get("sem_alteracoes", "").strip() == "1"
    if editar_id:
        try:
            solicitacao_editar = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
            if not _pode_editar_solicitacao_reembolso(solicitacao_editar):
                messages.error(request, "Esta solicitação não pode ser editada.")
                return redirect("intra:meus_reembolsos")
            eh_rascunho = solicitacao_editar.status == SolicitacaoReembolso.STATUS_RASCUNHO
        except (SolicitacaoReembolso.DoesNotExist, ValueError):
            messages.error(request, "Solicitação não encontrada.")
            return redirect("intra:meus_reembolsos")

    programas = _programas_formulario(
        incluir=solicitacao_editar.centro_custo if solicitacao_editar else None
    )
    incluir_codigos = []
    if solicitacao_editar is not None:
        incluir_codigos = [
            (item.cod_despesa or "").strip()
            for item in solicitacao_editar.itens.all()
            if (item.cod_despesa or "").strip()
        ]
    incluir_set = {c for c in incluir_codigos}
    codigos = (
        CentroCusto.objects.exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .exclude(DESCRICAO__isnull=True)
        .exclude(DESCRICAO__exact="")
        .order_by("CODIGO")
    )
    codigos_visiveis = [
        c for c in codigos
        if (c.CODIGO or "").strip() != "2.5"
        and (c.ativo or (c.CODIGO or "").strip() in incluir_set)
    ]
    codigos_por_programa = {}
    for c in codigos_visiveis:
        programa = c.PROGRAMA or ""
        if programa not in codigos_por_programa:
            codigos_por_programa[programa] = []
        codigos_por_programa[programa].append({
            "codigo": c.CODIGO,
            "descricao": c.DESCRICAO,
        })
    codigos_json = [
        {"codigo": c.CODIGO, "descricao": c.DESCRICAO, "programa": c.PROGRAMA or ""}
        for c in codigos_visiveis
    ]
    codigos_context = codigos_visiveis
    
    # Lista de bancos para o select
    BANCOS_CHOICES = [
        ('', 'Selecione...'),
        ('Banco do Brasil', 'Banco do Brasil'),
        ('Bradesco', 'Bradesco'),
        ('Itaú', 'Itaú'),
        ('Santander', 'Santander'),
        ('Caixa Econômica Federal', 'Caixa Econômica Federal'),
        ('Banco Inter', 'Banco Inter'),
        ('Nubank', 'Nubank'),
        ('Banco Original', 'Banco Original'),
        ('Banrisul', 'Banrisul'),
        ('Banco Safra', 'Banco Safra'),
        ('BTG Pactual', 'BTG Pactual'),
        ('Banco Pan', 'Banco Pan'),
        ('Banco Votorantim', 'Banco Votorantim'),
        ('Banco C6', 'Banco C6'),
        ('Banco Next', 'Banco Next'),
        ('Banco Neon', 'Banco Neon'),
        ('Banco Digio', 'Banco Digio'),
        ('Banco Will', 'Banco Will'),
        ('Banco Sofisa', 'Banco Sofisa'),
        ('Banco Rendimento', 'Banco Rendimento'),
        ('Carteira Digital', 'Carteira Digital'),
        ('Outro', 'Outro'),
    ]
    
    context = {
        "programas": programas,
        "codigos": codigos_context,
        "tipos_despesa": _tipos_despesa_choices(),
        "tipos_despesa_json": json.dumps(_tipos_despesa_choices()),
        "tipos_despesa_flags_json": json.dumps(_tipos_despesa_flags()),
        "codigos_despesa_json": json.dumps(codigos_json),
        "codigos_por_programa_json": json.dumps(codigos_por_programa),
        "perfil": perfil,
        "solicitacao_editar": solicitacao_editar,
        "eh_rascunho": eh_rascunho,
        "eh_edicao_admin": False,
        "abrir_modal_sem_alteracoes": abrir_modal_sem_alteracoes,
        "bancos_choices": BANCOS_CHOICES,
    }
    if request.method == "POST":
        acao = request.POST.get("acao", "enviar")
        salvar_rascunho = acao == "rascunho"

        if salvar_rascunho:
            centro_custo = request.POST.get("centro_custo", "").strip()
            itens_dados, valor_total = _parse_itens_reembolso_post(request, rascunho=True)
            dados_pagamento = _capturar_dados_pagamento_post(request)
            editar_id = request.POST.get("editar_id", "").strip()
            sol = None
            anexos_existentes = {}
            if editar_id:
                try:
                    sol = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
                    if not _pode_editar_solicitacao_reembolso(sol):
                        messages.error(request, "Esta solicitação não pode ser editada.")
                        return redirect("intra:meus_reembolsos")
                    for idx, item_antigo in enumerate(sol.itens.all()):
                        if item_antigo.anexo:
                            anexos_existentes[idx] = item_antigo.anexo
                except (SolicitacaoReembolso.DoesNotExist, ValueError):
                    messages.error(request, "Solicitação não encontrada.")
                    return redirect("intra:reembolso")

            if sol:
                sol.centro_custo = centro_custo
                sol.cod_despesa = ""
                sol.valor_total = valor_total
                _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
                sol.status = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.status_gestor = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.status_gestor_admin = SolicitacaoReembolso.STATUS_RASCUNHO
                sol.save()
            else:
                sol = SolicitacaoReembolso.objects.create(
                    user=request.user,
                    centro_custo=centro_custo,
                    cod_despesa="",
                    valor_total=valor_total,
                    status=SolicitacaoReembolso.STATUS_RASCUNHO,
                    status_gestor=SolicitacaoReembolso.STATUS_RASCUNHO,
                    status_gestor_admin=SolicitacaoReembolso.STATUS_RASCUNHO,
                )
                _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
                sol.save()

            _salvar_itens_reembolso(sol, itens_dados, request, anexos_existentes=anexos_existentes)
            messages.success(
                request,
                f"Rascunho #{sol.pk} salvo! Você pode continuar depois em Meus Reembolsos, clicando em Continuar.",
            )
            return redirect("intra:meus_reembolsos")

        centro_custo = request.POST.get("centro_custo", "").strip()
        valor_total = 0
        itens_dados = []
        for key, value in request.POST.items():
            if key.startswith("valor_") and value:
                try:
                    idx = key.replace("valor_", "")
                    valor_texto = str(value).strip()
                    if "," in valor_texto:
                        # Formato pt-BR: 1.234,56
                        valor_limpo = valor_texto.replace(".", "").replace(",", ".")
                    else:
                        # Formato com ponto decimal: 1234.56
                        valor_limpo = valor_texto
                    v = float(valor_limpo)
                    valor_total += v
                    tipo = request.POST.get(f"tipo_despesa_{idx}", "").strip()
                    cod_despesa = request.POST.get(f"cod_despesa_{idx}", "").strip()
                    if cod_despesa == "Outro":
                        cod_despesa_outro = request.POST.get(f"cod_despesa_outro_{idx}", "").strip()
                        if cod_despesa_outro:
                            cod_despesa = cod_despesa_outro[:50]
                    data_despesa_str = request.POST.get(f"data_despesa_{idx}", "").strip()
                    desc = request.POST.get(f"descricao_{idx}", "").strip()
                    data_despesa = None
                    if data_despesa_str:
                        from datetime import datetime
                        try:
                            data_despesa = datetime.strptime(data_despesa_str, "%Y-%m-%d").date()
                        except (ValueError, TypeError):
                            pass
                    itens_dados.append({
                        "idx": idx,  # Guardar o índice original do formulário
                        "tipo_despesa": tipo,
                        "cod_despesa": cod_despesa,
                        "data_despesa": data_despesa,
                        "descricao": desc,
                        "valor": v
                    })
                except (ValueError, TypeError):
                    pass
        eh_rascunho_envio = False
        if centro_custo:
            # Verificar se é edição de uma solicitação rejeitada ou rascunho
            editar_id = request.POST.get("editar_id", "").strip()
            sol = None
            reenvio_direto_gestor_admin = False
            eh_rascunho_envio = False
            if editar_id:
                try:
                    sol = SolicitacaoReembolso.objects.get(pk=int(editar_id), user=request.user)
                    if not _pode_editar_solicitacao_reembolso(sol):
                        messages.error(request, "Esta solicitação não pode ser editada.")
                        return redirect("intra:reembolso")
                    eh_rascunho_envio = sol.status == SolicitacaoReembolso.STATUS_RASCUNHO
                    # Guardar valores antigos para histórico
                    valores_antigos = {
                        'centro_custo': sol.centro_custo,
                        'valor_total': sol.valor_total,
                        'nome_gestor': sol.nome_gestor,
                        'forma_pagamento': sol.forma_pagamento,
                    }
                    # Guardar itens antigos com seus anexos antes de deletar
                    itens_antigos = list(sol.itens.all())
                    anexos_existentes = {}
                    for idx, item_antigo in enumerate(itens_antigos):
                        if item_antigo.anexo:
                            anexos_existentes[idx] = item_antigo.anexo
                    if eh_rascunho_envio:
                        sol.status = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
                    # Se a rejeição foi do gestor administrativo, mantém a aprovação do gestor
                    # e reenviará direto para o segundo nível.
                    elif sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO:
                        reenvio_direto_gestor_admin = True
                        sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
                    else:
                        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
                        sol.aprovado_por_gestor = None
                        sol.aprovado_em_gestor = None

                    sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
                    sol.status = SolicitacaoReembolso.STATUS_PENDENTE
                    sol.motivo_rejeicao_gestor = ""
                    sol.motivo_rejeicao_gestor_admin = ""
                    sol.aprovado_por_gestor_admin = None
                    sol.aprovado_em_gestor_admin = None
                    sol.pago = False
                    sol.pago_em = None
                    sol.concluido = False
                    sol.concluido_em = None
                    sol.envelope_id_docusign = ""
                    sol.status_docusign = ""
                    # Atualizar data de envio para a data atual
                    sol.criado_em = timezone.now()
                except (SolicitacaoReembolso.DoesNotExist, ValueError):
                    messages.error(request, "Solicitação não encontrada.")
                    return redirect("intra:reembolso")
            
            # Capturar dados de pagamento
            forma_pagamento = request.POST.get("forma_pagamento", "").strip()
            pix_chave = request.POST.get("pix_chave", "").strip()
            pix_banco = request.POST.get("pix_banco", "").strip()
            # Se for "Outro", pegar o valor do campo outro
            if pix_banco == "Outro":
                pix_banco_outro = request.POST.get("pix_banco_outro", "").strip()
                if pix_banco_outro:
                    pix_banco = pix_banco_outro
            pix_cpf = request.POST.get("pix_cpf", "").strip()
            transf_banco = request.POST.get("transf_banco", "").strip()
            # Se for "Outro", pegar o valor do campo outro
            if transf_banco == "Outro":
                transf_banco_outro = request.POST.get("transf_banco_outro", "").strip()
                if transf_banco_outro:
                    transf_banco = transf_banco_outro
            transf_agencia = request.POST.get("transf_agencia", "").strip()
            transf_conta_tipo = request.POST.get("transf_conta_tipo", "").strip()
            transf_conta_numero = request.POST.get("transf_conta_numero", "").strip()
            transf_cpf = request.POST.get("transf_cpf", "").strip()
            
            # Validar CPF/CNPJ
            import re
            def validar_cpf_cnpj(valor):
                if not valor:
                    return False
                numeros = re.sub(r'\D', '', valor)
                return len(numeros) == 11 or len(numeros) == 14

            # Flag para indicar se há erro de validação
            erro_validacao = False
            
            # Capturar nome do gestor
            nome_gestor = request.POST.get("nome_gestor", "").strip()
            if nome_gestor:
                try:
                    validate_email(nome_gestor)
                except ValidationError:
                    messages.error(request, "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a).")
                    erro_validacao = True
                if nome_gestor.lower() == (request.user.email or "").strip().lower():
                    messages.error(request, "O Gestor(a)/Aprovador(a) não pode ser quem fez o pedido.")
                    erro_validacao = True
                elif not reenvio_direto_gestor_admin and gestores.motivo_para_nao_indicar(nome_gestor):
                    messages.error(request, gestores.motivo_para_nao_indicar(nome_gestor))
                    erro_validacao = True
            
            
            if forma_pagamento == "PIX" and pix_cpf:
                if not validar_cpf_cnpj(pix_cpf):
                    messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                    erro_validacao = True
            
            if forma_pagamento == "TRANSFERENCIA" and transf_cpf:
                if not validar_cpf_cnpj(transf_cpf):
                    messages.error(request, "CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")
                    erro_validacao = True

            anexos_ref = anexos_existentes if "anexos_existentes" in locals() else {}
            for item in itens_dados:
                if not _item_tem_anexo_obrigatorio(item, request, anexos_ref):
                    messages.error(
                        request,
                        "Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional).",
                    )
                    erro_validacao = True
                    break
            
            # Se houver erro de validação, renderizar o template com os dados do POST
            if erro_validacao:
                # Preparar contexto com os dados do POST para manter os campos preenchidos
                # Preparar itens do POST para manter os dados
                itens_post = []
                for key, value in request.POST.items():
                    if key.startswith("tipo_despesa_") and value:
                        idx = key.replace("tipo_despesa_", "")
                        item_post = {
                            "idx": idx,
                            "tipo_despesa": value,
                            "cod_despesa": request.POST.get(f"cod_despesa_{idx}", ""),
                            "data_despesa": request.POST.get(f"data_despesa_{idx}", ""),
                            "descricao": request.POST.get(f"descricao_{idx}", ""),
                            "valor": request.POST.get(f"valor_{idx}", ""),
                            "km": request.POST.get(f"km_{idx}", ""),
                        }
                        itens_post.append(item_post)
                
                context = {
                    "programas": programas,
                    "codigos": codigos,
                    "tipos_despesa": _tipos_despesa_choices(),
                    "tipos_despesa_json": json.dumps(_tipos_despesa_choices()),
                    "tipos_despesa_flags_json": json.dumps(_tipos_despesa_flags()),
                    "codigos_despesa_json": json.dumps(codigos_json),
                    "codigos_por_programa_json": json.dumps(codigos_por_programa),
                    "perfil": perfil,
                    "solicitacao_editar": solicitacao_editar,
                    "eh_edicao_admin": False,
                    "bancos_choices": BANCOS_CHOICES,
                    "dados_post": {
                        "centro_custo": request.POST.get("centro_custo", ""),
                        "nome_gestor": nome_gestor,
                        "forma_pagamento": forma_pagamento,
                        "pix_chave": pix_chave,
                        "pix_banco": pix_banco,
                        "pix_cpf": pix_cpf,
                        "transf_banco": transf_banco,
                        "transf_agencia": transf_agencia,
                        "transf_conta_tipo": transf_conta_tipo,
                        "transf_conta_numero": transf_conta_numero,
                        "transf_cpf": transf_cpf,
                        "itens": itens_post,
                    }
                }
                return render(request, "intra/reembolso.html", context)
            
            if sol:
                # Atualizar solicitação existente
                alteracoes = []
                num_itens_antigos = len(itens_antigos)
                num_itens_novos = len([i for i in itens_dados if i.get("tipo_despesa")])
                houve_alteracao = False
                
                # Verificar motivo de rejeição anterior
                motivo_rejeicao_anterior = ""
                if sol.motivo_rejeicao_gestor:
                    motivo_rejeicao_anterior = f"Motivo da rejeição pelo gestor: {sol.motivo_rejeicao_gestor}"
                elif sol.motivo_rejeicao_gestor_admin:
                    motivo_rejeicao_anterior = f"Motivo da rejeição pelo gestor administrativo: {sol.motivo_rejeicao_gestor_admin}"
                
                if sol.centro_custo != centro_custo:
                    houve_alteracao = True
                    alteracoes.append(f"Centro de custo alterado de '{sol.centro_custo}' para '{centro_custo}'")
                if float(sol.valor_total) != valor_total:
                    houve_alteracao = True
                    alteracoes.append(f"Valor total alterado de R$ {sol.valor_total:.2f} para R$ {valor_total:.2f}")
                if sol.nome_gestor != nome_gestor:
                    houve_alteracao = True
                    alteracoes.append(f"Nome do gestor alterado de '{sol.nome_gestor or '—'}' para '{nome_gestor or '—'}'")
                if sol.forma_pagamento != forma_pagamento:
                    houve_alteracao = True
                    alteracoes.append(f"Forma de pagamento alterada de '{sol.forma_pagamento or '—'}' para '{forma_pagamento or '—'}'")
                
                # Verificar mudanças nos itens
                if num_itens_antigos != num_itens_novos:
                    houve_alteracao = True
                    alteracoes.append(f"Número de itens alterado de {num_itens_antigos} para {num_itens_novos}")
                    if num_itens_novos > num_itens_antigos:
                        alteracoes.append(f"Item(ns) adicionado(s): {num_itens_novos - num_itens_antigos}")
                    else:
                        alteracoes.append(f"Item(ns) removido(s): {num_itens_antigos - num_itens_novos}")
                else:
                    itens_novos_validos = [i for i in itens_dados if i.get("tipo_despesa")]
                    for idx, item_antigo in enumerate(itens_antigos):
                        item_novo = itens_novos_validos[idx]
                        data_antiga = item_antigo.data_despesa.isoformat() if item_antigo.data_despesa else ""
                        data_nova = item_novo.get("data_despesa").isoformat() if item_novo.get("data_despesa") else ""
                        if (
                            item_antigo.tipo_despesa != item_novo.get("tipo_despesa")
                            or item_antigo.cod_despesa != item_novo.get("cod_despesa")
                            or data_antiga != data_nova
                            or (item_antigo.descricao or "") != (item_novo.get("descricao") or "")
                            or float(item_antigo.valor) != float(item_novo.get("valor") or 0)
                        ):
                            houve_alteracao = True
                            break

                # Troca de anexo também conta como alteração
                if any(k.startswith("anexo_") for k in request.FILES.keys()):
                    houve_alteracao = True

                if not eh_rascunho_envio and not houve_alteracao:
                    messages.warning(request, "Nenhuma alteração detectada. Faça alguma mudança antes de reenviar a solicitação.")
                    return redirect(f"{reverse('intra:reembolso')}?editar={sol.pk}&sem_alteracoes=1")
                
                sol.centro_custo = centro_custo
                sol.cod_despesa = ""  # Não é mais obrigatório no nível da solicitação
                sol.valor_total = valor_total
                sol.forma_pagamento = forma_pagamento if forma_pagamento else None
                sol.pix_chave = pix_chave if pix_chave else None
                sol.pix_banco = pix_banco if pix_banco else None
                sol.pix_cpf = pix_cpf if pix_cpf else None
                sol.transf_banco = transf_banco if transf_banco else None
                sol.transf_agencia = transf_agencia if transf_agencia else None
                sol.transf_conta_tipo = transf_conta_tipo if transf_conta_tipo else None
                sol.transf_conta_numero = transf_conta_numero if transf_conta_numero else None
                sol.transf_cpf = transf_cpf if transf_cpf else None
                sol.nome_gestor = nome_gestor if nome_gestor else None
                # Deletar itens antigos somente após confirmar que houve alterações
                sol.itens.all().delete()
                sol.save()
                
                # Registrar no histórico (apenas reenvio após rejeição)
                if not eh_rascunho_envio:
                    descricao_historico = "Solicitação editada e reenviada após rejeição."
                    if motivo_rejeicao_anterior:
                        descricao_historico += " " + motivo_rejeicao_anterior
                    if alteracoes:
                        descricao_historico += " Alterações realizadas: " + "; ".join(alteracoes)
                    HistoricoReembolso.objects.create(
                        solicitacao=sol,
                        acao="Solicitação editada",
                        descricao=descricao_historico,
                        usuario=request.user
                    )
            else:
                # Criar nova solicitação
                sol = SolicitacaoReembolso.objects.create(
                user=request.user,
                centro_custo=centro_custo,
                cod_despesa="",  # Não é mais obrigatório no nível da solicitação
                valor_total=valor_total,
                forma_pagamento=forma_pagamento if forma_pagamento else None,
                pix_chave=pix_chave if pix_chave else None,
                pix_banco=pix_banco if pix_banco else None,
                pix_cpf=pix_cpf if pix_cpf else None,
                transf_banco=transf_banco if transf_banco else None,
                transf_agencia=transf_agencia if transf_agencia else None,
                transf_conta_tipo=transf_conta_tipo if transf_conta_tipo else None,
                transf_conta_numero=transf_conta_numero if transf_conta_numero else None,
                transf_cpf=transf_cpf if transf_cpf else None,
                nome_gestor=nome_gestor if nome_gestor else None,
            )
            for item in itens_dados:
                if item["tipo_despesa"]:
                    # Validar descrição obrigatória
                    if not item.get("descricao") or not item["descricao"].strip():
                        messages.error(request, "O campo 'Descrição' é obrigatório para todos os itens de despesa.")
                        return redirect("intra:reembolso")

                    anexo = None
                    anexo_key = f"anexo_{item['idx']}"
                    if anexo_key in request.FILES:
                        anexo = request.FILES[anexo_key]
                    # Se não houver novo anexo e estiver editando, manter anexo existente
                    elif editar_id and 'anexos_existentes' in locals():
                        try:
                            item_idx = int(item['idx'])
                            if item_idx in anexos_existentes:
                                anexo_existente = anexos_existentes[item_idx]
                                anexo = anexo_existente
                        except (ValueError, KeyError):
                            anexo = None

                    if item["tipo_despesa"] != "PASSAGENS" and not anexo:
                        messages.error(
                            request,
                            "Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional).",
                        )
                        if editar_id:
                            return redirect(f"{reverse('intra:reembolso')}?editar={editar_id}")
                        return redirect("intra:reembolso")
                    
                    ItemReembolso.objects.create(
                        solicitacao=sol,
                        tipo_despesa=item["tipo_despesa"],
                        cod_despesa=item["cod_despesa"],
                        data_despesa=item["data_despesa"],
                        descricao=item["descricao"],
                        valor=item["valor"],
                        anexo=anexo,
                    )
            # Regra de encaminhamento:
            # - Reenvio após rejeição do gestor administrativo: volta direto para gestor administrativo.
            # - Nova solicitação: envia para o aprovador informado no campo de e-mail.
            aviso_gestor = ""  # a janela de sucesso mostra uma mensagem só
            if reenvio_direto_gestor_admin:
                sol.save()
                _enviar_email_nova_solicitacao_gestor_admin(sol, request)
            else:
                email_aprovador = nome_gestor if nome_gestor else None
                if email_aprovador and not gestores.pode_aprovar(email_aprovador):
                    gestores.pedir_confirmacao(request, sol)
                    aviso_gestor = (
                        f" {email_aprovador} ainda não é gestor na plataforma: o financeiro foi "
                        "avisado e o pedido segue assim que ele confirmar."
                    )
                elif email_aprovador:
                    _enviar_email_nova_solicitacao_gestor(sol, request, email_aprovador)
            # Verificar se foi edição
            editar_id_final = request.POST.get("editar_id", "").strip()
            if editar_id_final:
                if eh_rascunho_envio:
                    messages.success(request, f"Solicitação de reembolso enviada com sucesso! ID da solicitação: #{sol.pk}.{aviso_gestor}")
                else:
                    messages.success(request, f"Solicitação de reembolso editada e reenviada com sucesso! ID da solicitação: #{sol.pk}.{aviso_gestor}")
                return redirect("intra:meus_reembolsos")
            else:
                messages.success(request, f"Solicitação de reembolso enviada com sucesso! ID da solicitação: #{sol.pk}.{aviso_gestor}")
        return redirect("intra:reembolso")
    return render(request, "intra/reembolso.html", context)
