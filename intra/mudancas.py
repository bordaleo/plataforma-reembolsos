"""O que mudou num pedido, em texto para o histórico: o antes e o depois de cada campo."""
from . import documentos
from .catalogo import _tipos_despesa_labels
from .emails import _moeda
from .formulario import _km_guardado
from .models import campos_do_deposito, SolicitacaoReembolso
from .textos import em_uma_linha


def _linha(campos, nomes):
    tipo, codigo, data, descricao, km, valor = campos
    partes = [
        descricao, nomes.get(tipo, tipo), codigo and f"código {codigo}", data and f"{data:%d/%m/%Y}",
        km is not None and f"{km:.2f} km".replace(".", ","), _moeda(valor),
    ]
    return ", ".join(parte for parte in partes if parte)


def _antes(item, novo=None):
    # Pedido antigo não guardava o km: sem esta conta, ele pareceria mudado só de abrir e enviar.
    # Se o tipo mudou, o km de um não diz nada do outro.
    km = item.km
    if novo and novo["tipo_despesa"] == (item.tipo_despesa or "").strip():
        km = None if novo["km"] is None else _km_guardado(item)
    return (
        (item.tipo_despesa or "").strip(), (item.cod_despesa or "").strip(), item.data_despesa,
        em_uma_linha(item.descricao), km, item.valor,
    )


def _depois(item):
    return (
        item["tipo_despesa"], item["cod_despesa"], item["data_despesa"], em_uma_linha(item["descricao"]),
        item["km"], item["valor"],
    )


def dos_itens(sol, itens, request):
    """Itens trocados, incluídos e retirados, e comprovantes novos. Vazio quando está tudo igual."""
    antigos = {str(posicao): item for posicao, item in enumerate(sol.itens.all())}
    mudancas, nomes = [], _tipos_despesa_labels()
    for item in itens:
        numero = int(item["idx"]) + 1
        antigo = antigos.pop(str(int(item["idx"])), None)
        depois = _depois(item)
        antes = _antes(antigo, item) if antigo else None
        if not antigo:
            mudancas.append(f"Item {numero} incluído: '{_linha(depois, nomes)}'")
        elif antes != depois:
            mudancas.append(f"Item {numero}: '{_linha(antes, nomes)}' → '{_linha(depois, nomes)}'")
        if antigo and f"anexo_{item['idx']}" in request.FILES:
            mudancas.append(f"Comprovante do item {numero} {'trocado' if antigo.anexo else 'incluído'}")
        elif antigo and antigo.anexo and f"remover_anexo_{item['idx']}" in request.POST:
            mudancas.append(f"Comprovante do item {numero} retirado")
    for posicao, antigo in antigos.items():
        mudancas.append(f"Item {int(posicao) + 1} retirado: '{_linha(_antes(antigo), nomes)}'")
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
        # A tela põe pontos e traço no documento ao abrir: contam só as letras e os números.
        return documentos.comparavel(texto) if campo.endswith("_cpf") else em_uma_linha(texto)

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
        conteudo.append(f"Valor total: {_moeda(sol.valor_total)} → {_moeda(valor_total)}")
    conteudo += dos_itens(sol, itens, request)
    if (sol.nome_gestor or "") != dados_pagamento["nome_gestor"]:
        resto.append(de_para("Gestor", sol.nome_gestor, dados_pagamento["nome_gestor"]))
    if (sol.forma_pagamento or "") != dados_pagamento["forma_pagamento"]:
        formas = dict(SolicitacaoReembolso.FORMA_PAGAMENTO_CHOICES)
        antes, depois = sol.forma_pagamento, dados_pagamento["forma_pagamento"]
        resto.append(de_para("Forma de pagamento", formas.get(antes, antes), formas.get(depois, depois)))
    return conteudo, resto + _do_deposito(sol, dados_pagamento)
