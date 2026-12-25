"""O que mudou num pedido, em texto para o histórico: o antes e o depois de cada campo."""
from .formulario import _km_guardado


def _linha(tipo, codigo, data, descricao, km, valor):
    partes = [
        descricao, tipo, codigo and f"código {codigo}", data and f"{data:%d/%m/%Y}",
        km is not None and f"{km:.2f} km", f"R$ {valor:.2f}",
    ]
    return ", ".join(parte for parte in partes if parte)


def _antes(item, com_km):
    # Pedido antigo não guardava o km: sem esta conta, ele pareceria mudado só de abrir e enviar.
    km = _km_guardado(item) if com_km else item.km
    descricao = " ".join((item.descricao or "").split())
    return _linha(item.tipo_despesa, item.cod_despesa, item.data_despesa, descricao, km, item.valor)


def _depois(item):
    descricao = " ".join(item["descricao"].split())
    return _linha(
        item["tipo_despesa"], item["cod_despesa"], item["data_despesa"], descricao, item["km"], item["valor"]
    )


def dos_itens(sol, itens, request):
    """Itens trocados, incluídos e retirados, e comprovantes novos. Vazio quando está tudo igual."""
    antigos = {str(posicao): item for posicao, item in enumerate(sol.itens.all())}
    mudancas = []
    for item in itens:
        numero = int(item["idx"]) + 1
        antigo = antigos.pop(str(int(item["idx"])), None)
        depois = _depois(item)
        antes = _antes(antigo, item["km"] is not None) if antigo else ""
        if not antigo:
            mudancas.append(f"Item {numero} incluído: '{depois}'")
        elif antes != depois:
            mudancas.append(f"Item {numero}: '{antes}' → '{depois}'")
        if antigo and f"anexo_{item['idx']}" in request.FILES:
            mudancas.append(f"Comprovante do item {numero} trocado")
    for posicao, antigo in antigos.items():
        mudancas.append(f"Item {int(posicao) + 1} retirado: '{_antes(antigo, False)}'")
    return mudancas


def do_pedido(sol, centro_custo, itens, valor_total, dados_pagamento, request):
    """Separa o que o gestor aprova (centro de custo, valor, itens e comprovantes) do resto."""
    def de_para(nome, antes, depois):
        return f"{nome}: '{antes or '—'}' → '{depois or '—'}'"

    conteudo, resto = [], []
    if sol.centro_custo != centro_custo:
        conteudo.append(de_para("Centro de custo", sol.centro_custo, centro_custo))
    if sol.valor_total != valor_total:
        conteudo.append(f"Valor total: R$ {sol.valor_total:.2f} → R$ {valor_total:.2f}")
    conteudo += dos_itens(sol, itens, request)
    if (sol.nome_gestor or "") != dados_pagamento["nome_gestor"]:
        resto.append(de_para("Gestor", sol.nome_gestor, dados_pagamento["nome_gestor"]))
    if (sol.forma_pagamento or "") != dados_pagamento["forma_pagamento"]:
        resto.append(de_para("Forma de pagamento", sol.forma_pagamento, dados_pagamento["forma_pagamento"]))
    return conteudo, resto
