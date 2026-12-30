"""O mesmo comprovante em mais de uma despesa: o mesmo arquivo, ou a mesma nota em outro arquivo.

Só avisa. Uma nota pode ser dividida de propósito, e quem decide é quem aprova.
"""
import hashlib
import re
from collections import defaultdict

from django.db.models import Count, Min, Q

from . import comprovantes, leitura_pdf, nota
from .models import ItemReembolso, SolicitacaoReembolso as S
from .pessoas import nome_de
from .textos import MAIS_CITADOS, quais

ESTE, ESTA_NOTA = "Este comprovante", "A nota fiscal deste comprovante"
NOTA_REPETIDA = "A mesma nota fiscal aparece também"
MAIS_NOMES = 5
SEGUNDOS_PARA_LER = 5  # todas as notas de um envio
DIGITAL = re.compile(r"[0-9a-f]{64}")


def digital(conteudo):
    return hashlib.sha256(conteudo).hexdigest()


def ler(request, itens):
    """Lê os comprovantes novos e põe o resultado em cada item, em `lida`: (marca do arquivo, nota).

    Antes da transação: muitos XML somados levam segundos, e as travas do banco parariam os outros. Quando o prazo acaba,
    resta comparar os arquivos.
    """
    conta = leitura_pdf.Conta(SEGUNDOS_PARA_LER)
    for item in itens:
        arquivo = request.FILES.get(f"anexo_{item['idx']}")
        if arquivo and arquivo.size <= comprovantes.MAIOR_ARQUIVO_MB * 1024 * 1024:  # o maior é recusado
            arquivo.seek(0)
            conteudo = arquivo.read()
            arquivo.seek(0)
            item["lida"] = digital(conteudo), nota.Nota() if conta.acabou() else nota.ler(conteudo)


def _iguais(digitais, chaves):
    return Q(digital__in=digitais - {""}) | Q(chave_nota__in=chaves - {""})


def _que_valem():
    """Itens dos pedidos que valem: rascunho não foi pedido, e rejeitado não será pago."""
    return ItemReembolso.objects.exclude(
        Q(solicitacao__status=S.STATUS_RASCUNHO)
        | Q(solicitacao__status_gestor=S.STATUS_REJEITADO)
        | Q(solicitacao__status_gestor_admin=S.STATUS_REJEITADO)
    )


def _pedidos_com(digital_do_arquivo, chave, itens):
    """Os números dos pedidos com o mesmo arquivo e os dos que só têm a mesma nota, em outro XML."""
    pedidos = itens.order_by().values_list("solicitacao_id", flat=True).distinct()
    arquivo = set(pedidos.filter(digital=digital_do_arquivo)) if digital_do_arquivo else set()
    return sorted(arquivo), sorted(set(pedidos.filter(chave_nota=chave)) - arquivo) if chave else []


def para_quem_pede(user, digital_do_arquivo, chave, pedido=None):
    """O aviso na tela do pedido, ou vazio. O pedido de outra pessoa não é citado pelo número."""
    itens = _que_valem().exclude(solicitacao=pedido)
    arquivo, so_nota = _pedidos_com(digital_do_arquivo, chave, itens.filter(solicitacao__user=user))
    for o_que, meus in ((ESTE, arquivo), (ESTA_NOTA, so_nota)):
        if meus:
            onde = "em outros pedidos seus" if len(meus) > 1 else "em outro pedido seu"
            return f"{o_que} já está {onde}: {quais(meus)}."
    for o_que, iguais in ((ESTE, _iguais({digital_do_arquivo}, set())), (ESTA_NOTA, _iguais(set(), {chave}))):
        if itens.filter(iguais).exists():
            return f"{o_que} já está no pedido de outra pessoa."
    return ""


def _nos_pedidos(pedidos, com_nomes):
    """"no pedido #3 (Ana)". Cita os primeiros e diz quantos faltam."""
    s = "s" if len(pedidos) > 1 else ""
    texto = f"no{s} pedido{s} {quais(pedidos)}"
    if not com_nomes or not pedidos:
        return texto
    citados = S.objects.filter(pk__in=pedidos[:MAIS_CITADOS]).select_related("user__perfil_solicitante")
    pessoas = {pedido.user_id: nome_de(pedido.user) for pedido in citados}
    de = sorted(set(pessoas.values()))[:MAIS_NOMES]
    todas = len(pessoas)
    if len(pedidos) > MAIS_CITADOS:
        todas = S.objects.filter(pk__in=pedidos).order_by().values("user_id").distinct().count()
    faltam = todas - sum(nome in de for nome in pessoas.values())
    resto = f" e mais {faltam} pessoa{'s' if faltam > 1 else ''}" if faltam else ""
    return f"{texto} ({', '.join(de)}{resto})"


def _aviso(arquivo, so_nota, com_nomes, aqui=(), nota_aqui=()):
    """`arquivo` e `so_nota`: números de pedidos. `aqui` e `nota_aqui`: números dos outros itens deste pedido."""
    frases = []
    for comeco, pedidos, itens in (("O mesmo comprovante também está", arquivo, aqui), (NOTA_REPETIDA, so_nota, nota_aqui)):
        partes = [_nos_pedidos(pedidos, com_nomes)] if pedidos else []
        if itens:
            resto = f" e mais {len(itens) - MAIS_CITADOS}" if len(itens) > MAIS_CITADOS else ""
            partes.append(f"neste pedido, item {', '.join(map(str, itens[:MAIS_CITADOS]))}{resto}")
        if partes:
            frases.append(f"{comeco} {' e '.join(partes)}.")
    return " ".join(frases)


def para_o_financeiro(digital_do_arquivo, chave, pedido):
    """O aviso em Modificar: o pedido não é de quem está na tela."""
    return _aviso(*_pedidos_com(digital_do_arquivo, chave, _que_valem().exclude(solicitacao=pedido)), com_nomes=True)


def _pares_fora(sol, digitais, chaves):
    """(marca, chave, pedido) dos outros pedidos. Centenas de despesas iguais no mesmo pedido voltam uma vez só."""
    fora = _que_valem().exclude(solicitacao=sol).filter(_iguais(digitais, chaves))
    return fora.order_by().values_list("digital", "chave_nota", "solicitacao_id").distinct()


def do_pedido(sol, itens, com_nomes):
    """{pk do item: aviso} para quem decide. `com_nomes`: o financeiro vê também de quem é o outro pedido."""
    digitais, chaves = {i.digital for i in itens}, {i.chave_nota for i in itens}
    if not any(digitais | chaves):
        return {}
    com_arquivo, com_nota, itens_com_arquivo, itens_com_nota = (defaultdict(set) for _ in range(4))
    for do_arquivo, chave, pedido in _pares_fora(sol, digitais, chaves):
        com_arquivo[do_arquivo].add(pedido)
        com_nota[chave].add(pedido)
    for numero, item in enumerate(itens, 1):
        itens_com_arquivo[item.digital].add(numero)
        itens_com_nota[item.chave_nota].add(numero)
    for por_marca in (com_arquivo, com_nota, itens_com_arquivo, itens_com_nota):
        por_marca.pop("", None)

    avisos, prontos = {}, {}
    for numero, item in enumerate(itens, 1):
        marcas = item.digital, item.chave_nota
        if marcas not in prontos:
            arquivo = com_arquivo.get(item.digital, set())
            so_nota = com_nota.get(item.chave_nota, set()) - arquivo
            prontos[marcas] = _aviso(sorted(arquivo), sorted(so_nota), com_nomes)
        aqui = itens_com_arquivo.get(item.digital, set())
        nota_aqui = itens_com_nota.get(item.chave_nota, set()) - aqui
        frases = [prontos[marcas], _aviso([], [], False, sorted(aqui - {numero}), sorted(nota_aqui))]
        if any(frases):
            avisos[item.pk] = " ".join(filter(None, frases))
    return avisos


def marcar(pedidos):
    """Põe `repetido` em cada pedido da lista. O banco responde uma linha para cada marca, por mais que ela se repita."""
    da_lista = ItemReembolso.objects.filter(solicitacao__in=pedidos).order_by()
    marcas = list(da_lista.values_list("solicitacao_id", "digital", "chave_nota").distinct())
    com = set()
    for campo, posicao in (("digital", 1), ("chave_nota", 2)):
        procuradas = {marca[posicao] for marca in marcas} - {""}
        onde = {
            marca: (vezes, pedido) for marca, vezes, pedido in _que_valem().filter(**{f"{campo}__in": procuradas}).order_by()
            .values(campo).annotate(vezes=Count("pk"), pedido=Min("solicitacao_id")).values_list(campo, "vezes", "pedido")
        }
        for marca in marcas:
            vezes, pedido = onde.get(marca[posicao], (0, marca[0]))
            if vezes > 1 or pedido != marca[0]:  # uma vez só, e em outro: o da lista é um rejeitado
                com.add(marca[0])
    for pedido in pedidos:
        pedido.repetido = pedido.pk in com
