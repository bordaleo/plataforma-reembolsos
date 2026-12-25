"""Programas, tipos de despesa e códigos oferecidos nos formulários."""
import re
import unicodedata
from decimal import Decimal

from .models import CentroCusto, Programa, SolicitacaoReembolso, TipoDespesa


# Dados mockados para o formulário de reembolso
CENTROS_CUSTO = [
    ("CC001", "Administrativo"),
    ("CC002", "Comercial"),
    ("CC003", "Marketing"),
    ("CC004", "TI / Tecnologia"),
    ("CC005", "Operações"),
]


TIPOS_DESPESA = [
    ("DESLOCAMENTO", "Deslocamento"),
    ("LOCOMACAO", "Locomoção"),
    ("PEDAGIO", "Pedágio"),
    ("ESTACIONAMENTO", "Estacionamento"),
    ("REFEICAO", "Refeição"),
    ("PASSAGENS", "Passagens de Ônibus"),
    ("OUTROS_MATERIAIS", "Outros"),
]


def _tipos_despesa_choices(ativos_apenas=True):
    try:
        qs = TipoDespesa.objects.all()
        if ativos_apenas:
            qs = qs.filter(ativo=True)
        choices = [(t.codigo, t.nome) for t in qs.order_by("ordem", "nome")]
        if choices or TipoDespesa.objects.exists():  # inativar todos não traz a lista inicial de volta
            return choices
    except Exception:
        pass
    return list(TIPOS_DESPESA)


def _tipos_despesa_labels():
    return dict(_tipos_despesa_choices(ativos_apenas=False))


def _tipos_despesa_flags():
    flags = {
        "DESLOCAMENTO": {"exige_km": True, "anexo_opcional": False},
        "PASSAGENS": {"exige_km": False, "anexo_opcional": True},
    }
    try:
        for t in TipoDespesa.objects.all():
            flags[t.codigo] = {
                "exige_km": bool(t.exige_km),
                "anexo_opcional": bool(t.anexo_opcional),
            }
    except Exception:
        pass
    return flags


def _tipo_exige_km(codigo):
    codigo_norm = (codigo or "").strip().upper()
    flags = _tipos_despesa_flags().get(codigo_norm)
    if flags is not None:
        return bool(flags.get("exige_km"))
    return codigo_norm == "DESLOCAMENTO"


def _tipo_anexo_opcional(codigo):
    codigo_norm = (codigo or "").strip().upper()
    flags = _tipos_despesa_flags().get(codigo_norm)
    if flags is not None:
        return bool(flags.get("anexo_opcional"))
    return codigo_norm == "PASSAGENS"


def _contexto_tipos_despesa(incluir_codigos=None):
    choices = list(_tipos_despesa_choices(ativos_apenas=True))
    existentes = {c[0] for c in choices}
    labels = _tipos_despesa_labels()
    for codigo in incluir_codigos or []:
        codigo = (codigo or "").strip()
        if codigo and codigo not in existentes:
            choices.append((codigo, labels.get(codigo, codigo)))
            existentes.add(codigo)
    return {
        "tipos_despesa": choices,
        "tipos_despesa_flags": _tipos_despesa_flags(),
    }


def _slug_codigo_tipo_despesa(nome, pk=None):
    nfkd = unicodedata.normalize("NFKD", nome or "")
    ascii_txt = nfkd.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_txt).strip("_").upper()[:30]
    if not slug:
        slug = "TIPO"
    base = slug
    n = 2
    while True:
        qs = TipoDespesa.objects.filter(codigo=slug)
        if pk:
            qs = qs.exclude(pk=pk)
        if not qs.exists():
            return slug
        suffix = f"_{n}"
        slug = (base[: 30 - len(suffix)] + suffix)
        n += 1


FATOR_REEMBOLSO_KM = Decimal("1.10")


BANCOS_CHOICES_REEMBOLSO = [
    ("", "Selecione..."),
    ("Banco do Brasil", "Banco do Brasil"),
    ("Bradesco", "Bradesco"),
    ("Itaú", "Itaú"),
    ("Santander", "Santander"),
    ("Caixa Econômica Federal", "Caixa Econômica Federal"),
    ("Banco Inter", "Banco Inter"),
    ("Nubank", "Nubank"),
    ("Banco Original", "Banco Original"),
    ("Banrisul", "Banrisul"),
    ("Banco Safra", "Banco Safra"),
    ("BTG Pactual", "BTG Pactual"),
    ("Banco Pan", "Banco Pan"),
    ("Banco Votorantim", "Banco Votorantim"),
    ("Banco C6", "Banco C6"),
    ("Banco Next", "Banco Next"),
    ("Banco Neon", "Banco Neon"),
    ("Banco Digio", "Banco Digio"),
    ("Banco Will", "Banco Will"),
    ("Banco Sofisa", "Banco Sofisa"),
    ("Banco Rendimento", "Banco Rendimento"),
    ("Carteira Digital", "Carteira Digital"),
    ("Outro", "Outro"),
]


def _programas_centro_custo(ativos_apenas=False):
    try:
        qs = Programa.objects.all()
        if ativos_apenas:
            qs = qs.filter(ativo=True)
        nomes = list(qs.order_by("ordem", "nome").values_list("nome", flat=True))
        if nomes or Programa.objects.exists():
            return nomes
    except Exception:
        pass
    return list(
        CentroCusto.objects.exclude(PROGRAMA__isnull=True)
        .exclude(PROGRAMA__exact="")
        .values_list("PROGRAMA", flat=True)
        .distinct()
        .order_by("PROGRAMA")
    )


def _programas_formulario(incluir=None):
    nomes = list(_programas_centro_custo(ativos_apenas=True))
    extra = (incluir or "").strip()
    if extra and extra not in nomes:
        nomes.append(extra)
    return nomes


def _renomear_programa(nome_antigo, nome_novo):
    CentroCusto.objects.filter(PROGRAMA=nome_antigo).update(PROGRAMA=nome_novo)
    SolicitacaoReembolso.objects.filter(centro_custo=nome_antigo).update(centro_custo=nome_novo)
    prefixo = f"{nome_antigo} - "
    prefixo_novo = f"{nome_novo} - "
    for sol in SolicitacaoReembolso.objects.filter(centro_custo__startswith=prefixo):
        sol.centro_custo = prefixo_novo + sol.centro_custo[len(prefixo):]
        sol.save(update_fields=["centro_custo"])
