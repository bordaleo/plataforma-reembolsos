"""Leitura e gravação do formulário de reembolso."""
import re

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.urls import reverse

from . import empresa, gestores
from .catalogo import (
    _contexto_tipos_despesa,
    _programas_formulario,
    _tipo_anexo_opcional,
    _tipo_exige_km,
    BANCOS_CHOICES_REEMBOLSO,
    FATOR_REEMBOLSO_KM,
)
from .models import CentroCusto, ItemReembolso, PerfilSolicitante, SolicitacaoReembolso
from .situacao import _get_status_descritivo, STATUS_ADMIN_CHOICES


def _coletar_indices_itens_post(request):
    indices = set()
    for key in list(request.POST.keys()) + list(request.FILES.keys()):
        for prefix in ("valor_", "tipo_despesa_", "descricao_", "data_despesa_", "cod_despesa_", "anexo_", "km_"):
            if key.startswith(prefix):
                suffix = key[len(prefix):]
                if suffix.isdigit():
                    indices.add(suffix)
    return sorted(indices, key=lambda x: int(x))


def _parse_valor_reembolso(valor_texto):
    valor_texto = str(valor_texto or "").strip()
    if not valor_texto:
        return 0
    if "," in valor_texto:
        valor_limpo = valor_texto.replace(".", "").replace(",", ".")
    else:
        valor_limpo = valor_texto
    return float(valor_limpo)


def _extrair_km_item(request, idx, tipo, valor):
    tipo_norm = (tipo or "").strip().upper()
    if not _tipo_exige_km(tipo_norm):
        return None
    km_texto = request.POST.get(f"km_{idx}", "").strip()
    if km_texto:
        try:
            return _parse_valor_reembolso(km_texto)
        except (ValueError, TypeError):
            pass
    if valor:
        return round(float(valor) / FATOR_REEMBOLSO_KM, 2)
    return None


def _parse_item_reembolso_post(request, idx, rascunho=False):
    tipo = request.POST.get(f"tipo_despesa_{idx}", "").strip()
    cod_despesa = request.POST.get(f"cod_despesa_{idx}", "").strip()
    if cod_despesa == "Outro":
        cod_despesa_outro = request.POST.get(f"cod_despesa_outro_{idx}", "").strip()
        if cod_despesa_outro:
            cod_despesa = cod_despesa_outro[:50]
    desc = request.POST.get(f"descricao_{idx}", "").strip()
    data_despesa_str = request.POST.get(f"data_despesa_{idx}", "").strip()
    valor_texto = request.POST.get(f"valor_{idx}", "").strip()
    data_despesa = None
    if data_despesa_str:
        from datetime import datetime
        try:
            data_despesa = datetime.strptime(data_despesa_str, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            pass

    if rascunho:
        tem_dados = any([tipo, cod_despesa, desc, data_despesa_str, valor_texto]) or f"anexo_{idx}" in request.FILES
        if not tem_dados:
            return None
        try:
            valor = _parse_valor_reembolso(valor_texto)
        except (ValueError, TypeError):
            valor = 0
        return {
            "idx": idx,
            "tipo_despesa": tipo,
            "cod_despesa": cod_despesa,
            "data_despesa": data_despesa,
            "descricao": desc,
            "valor": valor,
            "km": _extrair_km_item(request, idx, tipo, valor),
        }

    if not valor_texto:
        return None
    try:
        valor = _parse_valor_reembolso(valor_texto)
    except (ValueError, TypeError):
        return None
    if not tipo:
        return None
    return {
        "idx": idx,
        "tipo_despesa": tipo,
        "cod_despesa": cod_despesa,
        "data_despesa": data_despesa,
        "descricao": desc,
        "valor": valor,
        "km": _extrair_km_item(request, idx, tipo, valor),
    }


def _parse_itens_reembolso_post(request, rascunho=False):
    itens_dados = []
    valor_total = 0
    for idx in _coletar_indices_itens_post(request):
        item = _parse_item_reembolso_post(request, idx, rascunho=rascunho)
        if item:
            valor_total += item["valor"]
            itens_dados.append(item)
    return itens_dados, valor_total


def _capturar_dados_pagamento_post(request):
    forma_pagamento = request.POST.get("forma_pagamento", "").strip()
    pix_chave = request.POST.get("pix_chave", "").strip()
    pix_banco = request.POST.get("pix_banco", "").strip()
    if pix_banco == "Outro":
        pix_banco_outro = request.POST.get("pix_banco_outro", "").strip()
        if pix_banco_outro:
            pix_banco = pix_banco_outro
    pix_cpf = request.POST.get("pix_cpf", "").strip()
    transf_banco = request.POST.get("transf_banco", "").strip()
    if transf_banco == "Outro":
        transf_banco_outro = request.POST.get("transf_banco_outro", "").strip()
        if transf_banco_outro:
            transf_banco = transf_banco_outro
    transf_agencia = request.POST.get("transf_agencia", "").strip()
    transf_conta_tipo = request.POST.get("transf_conta_tipo", "").strip()
    transf_conta_numero = request.POST.get("transf_conta_numero", "").strip()
    if transf_banco == "Carteira Digital":
        transf_conta_numero = request.POST.get("transf_carteira_digital", "").strip() or transf_conta_numero
    transf_cpf = request.POST.get("transf_cpf", "").strip()
    nome_gestor = request.POST.get("nome_gestor", "").strip()
    return {
        "forma_pagamento": forma_pagamento,
        "pix_chave": pix_chave,
        "pix_banco": pix_banco,
        "pix_cpf": pix_cpf,
        "transf_banco": transf_banco,
        "transf_agencia": transf_agencia,
        "transf_conta_tipo": transf_conta_tipo,
        "transf_conta_numero": transf_conta_numero,
        "transf_cpf": transf_cpf,
        "nome_gestor": nome_gestor,
    }


def _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento):
    sol.forma_pagamento = dados_pagamento["forma_pagamento"] or None
    sol.pix_chave = dados_pagamento["pix_chave"] or None
    sol.pix_banco = dados_pagamento["pix_banco"] or None
    sol.pix_cpf = dados_pagamento["pix_cpf"] or None
    sol.transf_banco = dados_pagamento["transf_banco"] or None
    sol.transf_agencia = dados_pagamento["transf_agencia"] or None
    sol.transf_conta_tipo = dados_pagamento["transf_conta_tipo"] or None
    sol.transf_conta_numero = dados_pagamento["transf_conta_numero"] or None
    sol.transf_cpf = dados_pagamento["transf_cpf"] or None
    sol.indicar_gestor(dados_pagamento["nome_gestor"])


def _item_tem_anexo_obrigatorio(item, request, anexos_existentes=None):
    """True se o item não exige anexo ou já tem arquivo novo/existente."""
    if _tipo_anexo_opcional(item.get("tipo_despesa") or ""):
        return True
    if f"anexo_{item['idx']}" in request.FILES:
        return True
    if anexos_existentes:
        try:
            return int(item["idx"]) in anexos_existentes
        except (TypeError, ValueError, KeyError):
            return False
    return False


def _anexos_atuais(sol):
    """Comprovantes já guardados, pela posição do item no formulário."""
    return {idx: item.anexo for idx, item in enumerate(sol.itens.all()) if item.anexo}


def _cpf_cnpj_valido(valor):
    return len(re.sub(r"\D", "", valor)) in (11, 14)


def _erro_do_gestor(email, dono):
    """Por que este e-mail não serve como gestor do pedido, ou vazio."""
    try:
        validate_email(email)
    except ValidationError:
        return "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a)."
    if email.lower() == (dono.email or "").strip().lower():
        return "O Gestor(a)/Aprovador(a) não pode ser quem fez o pedido."
    return ""


def _erros_do_pedido(request, centro_custo, itens, dados_pagamento, dono, anexos=None, gestor_ja_aceito=False):
    """Tudo o que impede o envio, conferido antes de gravar qualquer coisa."""
    erros = []
    if not centro_custo:
        erros.append("Informe o centro de custo.")
    if not itens:
        erros.append("Informe ao menos um item de despesa.")

    gestor = dados_pagamento["nome_gestor"]
    if gestor:
        erro = _erro_do_gestor(gestor, dono)
        if not erro and not gestor_ja_aceito:
            erro = gestores.motivo_para_nao_indicar(gestor)
        if erro:
            erros.append(erro)

    campo_cpf = {"PIX": "pix_cpf", "TRANSFERENCIA": "transf_cpf"}.get(dados_pagamento["forma_pagamento"])
    cpf = dados_pagamento[campo_cpf] if campo_cpf else ""
    if cpf and not _cpf_cnpj_valido(cpf):
        erros.append("CPF deve ter 11 dígitos ou CNPJ deve ter 14 dígitos.")

    if any(not item["descricao"] for item in itens):
        erros.append("O campo 'Descrição' é obrigatório para todos os itens de despesa.")
    if any(not _item_tem_anexo_obrigatorio(item, request, anexos) for item in itens):
        erros.append("Cada item de despesa precisa de um anexo (exceto tipos com anexo opcional).")
    return erros


def _salvar_itens_reembolso(sol, itens_dados, request, anexos_existentes=None):
    """Troca os itens do pedido, mantendo o comprovante de quem não mandou outro."""
    sol.itens.all().delete()
    for item in itens_dados:
        anexo = request.FILES.get(f"anexo_{item['idx']}") or (anexos_existentes or {}).get(int(item["idx"]))
        ItemReembolso.objects.create(
            solicitacao=sol,
            tipo_despesa=item["tipo_despesa"],
            cod_despesa=item["cod_despesa"],
            data_despesa=item["data_despesa"],
            descricao=item["descricao"],
            valor=item["valor"] or 0,
            km=item["km"],
            anexo=anexo,
        )


def _pode_editar_solicitacao_reembolso(solicitacao):
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return True
    return (
        solicitacao.status_gestor == SolicitacaoReembolso.STATUS_REJEITADO
        or solicitacao.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO
    )


CAMPOS_DE_PAGAMENTO = [
    "forma_pagamento", "pix_chave", "pix_banco", "pix_cpf",
    "transf_banco", "transf_agencia", "transf_conta_tipo", "transf_conta_numero", "transf_cpf",
]


def _textos(ler, campos):
    return {campo: ler(campo) or "" for campo in campos}


def _dados_do_perfil(perfil):
    """Dados de pagamento do cadastro, para o botão que os copia para o pedido."""
    dados = _textos(lambda campo: getattr(perfil, campo, ""), [
        "forma_pagamento", "chave_pix", "banco_pix", "cpf_pix",
        "agencia", "conta_tipo", "conta_numero", "cpf_transferencia",
    ])
    return {**dados, "banco_transf": getattr(perfil, "banco", "") or ""}


def _dados_da_solicitacao(sol):
    """O pedido que está sendo editado, para o script preencher o formulário."""
    return {
        "pk": sol.pk,
        **_textos(lambda campo: getattr(sol, campo), ["centro_custo", "nome_gestor", *CAMPOS_DE_PAGAMENTO]),
        "transf_carteira_digital": sol.transf_conta_numero or "",
        "itens": [
            {
                "tipo_despesa": item.tipo_despesa or "",
                "cod_despesa": item.cod_despesa or "",
                "data_despesa": item.data_despesa.isoformat() if item.data_despesa else "",
                "descricao": item.descricao or "",
                "valor": float(item.valor or 0),
                "km": float(item.km) if item.km is not None else None,
                "anexo_url": reverse("intra:item_anexo", args=[item.pk]) if item.anexo else None,
                "anexo_nome": item.anexo.name if item.anexo else None,
            }
            for item in sol.itens.all()
        ],
    }


def _build_contexto_formulario_reembolso(
    request,
    solicitacao_editar=None,
    eh_rascunho=False,
    eh_edicao_admin=False,
    next_url=None,
    dados_post=None,
):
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
    codigos = (
        CentroCusto.objects.exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .exclude(DESCRICAO__isnull=True)
        .exclude(DESCRICAO__exact="")
        .order_by("CODIGO")
    )
    incluir_set = {c for c in incluir_codigos}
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

    perfil = None
    perfil_user = solicitacao_editar.user if (eh_edicao_admin and solicitacao_editar) else request.user
    try:
        perfil = PerfilSolicitante.objects.get(user=perfil_user)
    except PerfilSolicitante.DoesNotExist:
        pass

    incluir_tipos = []
    if solicitacao_editar is not None:
        incluir_tipos = [
            (item.tipo_despesa or "").strip()
            for item in solicitacao_editar.itens.all()
            if (item.tipo_despesa or "").strip()
        ]

    tipos = _contexto_tipos_despesa(incluir_codigos=incluir_tipos)
    context = {
        "tela": {
            "tiposDespesa": tipos["tipos_despesa"],
            "tiposDespesaFlags": tipos["tipos_despesa_flags"],
            "codigosDespesa": codigos_json,
            "codigosPorPrograma": codigos_por_programa,
            "email": request.user.email,
            "podeDeixarIncompleto": eh_rascunho or eh_edicao_admin,
            "perfil": _dados_do_perfil(perfil),
            "dadosPost": _textos(dados_post.get, ["centro_custo", "nome_gestor", *CAMPOS_DE_PAGAMENTO])
            if dados_post
            else None,
            "solicitacao": _dados_da_solicitacao(solicitacao_editar) if solicitacao_editar else None,
        },
        "programas": programas,
        "codigos": codigos_visiveis,
        **tipos,
        "perfil": perfil,
        "solicitacao_editar": solicitacao_editar,
        "eh_rascunho": eh_rascunho,
        "eh_edicao_admin": eh_edicao_admin,
        "next_url": next_url or "",
        "bancos_choices": BANCOS_CHOICES_REEMBOLSO,
        "status_admin_choices": STATUS_ADMIN_CHOICES,
        "status_admin_atual": "",
        "situacao_bloqueada": eh_edicao_admin and empresa.bloqueia_proprio_pedido(request.user, solicitacao_editar),
    }
    if eh_edicao_admin and solicitacao_editar:
        if dados_post and dados_post.get("status_descritivo"):
            context["status_admin_atual"] = dados_post.get("status_descritivo")
        else:
            context["status_admin_atual"] = _get_status_descritivo(solicitacao_editar)
    if dados_post is not None:
        context["dados_post"] = dados_post
    return context
