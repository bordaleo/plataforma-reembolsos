"""O que mudou num pedido, em texto para o histórico: o antes e o depois de cada campo."""
import re

from .formulario import _km_guardado
from .models import campos_do_deposito


def _sem_quebras(texto):
    """O campo de uma linha do navegador tira as quebras; sem isto, um texto antigo pareceria mudado."""
    return " ".join(re.sub(r"[\r\n]", "", texto or "").split())


def _linha(campos):
    tipo, codigo, data, descricao, km, valor = campos
    partes = [
        descricao, tipo, codigo and f"código {codigo}", data and f"{data:%d/%m/%Y}",
        km is not None and f"{km:.2f} km", f"R$ {valor:.2f}",
    ]
    return ", ".join(parte for parte in partes if parte)


def _antes(item, com_km):
    # Pedido antigo não guardava o km: sem esta conta, ele pareceria mudado só de abrir e enviar.
    km = _km_guardado(item) if com_km else None
    return (
        (item.tipo_despesa or "").strip(), (item.cod_despesa or "").strip(), item.data_despesa,
        _sem_quebras(item.descricao), km, item.valor,
    )


def _depois(item):
    return (
        item["tipo_despesa"], item["cod_despesa"], item["data_despesa"], _sem_quebras(item["descricao"]),
        item["km"], item["valor"],
    )


def dos_itens(sol, itens, request):
    """Itens trocados, incluídos e retirados, e comprovantes novos. Vazio quando está tudo igual."""
    antigos = {str(posicao): item for posicao, item in enumerate(sol.itens.all())}
    mudancas = []
    for item in itens:
        numero = int(item["idx"]) + 1
        antigo = antigos.pop(str(int(item["idx"])), None)
        depois = _depois(item)
        antes = _antes(antigo, item["km"] is not None) if antigo else None
        if not antigo:
            mudancas.append(f"Item {numero} incluído: '{_linha(depois)}'")
        elif antes != depois:
            mudancas.append(f"Item {numero}: '{_linha(antes)}' → '{_linha(depois)}'")
        if antigo and f"anexo_{item['idx']}" in request.FILES:
            mudancas.append(f"Comprovante do item {numero} {'trocado' if antigo.anexo else 'incluído'}")
    for posicao, antigo in antigos.items():
        mudancas.append(f"Item {int(posicao) + 1} retirado: '{_linha(_antes(antigo, antigo.km is not None))}'")
    return mudancas


NOMES_DO_DEPOSITO = {
    "pix_chave": "chave PIX", "pix_banco": "banco", "pix_cpf": "CPF/CNPJ",
    "transf_banco": "banco", "transf_agencia": "agência", "transf_conta_tipo": "tipo de conta",
    "transf_conta_numero": "conta", "transf_cpf": "CPF/CNPJ",
}


def _do_deposito(sol, dados):
    """Quais campos do destino do dinheiro mudaram. Só os nomes: o histórico não guarda chave nem conta."""
    forma = dados["forma_pagamento"]
    if (sol.forma_pagamento or "") != forma:
        return []  # a linha da forma já diz que o destino mudou

    def valor(campo, texto):
        # A tela põe pontos e traço no CPF ao abrir: contam só os números.
        return re.sub(r"\D", "", texto or "") if campo.endswith("_cpf") else _sem_quebras(texto)

    nomes = [
        NOMES_DO_DEPOSITO[campo] for campo in campos_do_deposito(forma, dados["transf_banco"])
        if valor(campo, getattr(sol, campo)) != valor(campo, dados[campo])
    ]
    return [f"Destino do pagamento mudou ({', '.join(nomes)})"] if nomes else []


def do_pedido(sol, centro_custo, itens, valor_total, dados_pagamento, request):
    """Separa o que o gestor aprova (centro de custo, valor, itens e comprovantes) do resto."""
    def de_para(nome, antes, depois):
        return f"{nome}: '{antes or '—'}' → '{depois or '—'}'"

    conteudo, resto = [], []
    if (sol.centro_custo or "").strip() != centro_custo:
        conteudo.append(de_para("Centro de custo", sol.centro_custo, centro_custo))
    if sol.valor_total != valor_total:
        conteudo.append(f"Valor total: R$ {sol.valor_total:.2f} → R$ {valor_total:.2f}")
    conteudo += dos_itens(sol, itens, request)
    if (sol.nome_gestor or "") != dados_pagamento["nome_gestor"]:
        resto.append(de_para("Gestor", sol.nome_gestor, dados_pagamento["nome_gestor"]))
    if (sol.forma_pagamento or "") != dados_pagamento["forma_pagamento"]:
        resto.append(de_para("Forma de pagamento", sol.forma_pagamento, dados_pagamento["forma_pagamento"]))
    return conteudo, resto + _do_deposito(sol, dados_pagamento)
