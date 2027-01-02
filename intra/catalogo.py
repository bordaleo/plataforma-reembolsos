"""Programas, tipos de despesa e códigos oferecidos nos formulários."""
import re
import unicodedata
from collections import Counter
from functools import wraps

from django.db import connection, OperationalError, transaction
from django.db.models import Case, Count, Value, When

from .models import CentroCusto, Programa, SolicitacaoReembolso, TipoDespesa

MAIOR_ESPERA = 2000  # milésimos de segundo
ESPERA_ESTOURADA = ("55P03", "57014")  # lock_timeout e statement_timeout
OCUPADO = "Há pedidos sendo enviados agora. Tente de novo em instantes."
MAIOR_CENTRO_DE_CUSTO = SolicitacaoReembolso._meta.get_field("centro_custo").max_length


def travar_catalogo(so_ler=False):
    """Uma mudança no catálogo por vez, e nenhuma enquanto um pedido é enviado (`so_ler`: os envios não se esperam).

    Vem antes de todas as outras travas: quem troca o nome de um programa segura também os pedidos dele.
    """
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT pg_advisory_xact_lock{'_shared' if so_ler else ''}(hashtext('intra.catalogo'))")


def _limitar(limite, valor):
    """Vale até o fim da transação."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(f"SET LOCAL {limite} TO {valor}")


def muda_catalogo(tela):
    """A tela inteira numa transação que não fica esperando: enquanto ela espera, ninguém envia pedido.

    Se a espera estoura, nada foi gravado, e a tela roda de novo com `ocupado`, só para devolver o que a pessoa digitou.
    """
    @wraps(tela)
    def com_limite(request, *args, **kwargs):
        try:
            with transaction.atomic():
                if request.method == "POST":
                    _limitar("lock_timeout", MAIOR_ESPERA)
                return tela(request, *args, **kwargs)
        except OperationalError as erro:
            if getattr(erro.__cause__, "pgcode", None) not in ESPERA_ESTOURADA:
                raise
        return tela(request, *args, ocupado=OCUPADO, **kwargs)
    return com_limite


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
                "limite": int(t.limite * 100) if t.limite is not None else None,  # em centavos, para a tela
            }
    except Exception:
        pass
    return flags


def _regras_do_tipo(codigo):
    """Vale o código como está, que é o que a tela usa. Sem ele, o mesmo com outras maiúsculas."""
    codigo, flags = (codigo or "").strip(), _tipos_despesa_flags()
    return flags.get(codigo) or {outro.upper(): regras for outro, regras in flags.items()}.get(codigo.upper(), {})


def _tipo_exige_km(codigo):
    return bool(_regras_do_tipo(codigo).get("exige_km"))


def _tipo_anexo_opcional(codigo):
    return bool(_regras_do_tipo(codigo).get("anexo_opcional"))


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
        qs = TipoDespesa.objects.filter(codigo__iexact=slug)
        if pk:
            qs = qs.exclude(pk=pk)
        if not qs.exists():
            return slug
        suffix = f"_{n}"
        slug = (base[: 30 - len(suffix)] + suffix)
        n += 1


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


def _fora_do_cadastro(nome):
    """Sem nenhum programa cadastrado, vale qualquer nome."""
    nomes = {programa.strip() for programa in _programas_centro_custo()}
    return bool(nomes) and nome not in nomes


def _nomes_de_programas():
    dos_codigos = CentroCusto.objects.exclude(PROGRAMA=None).exclude(PROGRAMA="").values_list("PROGRAMA", flat=True)
    return {*Programa.objects.values_list("nome", flat=True), *dos_codigos.distinct()}


def _centros_dos_pedidos():
    return list(SolicitacaoReembolso.objects.order_by().values_list("centro_custo", flat=True).distinct())


def _dono_do_centro(centro, nomes):
    """O programa do pedido: o nome mais comprido igual ao centro de custo ou ao começo dele, em "Programa - complemento"."""
    partes = centro.split(" - ")
    comecos = (" - ".join(partes[:quantas]) for quantas in range(len(partes), 0, -1))
    return next((nome for nome in comecos if nome in nomes), None)


def _programa_tem_pedidos(nome):
    nomes = _nomes_de_programas()
    return any(_dono_do_centro(centro, nomes) == nome for centro in _centros_dos_pedidos())


def avisos_de_programas_novos(novos):
    """Quantos pedidos passam a contar para cada programa novo, e de quem eram. Chame antes de gravar os programas."""
    antes, passam = _nomes_de_programas(), Counter()
    depois = antes | set(novos)
    pedidos = SolicitacaoReembolso.objects.exclude(status=SolicitacaoReembolso.STATUS_RASCUNHO).order_by()
    for centro, quantos in pedidos.values_list("centro_custo").annotate(Count("pk")):
        dono, novo = _dono_do_centro(centro, antes), _dono_do_centro(centro, depois)
        if novo != dono:
            passam[novo, dono or ""] += quantos
    avisos = []
    for (novo, dono), quantos in sorted(passam.items()):
        um = quantos == 1
        de = f'de "{dono}"' if dono else f"que não {'era' if um else 'eram'} de nenhum programa cadastrado"
        avisos.append(f'{quantos} pedido{"" if um else "s"} {de} {"passa" if um else "passam"} a contar para "{novo}".')
    return avisos


def _renomear_programa(antigo, novo):
    """Leva os códigos e os pedidos do programa para o nome novo. Devolve por que não pode, sem mudar nada, ou vazio.

    Roda com o catálogo travado, antes de gravar o programa.
    """
    nomes, trocas = _nomes_de_programas(), {}
    outros = {nome.strip().casefold() for nome in nomes if nome.strip() != antigo.strip()}
    if novo.casefold() in outros:  # a tela já recusou o nome igual em Programa: sobra o dos códigos ou o gravado com espaço
        return f'O nome "{novo}" já está em uso em outro programa ou nos códigos do orçamento. Escolha outro.'
    depois = nomes - {antigo} | {novo}
    for centro in _centros_dos_pedidos():
        dono = _dono_do_centro(centro, nomes)
        if dono is None:
            continue
        fica, dono_certo = centro, dono
        if dono == antigo:
            fica, dono_certo = novo + centro[len(antigo):], novo
            trocas[centro] = fica
            if len(fica) > MAIOR_CENTRO_DE_CUSTO:
                return (
                    f'Há pedidos em "{centro}", que com o nome novo passaria de {MAIOR_CENTRO_DE_CUSTO} letras. '
                    "Escolha um nome mais curto."
                )
        if _dono_do_centro(fica, depois) != dono_certo:
            return f'Com o nome novo, os pedidos de "{centro}" se misturariam aos de outro programa. Escolha outro nome.'
    pedidos = SolicitacaoReembolso.objects.filter(centro_custo__in=trocas)
    _limitar("statement_timeout", MAIOR_ESPERA)  # o lock_timeout recomeça a cada linha presa
    CentroCusto.objects.filter(PROGRAMA=antigo).update(PROGRAMA=novo)
    list(pedidos.select_for_update(no_key=True).order_by("pk").values_list("pk"))  # na ordem de quem trava vários
    _limitar("statement_timeout", "DEFAULT")  # gravar muitos pedidos pode demorar, e já não espera ninguém
    if trocas:
        pedidos.update(centro_custo=Case(*(When(centro_custo=de, then=Value(para)) for de, para in trocas.items())))
    return ""
