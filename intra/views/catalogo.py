"""Telas do catálogo: tipos, códigos e programas."""
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import EmptyPage, InvalidPage, Paginator
from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from ..catalogo import _programas_centro_custo, _renomear_programa, _slug_codigo_tipo_despesa
from ..comum import _is_gestor
from ..formulario import MAIOR_CENTRO_DE_CUSTO, MAIOR_TEXTO
from ..models import CentroCusto, ItemReembolso, Programa, SolicitacaoReembolso, TipoDespesa
from ..textos import numero

MAIOR_CODIGO = MAIOR_TEXTO["cod_despesa"]
MAIOR_ORDEM = 32767  # o que cabe na coluna


def _redirect_gestao_despesas(request, **extra):
    params = {}
    q_tipo = (request.POST.get("q_tipo") or request.GET.get("q_tipo") or extra.get("q_tipo") or "").strip()
    q_codigo = (
        request.POST.get("q_codigo")
        or request.GET.get("q_codigo")
        or request.GET.get("q")
        or extra.get("q_codigo")
        or extra.get("q")
        or ""
    ).strip()
    q_programa = (request.POST.get("q_programa") or request.GET.get("q_programa") or extra.get("q_programa") or "").strip()
    programa = (request.POST.get("programa_filtro") or request.GET.get("programa") or extra.get("programa") or "").strip()
    if q_tipo:
        params["q_tipo"] = q_tipo
    if q_codigo:
        params["q_codigo"] = q_codigo
    if q_programa:
        params["q_programa"] = q_programa
    if programa:
        params["programa"] = programa
    url = reverse("intra:gestao_despesas")
    if params:
        url = f"{url}?{urlencode(params)}"
    return redirect(url)


def _ordem(request):
    return min(numero(request.POST.get("ordem")) or 0, MAIOR_ORDEM)


def _dados_tipo_despesa_post(request):
    nome = request.POST.get("nome", "").strip()
    rotulo_pdf = request.POST.get("rotulo_pdf", "").strip()
    return {
        "nome": nome[:80] if nome else "",
        "rotulo_pdf": (rotulo_pdf or nome)[:80],
        "ordem": _ordem(request),
        "ativo": request.POST.get("ativo") == "on",
        "exige_km": request.POST.get("exige_km") == "on",
        "anexo_opcional": request.POST.get("anexo_opcional") == "on",
    }


def _dados_codigo_orcamento_post(request):
    programa = request.POST.get("programa", "").strip()
    codigo = request.POST.get("codigo", "").strip()
    descricao = request.POST.get("descricao", "").strip()
    return programa, codigo, descricao


def _proxima_ordem_tipo():
    atual = TipoDespesa.objects.aggregate(maior=Max("ordem")).get("maior") or 0
    return atual + 1


def _proxima_ordem_programa():
    atual = Programa.objects.aggregate(maior=Max("ordem")).get("maior") or 0
    return atual + 1


def _tipo_em_uso(tipo):
    return ItemReembolso.objects.filter(tipo_despesa=tipo.codigo).exists()


def _codigo_em_uso(registro):
    return bool(registro.CODIGO) and ItemReembolso.objects.filter(cod_despesa=registro.CODIGO).exists()


def _codigos_do_programa(nome):
    return CentroCusto.objects.filter(PROGRAMA=nome).exclude(CODIGO__isnull=True).exclude(CODIGO__exact="")


def _programa_em_uso(programa):
    nome = programa.nome
    return (
        _codigos_do_programa(nome).exists()
        or SolicitacaoReembolso.objects.filter(
            Q(centro_custo=nome) | Q(centro_custo__startswith=f"{nome} - ")
        ).exists()
    )


# O que os botões da tela alcançam: modelo, campo do formulário, nome na mensagem,
# se já foi usado e o motivo de não poder excluir.
CATALOGO = {
    "tipo": (
        TipoDespesa, "tipo_id", lambda t: f'Tipo de despesa "{t.nome}"',
        _tipo_em_uso, lambda t: f'O tipo "{t.nome}" já foi usado em solicitações',
    ),
    "codigo": (
        CentroCusto, "codigo_id", lambda c: f"Código {c.CODIGO or ''}",
        _codigo_em_uso, lambda c: f"O código {c.CODIGO or ''} já foi usado em solicitações",
    ),
    "programa": (
        Programa, "programa_id", lambda p: f'Programa "{p.nome}"',
        _programa_em_uso, lambda p: f'O programa "{p.nome}" já possui códigos ou solicitações',
    ),
}


def _mudar_catalogo(request):
    """Ativa, inativa ou exclui um tipo, código ou programa."""
    operacao, _, alvo = (request.POST.get("acao") or "").strip().partition("_")
    if operacao not in ("toggle", "excluir") or alvo not in CATALOGO:
        messages.error(request, "Ação inválida.")
        return _redirect_gestao_despesas(request)

    modelo, campo, nome_de, em_uso, motivo = CATALOGO[alvo]
    registro = get_object_or_404(modelo, pk=numero(request.POST.get(campo)))
    nome, extra = nome_de(registro), {}
    if operacao == "toggle":
        registro.ativo = not registro.ativo
        registro.save(update_fields=["ativo"])
        messages.success(request, f"{nome} {'ativado' if registro.ativo else 'inativado'}.")
    elif em_uso(registro):
        messages.error(
            request, f"{motivo(registro)} e não pode ser excluído. Inative-o se quiser tirá-lo do formulário."
        )
    else:
        if alvo == "programa":
            # Linhas sem código, criadas junto com o programa.
            CentroCusto.objects.filter(PROGRAMA=registro.nome).delete()
        elif alvo == "codigo":
            extra = {"programa": registro.PROGRAMA or ""}
        registro.delete()
        messages.success(request, f"{nome} excluído.")
    return _redirect_gestao_despesas(request, **extra)


@login_required
def gestao_despesas(request):
    """Lista tipos de despesa e códigos no orçamento para o gestor administrativo."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    if request.method == "POST":
        return _mudar_catalogo(request)

    q_tipo = (request.GET.get("q_tipo") or "").strip()
    q_codigo = (request.GET.get("q_codigo") or request.GET.get("q") or "").strip()
    q_programa = (request.GET.get("q_programa") or "").strip()
    programa_filtro = (request.GET.get("programa") or "").strip()

    tipos_qs = TipoDespesa.objects.all().order_by("ordem", "nome")
    if q_tipo:
        tipos_qs = tipos_qs.filter(
            Q(nome__icontains=q_tipo) | Q(codigo__icontains=q_tipo) | Q(rotulo_pdf__icontains=q_tipo)
        )
    tipos = list(tipos_qs)
    programas = _programas_centro_custo(ativos_apenas=False)

    programas_qs = Programa.objects.all().order_by("ordem", "nome")
    if q_programa:
        programas_qs = programas_qs.filter(nome__icontains=q_programa)
    programas_cadastro = list(programas_qs)
    contagem_codigos = {
        row["PROGRAMA"]: row["n"]
        for row in CentroCusto.objects.exclude(PROGRAMA__isnull=True)
        .exclude(PROGRAMA__exact="")
        .exclude(CODIGO__isnull=True)
        .exclude(CODIGO__exact="")
        .values("PROGRAMA")
        .annotate(n=Count("id"))
    }
    for item in programas_cadastro:
        item.qtd_codigos = contagem_codigos.get(item.nome, 0)

    codigos_qs = CentroCusto.objects.exclude(CODIGO__isnull=True).exclude(CODIGO__exact="").order_by("PROGRAMA", "CODIGO")
    if programa_filtro:
        codigos_qs = codigos_qs.filter(PROGRAMA=programa_filtro)
    if q_codigo:
        codigos_qs = codigos_qs.filter(
            Q(CODIGO__icontains=q_codigo) | Q(DESCRICAO__icontains=q_codigo) | Q(PROGRAMA__icontains=q_codigo)
        )

    page_number = request.GET.get("page", 1)
    try:
        page_number = int(page_number)
    except (ValueError, TypeError):
        page_number = 1
    paginator = Paginator(codigos_qs, 25)
    try:
        page_obj = paginator.get_page(page_number)
    except (EmptyPage, InvalidPage):
        page_obj = paginator.get_page(1)

    return render(request, "intra/gestao_despesas.html", {
        "tipos": tipos,
        "total_tipos": len(tipos),
        "q_tipo": q_tipo,
        "programas": programas,
        "programas_cadastro": programas_cadastro,
        "total_programas": len(programas_cadastro),
        "q_programa": q_programa,
        "programa_filtro": programa_filtro,
        "q_codigo": q_codigo,
        "page_obj": page_obj,
        "total_codigos": paginator.count,
    })


@login_required
def gestao_tipo_despesa_form(request, tipo_id=None):
    """Adiciona ou edita um tipo de despesa em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    tipo = get_object_or_404(TipoDespesa, pk=tipo_id) if tipo_id else None
    eh_novo = tipo is None

    if request.method == "POST":
        dados = _dados_tipo_despesa_post(request)
        if not dados["nome"]:
            messages.error(request, "Informe o nome do tipo de despesa.")
            if tipo is None:
                tipo = TipoDespesa(ordem=_proxima_ordem_tipo(), ativo=True)
            for campo, valor in dados.items():
                setattr(tipo, campo, valor)
        elif eh_novo:
            TipoDespesa.objects.create(
                codigo=_slug_codigo_tipo_despesa(dados["nome"]),
                **dados,
            )
            messages.success(request, f'Tipo de despesa "{dados["nome"]}" adicionado.')
            return redirect("intra:gestao_despesas")
        else:
            for campo, valor in dados.items():
                setattr(tipo, campo, valor)
            tipo.save()
            messages.success(request, f'Tipo de despesa "{tipo.nome}" atualizado.')
            return redirect("intra:gestao_despesas")
    elif tipo is None:
        tipo = TipoDespesa(ordem=_proxima_ordem_tipo(), ativo=True)

    return render(request, "intra/gestao_tipo_despesa_form.html", {
        "tipo": tipo,
        "eh_novo": eh_novo,
    })


@login_required
def gestao_codigo_orcamento_form(request, codigo_id=None):
    """Adiciona ou edita um código no orçamento em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    registro = get_object_or_404(CentroCusto, pk=codigo_id) if codigo_id else None
    eh_novo = registro is None
    programas = _programas_centro_custo(ativos_apenas=False)

    if request.method == "POST":
        programa, codigo, descricao = _dados_codigo_orcamento_post(request)
        if registro is None:
            registro = CentroCusto()
        registro.PROGRAMA = programa
        registro.CODIGO = codigo
        registro.DESCRICAO = descricao
        registro.ativo = request.POST.get("ativo") == "on"
        if not programa or not codigo or not descricao:
            messages.error(request, "Informe programa, código e descrição.")
        elif len(codigo) > MAIOR_CODIGO:
            messages.error(request, f"O código pode ter até {MAIOR_CODIGO} letras.")
        else:
            duplicado = CentroCusto.objects.filter(PROGRAMA=programa, CODIGO=codigo)
            if not eh_novo:
                duplicado = duplicado.exclude(pk=codigo_id)
            if duplicado.exists():
                messages.error(request, f"Já existe o código {codigo} no programa {programa}.")
            else:
                registro.save()
                if eh_novo:
                    messages.success(request, f"Código {codigo} adicionado ao programa {programa}.")
                else:
                    messages.success(request, f"Código {codigo} atualizado.")
                return _redirect_gestao_despesas(request, programa=programa)
    elif registro is None:
        registro = CentroCusto(ativo=True)

    return render(request, "intra/gestao_codigo_orcamento_form.html", {
        "registro": registro,
        "programas": programas,
        "eh_novo": eh_novo,
    })


@login_required
def gestao_programa_form(request, programa_id=None):
    """Adiciona ou edita um programa / centro de custo em tela própria."""
    if not _is_gestor(request.user):
        messages.error(request, "Acesso restrito ao gestor administrativo.")
        return redirect("intra:home")

    programa = get_object_or_404(Programa, pk=programa_id) if programa_id else None
    eh_novo = programa is None

    if request.method == "POST":
        nome = request.POST.get("nome", "").strip()
        ordem = _ordem(request)
        ativo = request.POST.get("ativo") == "on"
        mudou = programa is None or nome != programa.nome
        if not nome or (len(nome) > MAIOR_CENTRO_DE_CUSTO and mudou):
            messages.error(
                request, f"O nome pode ter até {MAIOR_CENTRO_DE_CUSTO} letras." if nome else "Informe o nome do programa."
            )
            if programa is None:
                programa = Programa(ordem=_proxima_ordem_programa(), ativo=True)
            programa.nome = nome
            programa.ordem = ordem
            programa.ativo = ativo
        else:
            duplicado = Programa.objects.filter(nome__iexact=nome)
            if programa:
                duplicado = duplicado.exclude(pk=programa.pk)
            if duplicado.exists():
                messages.error(request, f'Já existe o programa "{nome}".')
                if programa is None:
                    programa = Programa(ordem=ordem, ativo=ativo, nome=nome)
                else:
                    programa.nome = nome
                    programa.ordem = ordem
                    programa.ativo = ativo
            elif eh_novo:
                Programa.objects.create(nome=nome[:200], ordem=ordem, ativo=ativo)
                messages.success(request, f'Programa "{nome}" adicionado.')
                return redirect("intra:gestao_despesas")
            else:
                nome_antigo = programa.nome
                programa.nome = nome[:200]
                programa.ordem = ordem
                programa.ativo = ativo
                programa.save()
                if nome_antigo != programa.nome:
                    _renomear_programa(nome_antigo, programa.nome)
                messages.success(request, f'Programa "{programa.nome}" atualizado.')
                return redirect("intra:gestao_despesas")
    elif programa is None:
        programa = Programa(ordem=_proxima_ordem_programa(), ativo=True)

    return render(request, "intra/gestao_programa_form.html", {
        "programa": programa,
        "eh_novo": eh_novo,
    })
