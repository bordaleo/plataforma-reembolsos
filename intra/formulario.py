"""Leitura e gravação do formulário de reembolso."""
import logging
import re
import time
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.urls import reverse
from django.utils import timezone

from . import comprovantes, documentos, empresa, gestores, protecao
from .arquivos import da_pagina
from .catalogo import (
    _contexto_tipos_despesa,
    _fora_do_cadastro,
    _programas_formulario,
    _tipo_anexo_opcional,
    _tipo_exige_km,
    BANCOS_CHOICES_REEMBOLSO,
    MAIOR_CENTRO_DE_CUSTO,
    _tipos_despesa_labels,
)
from .forms import EmailQueRecebe
from .models import campos_do_deposito, CentroCusto, ItemReembolso, PerfilSolicitante, SolicitacaoReembolso, TipoDespesa, VALOR_KM_PADRAO
from .situacao import _get_status_descritivo, escolhas_sem_repetir_pessoa, STATUS_ADMIN_CHOICES
from .textos import (
    banco_sem_nome, CARTEIRA, chave_de_pagamento, erro_da_chave_da_carteira, FALTA_A_CHAVE, FALTA_O_BANCO, MAIOR_CONTA, moeda,
    nome_do_banco, nome_visivel,
)

logger = logging.getLogger(__name__)
DEMORADO = 5  # segundos para abrir os comprovantes de um envio
ZERO = Decimal("0.00")
MAIS_DESPESAS = 100  # num pedido. Quem mudar confere os dois DATA_UPLOAD_MAX_NUMBER do settings
PRIMEIRA_DATA = date(2000, 1, 1)
# O que cabe nas colunas do banco.
MAIOR_VALOR = Decimal("9999999999.99")
MAIOR_KM = Decimal("99999999.99")
MAIOR_TEXTO = {
    campo: ItemReembolso._meta.get_field(campo).max_length for campo in ("tipo_despesa", "cod_despesa", "descricao")
}
NOME_DO_TEXTO = {"tipo_despesa": "tipo de despesa", "cod_despesa": "código no orçamento", "descricao": "descrição"}


class ComprovanteNaoGuardado(Exception):
    """O lugar dos arquivos não respondeu, e nada do pedido foi gravado."""


def _coletar_indices_itens_post(request):
    indices = set()
    for key in list(request.POST.keys()) + list(request.FILES.keys()):
        for prefix in ("valor_", "tipo_despesa_", "descricao_", "data_despesa_", "cod_despesa_", "anexo_", "km_"):
            if key.startswith(prefix):
                suffix = key[len(prefix):]
                if re.fullmatch("[0-9]{1,6}", suffix):  # a tela usa números pequenos
                    indices.add(suffix)
    return sorted(indices, key=lambda x: int(x))


def _ler_decimal(texto, nome, maior, casas_com_ponto="{1,2}"):
    """Número com duas casas. "1.234" é recusado: pode ser milhar ou decimal, e a máscara da tela sempre manda vírgula."""
    if not re.fullmatch(rf"([0-9]+|[0-9]{{1,3}}(\.[0-9]{{3}})+),[0-9]+|[0-9]+(\.[0-9]{casas_com_ponto})?", texto):
        raise ValueError(f"{nome} inválido. Use o formato 1.234,56.")
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    try:
        numero = _duas_casas(Decimal(texto))
    except InvalidOperation:  # dígitos demais
        numero = None
    if numero is None or numero > maior:
        raise ValueError(f"{nome} grande demais.")
    return numero


def _duas_casas(numero):
    return numero.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _ler_valor_e_km(request, idx, tipo, rascunho, valor_km):
    """Valor e km do item. No tipo que usa km, o valor é calculado aqui e o que veio da tela é ignorado."""
    usa_km = _tipo_exige_km(tipo)
    valor_da_tela = request.POST.get(f"valor_{idx}", "").strip()
    texto = request.POST.get(f"km_{idx}", "").strip() if usa_km else valor_da_tela
    if not texto:
        # Valor sem km: o tipo passou a usar km com a tela aberta. O valor não é guardado, e a pessoa é avisada.
        if rascunho and not (usa_km and re.search("[1-9]", valor_da_tela)):
            return ZERO, None
        raise ValueError("informe os quilômetros." if usa_km else "informe o valor.")
    if not usa_km:
        return _ler_decimal(texto, "valor", MAIOR_VALOR), None
    # Quem escreve o km é o script, sempre com ponto decimal e, numa página antiga, com mais de duas casas.
    km = _ler_decimal(texto, "km", MAIOR_KM, casas_com_ponto="+")
    return _duas_casas(km * valor_km), km


def _parse_item_reembolso_post(request, idx, numero, valor_km, rascunho=False, tem_comprovante=False):
    """O item como foi enviado, com o `erro` de tipo, valor ou km. None se a linha está vazia e sem comprovante."""
    campos = ("tipo_despesa", "cod_despesa", "descricao", "data_despesa", "valor", "km")
    textos = {campo: request.POST.get(f"{campo}_{idx}", "").strip() for campo in campos}
    if not any(textos.values()) and f"anexo_{idx}" not in request.FILES and not tem_comprovante:
        return None

    tipo, cod_despesa = textos["tipo_despesa"], textos["cod_despesa"]
    if cod_despesa == "Outro":
        cod_despesa = request.POST.get(f"cod_despesa_outro_{idx}", "").strip() or cod_despesa
    try:
        data_despesa = datetime.strptime(textos["data_despesa"], "%Y-%m-%d").date()
    except ValueError:
        data_despesa = None
    textos = {"tipo_despesa": tipo, "cod_despesa": cod_despesa, "descricao": textos["descricao"], "data": textos["data_despesa"]}
    longos = [campo for campo, maior in MAIOR_TEXTO.items() if len(textos[campo]) > maior]

    valor, km, erro = ZERO, None, ""
    try:
        if not tipo and not rascunho:
            raise ValueError("escolha o tipo de despesa.")
        if longos and not rascunho:
            raise ValueError(f"{NOME_DO_TEXTO[longos[0]]}: use até {MAIOR_TEXTO[longos[0]]} caracteres.")
        if textos["data"] and not data_despesa and not rascunho:
            raise ValueError("a data da despesa não existe.")
        valor, km = _ler_valor_e_km(request, idx, tipo, rascunho, valor_km)
    except ValueError as e:
        erro = f"Item {numero}: {e}"
    return {
        "idx": idx,
        "numero": numero,
        **{campo: textos[campo][:maior] for campo, maior in MAIOR_TEXTO.items()},
        "data_despesa": data_despesa,
        "valor": valor,
        "km": km,
        "erro": erro,
    }


def _parse_itens_reembolso_post(request, rascunho=False, sol=None):
    guardados, valor_km = _anexos_atuais(sol, request) if sol else {}, empresa.valor_do_km(sol)
    linhas = [
        _parse_item_reembolso_post(request, idx, numero, valor_km, rascunho, tem_comprovante=int(idx) in guardados)
        for numero, idx in enumerate(_coletar_indices_itens_post(request), 1)
    ]
    itens_dados = [item for item in linhas if item]
    return itens_dados, sum((item["valor"] for item in itens_dados), ZERO)


def _mais_despesas(sol):
    """Quantas despesas cabem. O pedido antigo que já passa do limite continua editável, mas não cresce."""
    return max(MAIS_DESPESAS, sol.itens.count() if sol else 0)


def _aviso_de_despesas(sol):
    return f"Este pedido aceita até {_mais_despesas(sol)} despesas. Coloque as outras em um novo pedido."


def _erros_da_quantidade(itens, sol=None):
    return [_aviso_de_despesas(sol)] if len(itens) > _mais_despesas(sol) else []


def _aviso_do_tamanho(maior):
    return (
        f"Os comprovantes deste pedido podem somar até {maior // 1024 ** 2} MB. Envie arquivos menores ou coloque parte "
        "das despesas em um novo pedido."
    )


def _erros_do_tamanho(request, itens, sol=None):
    """Os comprovantes novos e os que ficam, somados. O pedido antigo que já passa do limite continua editável, mas não cresce."""
    novos = {item["idx"]: request.FILES[f"anexo_{item['idx']}"].size for item in itens if f"anexo_{item['idx']}" in request.FILES}
    if not novos:
        return []
    guardados = _tamanhos_guardados(sol, da_pagina(request)) if sol else {}
    continuam = _anexos_atuais(sol, request) if sol else {}
    ficam = [
        guardados.get(int(item["idx"]), 0) for item in itens
        if f"anexo_{item['idx']}" not in request.FILES and int(item["idx"]) in continuam
    ]
    maior = max(comprovantes.MAIOR_PEDIDO_MB * 1024 ** 2, sum(guardados.values()))
    # O que repõe um comprovante perdido ou sem medida não conta: o pedido pode já ter passado do limite com ele.
    sem_medida = {str(idx) for idx, item in enumerate(sol.itens.all() if sol else ()) if item.anexo and idx not in guardados}
    contam = [tamanho for idx, tamanho in novos.items() if idx not in sem_medida]
    return [_aviso_do_tamanho(maior)] if sum(contam) + sum(ficam) > maior else []


def _tamanhos_guardados(sol, seguidos):
    """{posição do item: bytes do comprovante}. O que não dá para medir agora fica fora: não pode impedir o envio."""
    tamanhos = {}
    for idx, item in enumerate(sol.itens.all()):
        if item.anexo and not seguidos.segue(item.anexo.storage):
            break
        try:
            if item.anexo:
                tamanhos[idx] = item.anexo.size - protecao.A_MAIS
        except FileNotFoundError:
            continue
        except Exception as erro:
            logger.exception("Não deu para medir os comprovantes da solicitação #%s", sol.pk)
            seguidos.falhou(erro)
            break  # o lugar dos arquivos não responde: perguntar por todos prenderia a página
    return tamanhos


def _erros_dos_tipos(itens, sol=None):
    """Tipo que não está no catálogo, onde nenhum limite valeria. O pedido já enviado pode manter o que tinha.

    O rascunho não: ele aceita qualquer tipo, e por isso o dele é conferido no envio.
    """
    conhecidos = {codigo.upper() for codigo in _tipos_despesa_labels()}
    if sol and sol.status != SolicitacaoReembolso.STATUS_RASCUNHO:
        conhecidos |= {item.tipo_despesa.strip().upper() for item in sol.itens.all()}
    return [
        f"Item {item['numero']}: este tipo de despesa não está no catálogo. Escolha outro." for item in itens
        if item["tipo_despesa"] and item["tipo_despesa"].upper() not in conhecidos
    ]


def _erros_dos_limites(itens, guardados=()):
    """Despesa acima do limite do tipo dela. `guardados`: na edição do financeiro, a que já estava acima pode ficar."""
    tipos = {t.codigo: t for t in TipoDespesa.objects.all()}
    outra_caixa = {codigo.upper(): t for codigo, t in tipos.items()}

    def tipo_de(codigo):  # vale o código como está; sem ele, o mesmo com outras maiúsculas
        return tipos.get(codigo) or outra_caixa.get(codigo.upper())

    antigos = sorted(((tipo_de(i.tipo_despesa.strip()), i.valor) for i in guardados), key=lambda antigo: antigo[1])
    erros = []
    for item in sorted(itens, key=lambda item: item["valor"], reverse=True):
        tipo = tipo_de(item["tipo_despesa"])
        if not tipo or tipo.limite is None or item["valor"] <= tipo.limite:
            continue
        # Cada uma das antigas vale para uma só, para o mesmo valor ou um menor.
        igual = next((antigo for antigo in antigos if antigo[0] == tipo and antigo[1] >= item["valor"]), None)
        if igual:
            antigos.remove(igual)
        else:
            erros.append((item["numero"], f"Item {item['numero']}: {tipo.nome} aceita até {moeda(tipo.limite)} por despesa."))
    return [erro for _, erro in sorted(erros)]


def _manter_valor_sem_mudanca(request, itens, sol):
    """Na edição pelo financeiro, item com o mesmo km e o mesmo valor fica como foi aprovado.

    Sem isto, um valor calculado por outra regra mudaria só de abrir e salvar. O par vem do
    conteúdo, não da posição: tirar ou trocar itens de lugar não leva o valor de um para outro.
    """
    guardados = list(sol.itens.all())
    for item in itens:
        if item["km"] is None:
            continue
        igual = next((
            i for i in guardados
            if (i.tipo_despesa, _km_guardado(i)) == (item["tipo_despesa"], item["km"])
            and _valor_da_tela(request, item) == i.valor
        ), None)
        if igual:
            guardados.remove(igual)
            item["valor"], item["km"] = igual.valor, igual.km
    return sum((item["valor"] for item in itens), ZERO)


def _manter_centavo_do_km(itens, sol):
    """No reenvio, item antigo sem km guardado e com o mesmo km da tela fica com o valor que tinha.

    A tela tira o km do valor, e nem todo valor volta igual da conta: mudaria um centavo sem ninguém mexer.
    """
    antigos = list(sol.itens.all())
    for item in itens:
        posicao = int(item["idx"])
        antigo = antigos[posicao] if posicao < len(antigos) else None
        if (
            antigo and antigo.km is None and item["km"] is not None
            and (antigo.tipo_despesa, _km_guardado(antigo)) == (item["tipo_despesa"], item["km"])
            and item["valor"] != antigo.valor
        ):
            item["valor"], item["km"] = antigo.valor, None
    return sum((item["valor"] for item in itens), ZERO)


def _valor_da_tela(request, item):
    """Só para reconhecer o item. O valor gravado sai do banco ou da conta do km."""
    try:
        return _ler_decimal(request.POST.get(f"valor_{item['idx']}", "").strip(), "valor", MAIOR_VALOR)
    except ValueError:
        return None


def _km_guardado(item):
    """Pedidos antigos não guardavam o km: ele sai do valor, como na tela."""
    return item.km if item.km is not None else _duas_casas(item.valor / item.solicitacao.valor_km)


def _erros_dos_valores(itens):
    erros = [item["erro"] for item in itens if item["erro"]]
    if sum(item["valor"] for item in itens) > MAIOR_VALOR:
        erros.append("O valor total do pedido é grande demais.")
    return erros


def _km_mudou(request, itens, valor_km):
    """O valor do km foi trocado com a tela aberta: o total que a pessoa viu não é o que seria gravado."""
    da_tela = request.POST.get("valor_km") or f"{VALOR_KM_PADRAO:.2f}"  # página aberta antes desta regra existir
    if da_tela == f"{valor_km:.2f}" or all(item["km"] is None for item in itens):
        return []
    return [f"O valor do km mudou para {moeda(valor_km)}. Confira o novo total."]


def _erros_das_datas(itens, sol=None):
    """Só das datas novas: um pedido antigo com data estranha continua podendo ser corrigido.

    O rascunho aceita qualquer data, e por isso a dele é conferida no envio.
    """
    enviado = sol and sol.status != SolicitacaoReembolso.STATUS_RASCUNHO
    guardadas = {i.data_despesa for i in sol.itens.all()} if enviado else set()
    # A tela usa o dia do computador da pessoa, que pode estar um à frente do servidor.
    ultima = timezone.localdate() + timedelta(days=1)
    return [
        f"Item {item['numero']}: confira a data da despesa." for item in itens
        if item["data_despesa"] and item["data_despesa"] not in guardadas
        and not PRIMEIRA_DATA <= item["data_despesa"] <= ultima
    ]


def _comprovantes_recusados(request, itens, guardados=None):
    """{campo do arquivo: aviso} dos comprovantes que o documento não conseguiria mostrar.

    `guardados`: os que o pedido já tem, por posição. Entram no tempo só se os novos forem demorados: o pedido montado
    em mais de um envio passaria em cada um, e o documento, com todos juntos, não ficaria pronto.
    """
    recusados, conta, tempos = {}, comprovantes.conta_do_envio(), []
    for item in itens:
        campo = f"anexo_{item['idx']}"
        if campo not in request.FILES:
            continue
        antes = time.monotonic()
        erro = comprovantes.erro_do_arquivo(request.FILES[campo], conta)
        if erro:
            recusados[campo] = f"Comprovante do item {item['numero']}: {erro}"
        else:
            tempos.append((time.monotonic() - antes, item["numero"], campo))
    if sum(tempo for tempo, *_ in tempos) < DEMORADO:
        return recusados
    _, numero, campo = max(tempos)
    seguidos = da_pagina(request)
    na_tela = {int(item["idx"]) for item in itens}
    for idx, anexo in (guardados or {}).items():
        if idx not in na_tela or f"anexo_{idx}" in request.FILES:
            continue
        if not seguidos.segue(anexo.storage):
            break
        try:
            with anexo.open("rb") as arquivo:
                comprovantes.conferir(arquivo.read(), conta)
        except comprovantes.Demorou as erro:
            recusados[campo] = f"Comprovante do item {numero}: {erro}"
            break
        except Exception as erro:
            seguidos.falhou(erro)  # o que já foi guardado não impede o envio
    return recusados


def _capturar_dados_pagamento_post(request):
    forma_pagamento = request.POST.get("forma_pagamento", "").strip()
    pix_chave = chave_de_pagamento(request.POST.get("pix_chave"))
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
            transf_banco = nome_do_banco(transf_banco_outro)
    transf_agencia = request.POST.get("transf_agencia", "").strip()
    transf_conta_tipo = request.POST.get("transf_conta_tipo", "").strip()
    transf_conta_numero = request.POST.get("transf_conta_numero", "").strip()
    if transf_banco == CARTEIRA:
        transf_conta_numero = chave_de_pagamento(request.POST.get("transf_carteira_digital"))
    transf_cpf = request.POST.get("transf_cpf", "").strip()
    nome_gestor = EmailQueRecebe().to_python(request.POST.get("nome_gestor", ""))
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


def _dados_recusados(dados_pagamento):
    """Campos longos demais. O banco não confere os cifrados."""
    recusados = {}
    for nome, texto in dados_pagamento.items():
        campo = SolicitacaoReembolso._meta.get_field(nome)
        rotulo, maximo = campo.verbose_name, campo.max_length
        if nome == "transf_conta_numero":
            da_carteira = dados_pagamento["transf_banco"] == CARTEIRA
            rotulo, maximo = ("Chave da carteira digital", maximo) if da_carteira else (rotulo, MAIOR_CONTA)
        if maximo and len(texto) > maximo:
            recusados[nome] = f"{rotulo}: use até {maximo} caracteres."
    return recusados


def _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento):
    """Guarda só o que vale para a forma escolhida: o resto a pessoa não vê na tela."""
    forma = dados_pagamento["forma_pagamento"]
    valem = ("forma_pagamento", *campos_do_deposito(forma, dados_pagamento["transf_banco"]))
    for campo in CAMPOS_DE_PAGAMENTO:
        setattr(sol, campo, dados_pagamento[campo] or None if campo in valem else None)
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


def _anexos_atuais(sol, request):
    """Comprovantes já guardados e que a pessoa não retirou, pela posição do item no formulário."""
    return {
        idx: item.anexo for idx, item in enumerate(sol.itens.all())
        if item.anexo and f"remover_anexo_{idx}" not in request.POST
    }


def _erro_do_gestor(email, dono):
    """Por que este e-mail não serve como gestor do pedido, ou vazio."""
    try:
        validate_email(email)
    except ValidationError:
        return "Informe um e-mail válido no campo do Gestor(a)/Aprovador(a)."
    if email.lower() == (dono.email or "").strip().lower():
        return "O Gestor(a)/Aprovador(a) não pode ser quem fez o pedido."
    return ""


AO_LADO = {"banco": "Selecione o banco.", "banco_outro": FALTA_O_BANCO, "transf_carteira_digital": FALTA_A_CHAVE}
CAMPO_DO_BANCO = {"PIX": "pix_banco", "TRANSFERENCIA": "transf_banco"}
CAMPO_DO_DOCUMENTO = {"PIX": "pix_cpf", "TRANSFERENCIA": "transf_cpf"}
FALTA_NO_PAGAMENTO = {
    "pix_chave": "Informe a chave PIX.",
    "pix_cpf": "Informe o CPF/CNPJ.",
    "transf_agencia": "Informe a agência.",
    "transf_conta_tipo": "Selecione o tipo de conta.",
    "transf_conta_numero": "Informe o número da conta.",
    "transf_cpf": "Informe o CPF/CNPJ.",
}
AO_LADO |= FALTA_NO_PAGAMENTO


def _podem_faltar(sol, quem):
    """O que o financeiro pode deixar em branco ao modificar: o que já estava assim no pedido, na forma de pagamento dele.

    São os nomes dos campos na tela. Quem fez o pedido preenche tudo.
    """
    if not sol or sol.user_id == quem.pk or sol.forma_pagamento not in CAMPO_DO_BANCO:
        return []
    faltam = [campo for campo in campos_do_deposito(sol.forma_pagamento, sol.transf_banco) if not nome_visivel(getattr(sol, campo))]
    if sol.transf_banco == CARTEIRA:  # a chave dela fica guardada no número da conta
        faltam = ["transf_carteira_digital" if campo == "transf_conta_numero" else campo for campo in faltam]
    campo_banco = CAMPO_DO_BANCO[sol.forma_pagamento]
    if campo_banco not in faltam and banco_sem_nome(getattr(sol, campo_banco)):
        faltam.append(f"{campo_banco}_outro")
    return faltam


def _documento_antigo(sol, quem):
    """O CPF/CNPJ que o financeiro pode manter mesmo inválido: o que já estava no pedido, na forma de pagamento dele."""
    if not sol or sol.user_id == quem.pk or sol.forma_pagamento not in CAMPO_DO_DOCUMENTO:
        return {}
    return {sol.forma_pagamento: getattr(sol, CAMPO_DO_DOCUMENTO[sol.forma_pagamento])}


def _erros_do_pedido(request, centro_custo, itens, dados_pagamento, dono, anexos=None, gestor_ja_aceito=False, sol=None):
    """Tudo o que impede o envio, conferido antes de gravar qualquer coisa."""
    erros = []
    enviado = sol and sol.status != SolicitacaoReembolso.STATUS_RASCUNHO
    if not centro_custo:
        erros.append("Informe o centro de custo.")
    elif len(centro_custo) > MAIOR_CENTRO_DE_CUSTO:
        erros.append(f"O nome do centro de custo passa de {MAIOR_CENTRO_DE_CUSTO} letras. Peça ao financeiro para encurtar.")
    elif _fora_do_cadastro(centro_custo) and not (enviado and centro_custo == sol.centro_custo.strip()):
        erros.append("Este centro de custo não está mais no cadastro. Escolha outro.")
    if not itens:
        erros.append("Informe ao menos um item de despesa.")
    demais = _erros_da_quantidade(itens, sol) or _erros_do_tamanho(request, itens, sol)
    erros += demais
    erros += _erros_dos_valores(itens)
    erros += _erros_dos_tipos(itens, sol)
    erros += _erros_das_datas(itens, sol)
    erros += _dados_recusados(dados_pagamento).values()

    gestor = dados_pagamento["nome_gestor"]
    if gestor:
        erro = _erro_do_gestor(gestor, dono)
        if not erro and not gestor_ja_aceito:
            erro = gestores.motivo_para_nao_indicar(gestor)
        if erro:
            erros.append(erro)

    # O financeiro pode corrigir um pedido antigo sem trocar a forma de pagamento, o banco nem o documento que já estavam nele.
    forma = dados_pagamento["forma_pagamento"]
    mesma_forma = sol and sol.user_id != request.user.pk and forma == (sol.forma_pagamento or "")
    if forma not in dict(SolicitacaoReembolso.FORMA_PAGAMENTO_CHOICES) and not mesma_forma:
        erros.append("Escolha a forma de pagamento.")

    if forma == "TRANSFERENCIA" and dados_pagamento["transf_banco"] == CARTEIRA:
        chave = dados_pagamento["transf_conta_numero"]
        ja_era = mesma_forma and sol.transf_banco == CARTEIRA and chave == chave_de_pagamento(sol.transf_conta_numero)
        erro = "" if ja_era else erro_da_chave_da_carteira(chave)
        if erro:
            erros.append(erro)

    podem_faltar = _podem_faltar(sol, request.user)
    campo_banco = CAMPO_DO_BANCO.get(forma)
    banco = dados_pagamento.get(campo_banco)
    if campo_banco and not banco:
        if campo_banco not in podem_faltar:
            erros.append(AO_LADO["banco"])
    elif banco and banco_sem_nome(banco) and not (mesma_forma and banco == getattr(sol, campo_banco)):
        erros.append(FALTA_O_BANCO)

    for campo in campos_do_deposito(forma, banco) if campo_banco else ():
        # A chave da carteira, que fica no número da conta, já foi conferida.
        conferido = campo not in FALTA_NO_PAGAMENTO or (campo == "transf_conta_numero" and banco == CARTEIRA)
        if not conferido and campo not in podem_faltar and not nome_visivel(dados_pagamento[campo]):
            erros.append(FALTA_NO_PAGAMENTO[campo])

    cpf = dados_pagamento[CAMPO_DO_DOCUMENTO[forma]] if forma in CAMPO_DO_DOCUMENTO else ""
    if nome_visivel(cpf) and cpf != _documento_antigo(sol, request.user).get(forma) and not documentos.valido(cpf):
        erros.append(documentos.ERRO)

    if any(not item["descricao"] for item in itens):
        erros.append("O campo 'Descrição' é obrigatório para todas as despesas.")
    if any(not _item_tem_anexo_obrigatorio(item, request, anexos) for item in itens):
        erros.append("Cada despesa precisa de um comprovante (menos os tipos em que ele é opcional).")
    if not demais:  # abrir todos levaria segundos à toa
        erros += _comprovantes_recusados(request, itens, anexos).values()
    return erros


MARCAS = ("digital", "chave_nota", "nota_de", "nota_regra")  # o que ficou da leitura do comprovante


def _cpfs_de(user, informados):
    """Os CPFs que contam como o de quem pede: os `informados` no pedido e, sem eles, os do cadastro."""
    cpfs = {documentos.comparavel(cpf) for cpf in informados if cpf and documentos.cpf_valido(cpf)}
    if not cpfs:
        do_cadastro = PerfilSolicitante.objects.filter(user=user).values_list("cpf_pix", "cpf_transferencia").first() or ()
        cpfs = {documentos.comparavel(cpf) for cpf in do_cadastro if cpf and documentos.cpf_valido(cpf)}
    return cpfs


def _salvar_itens_reembolso(sol, itens_dados, request, anexos_existentes=None, outro_cpf=False):
    """Troca os itens do pedido, mantendo o comprovante de quem não mandou outro.

    `outro_cpf`: o CPF do pedido mudou, e o que se concluiu com o antigo não vale mais.
    """
    config = empresa.atual()
    guardadas = {anexo: marcas for anexo, *marcas in sol.itens.values_list("anexo", *MARCAS) if anexo}
    sol.itens.all().delete()
    novos, seguidos = [], da_pagina(request)
    for item in itens_dados:
        novo = request.FILES.get(f"anexo_{item['idx']}")
        anexo = None if novo else (anexos_existentes or {}).get(int(item["idx"]))
        gravado = ItemReembolso(
            solicitacao=sol,
            tipo_despesa=item["tipo_despesa"],
            cod_despesa=item["cod_despesa"],
            data_despesa=item["data_despesa"],
            descricao=item["descricao"],
            valor=item["valor"],
            km=item["km"],
            anexo=anexo,
        )
        if anexo:
            for campo, marca in zip(MARCAS, guardadas.get(anexo.name, ())):
                setattr(gravado, campo, marca)
            if outro_cpf and empresa.depende_do_cpf(gravado.nota_regra, gravado.nota_de):
                gravado.nota_de = ""
        if novo:
            gravado.digital, lida = item["lida"]
            gravado.chave_nota, gravado.nota_regra = lida.chave, empresa.regra_da_nota(config)
            gravado.nota_de = empresa.em_nome_de(lida, _cpfs_de(sol.user, (sol.pix_cpf, sol.transf_cpf)), config)
            try:
                if not seguidos.ha_tempo(gravado.anexo.storage):  # se só a medição falhou, guardar ainda pode dar certo
                    raise TimeoutError("O tempo da página acabou.")
                gravado.anexo.save(novo.name, novo, save=False)
            except Exception as erro:
                logger.exception("Comprovante não pôde ser guardado")
                seguidos.falhou(erro)
                for guardado in novos:
                    if seguidos.segue(guardado.storage):  # o que fica sem dono sai com `limpar_dados`
                        _descartar(guardado, seguidos)
                raise ComprovanteNaoGuardado from erro
            novos.append(gravado.anexo)
        gravado.save()


def _descartar(arquivo, seguidos=None):
    """O pedido não foi gravado: o arquivo que já tinha subido ficaria sem dono."""
    try:
        arquivo.storage.delete(arquivo.name)
    except Exception as erro:
        logger.exception("Um comprovante ficou sem dono")  # sem o nome, que foi a pessoa quem deu
        if seguidos:
            seguidos.falhou(erro)


def _pode_editar_solicitacao_reembolso(solicitacao):
    if solicitacao.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return True
    # Pagamento só se desfaz de propósito, na edição do financeiro.
    return not solicitacao.pago and (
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
        "centavos_por_km": int(sol.valor_km * 100),
        # Num rascunho nunca enviado, o item sem km pode ser de um tipo que só depois passou a usar km.
        "km_sai_do_valor": not empresa.nunca_enviado(sol),
        "proximo_item": sol.itens.count(),
        "itens": [
            {
                "indice": indice,
                "tipo_despesa": item.tipo_despesa or "",
                "cod_despesa": item.cod_despesa or "",
                "data_despesa": item.data_despesa.isoformat() if item.data_despesa else "",
                "descricao": item.descricao or "",
                "valor": float(item.valor or 0),
                "km": float(item.km) if item.km is not None else None,
                "anexo_url": reverse("intra:item_anexo", args=[item.pk]) if item.anexo else None,
                "anexo_nome": item.anexo.name if item.anexo else None,
            }
            for indice, item in enumerate(sol.itens.all())
        ],
    }


def _dados_digitados(request, sol, dados_post, itens):
    """O que a pessoa mandou e foi recusado, no formato do pedido guardado. Arquivo novo ela escolhe de novo."""
    guardados = {i["indice"]: i for i in _dados_da_solicitacao(sol)["itens"]} if sol else {}
    linhas = []
    for item in itens:
        indice = int(item["idx"])
        anexo = guardados.get(indice, {})
        # O navegador manda anexo_N vazio quando ninguém escolheu arquivo: só conta o que veio em FILES.
        retirou = f"anexo_{indice}" in request.FILES or f"remover_anexo_{indice}" in request.POST
        removido = bool(anexo.get("anexo_url")) and retirou
        anexo = {} if removido else anexo
        linhas.append({
            "indice": indice,
            **{campo: item[campo] for campo in ("tipo_despesa", "cod_despesa", "descricao")},
            "data_despesa": item["data_despesa"].isoformat() if item["data_despesa"] else "",
            "valor": float(item["valor"]),
            "km": float(item["km"]) if item["km"] is not None else None,
            "anexo_url": anexo.get("anexo_url"),
            "anexo_nome": anexo.get("anexo_nome"),
            "anexo_removido": removido,
        })
    return {
        "pk": sol.pk if sol else None,
        # Um item novo com o número de um guardado ficaria com o comprovante dele.
        "proximo_item": len(guardados),
        **_textos(dados_post.get, ["centro_custo", "nome_gestor", *CAMPOS_DE_PAGAMENTO]),
        "itens": linhas,
    }


def _build_contexto_formulario_reembolso(
    request,
    solicitacao_editar=None,
    eh_rascunho=False,
    eh_edicao_admin=False,
    next_url=None,
    dados_post=None,
    itens=(),
    versao="",
    pode_excluir=False,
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
        if c.ativo or (c.CODIGO or "").strip() in incluir_set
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

    tipos, valor_km = _contexto_tipos_despesa(incluir_codigos=incluir_tipos), empresa.valor_do_km(solicitacao_editar)
    if dados_post:
        pedido = _dados_digitados(request, solicitacao_editar, dados_post, itens)
    else:
        pedido = _dados_da_solicitacao(solicitacao_editar) if solicitacao_editar else None
    maior_pedido = comprovantes.MAIOR_PEDIDO_MB * 1024 ** 2
    context = {
        "tela": {
            "tiposDespesa": tipos["tipos_despesa"],
            "tiposDespesaFlags": tipos["tipos_despesa_flags"],
            "codigosDespesa": codigos_json,
            "codigosPorPrograma": codigos_por_programa,
            "email": perfil_user.email,
            "mantemValor": eh_edicao_admin,
            "podemFaltar": _podem_faltar(solicitacao_editar, request.user),
            "documentoAntigo": _documento_antigo(solicitacao_editar, request.user),
            "centavosPorKm": int(valor_km * 100),
            "maisDespesas": _mais_despesas(solicitacao_editar),
            "avisoDeDespesas": _aviso_de_despesas(solicitacao_editar),
            # Com comprovante já guardado, só o servidor sabe a soma.
            "maiorEnvio": None if solicitacao_editar and any(i.anexo for i in solicitacao_editar.itens.all()) else maior_pedido,
            "avisoDoTamanho": _aviso_do_tamanho(maior_pedido),
            "perfil": _dados_do_perfil(perfil),
            "solicitacao": pedido,
        },
        "programas": programas,
        "codigos": codigos_visiveis,
        "valor_km": valor_km,
        "maior_arquivo_mb": comprovantes.MAIOR_ARQUIVO_MB,
        "maior_pedido_mb": comprovantes.MAIOR_PEDIDO_MB,
        "pedir_nota_em": "" if eh_edicao_admin else empresa.pedir_nota_em(),
        **tipos,
        "perfil": perfil,
        "solicitacao_editar": solicitacao_editar,
        "eh_rascunho": eh_rascunho,
        "eh_edicao_admin": eh_edicao_admin,
        # O e-mail do gestor sai do pedido quando a conta dele é excluída. Exigir outro derrubaria as assinaturas.
        "gestor_obrigatorio": not (eh_edicao_admin and not solicitacao_editar.nome_gestor),
        "next_url": next_url or "",
        "bancos_choices": BANCOS_CHOICES_REEMBOLSO,
        "status_admin_choices": STATUS_ADMIN_CHOICES,
        "status_admin_atual": "",
        "versao": versao,
        "pode_excluir": pode_excluir,
    }
    if eh_edicao_admin and solicitacao_editar:
        if dados_post and dados_post.get("status_descritivo"):
            context["status_admin_atual"] = dados_post.get("status_descritivo")
        else:
            context["status_admin_atual"] = _get_status_descritivo(solicitacao_editar)
        # A escolhida continua na lista: sem ela, o navegador marcaria outra sozinho.
        podem = {context["status_admin_atual"], *escolhas_sem_repetir_pessoa(solicitacao_editar, request.user)}
        context["status_admin_choices"] = [opcao for opcao in STATUS_ADMIN_CHOICES if opcao[0] in podem]
        context["falta_outra_pessoa"] = len(podem) < len(STATUS_ADMIN_CHOICES)
    if dados_post is not None:
        context["dados_post"] = dados_post
    return context
