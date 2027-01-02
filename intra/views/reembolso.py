"""Criar, editar e excluir pedidos."""
import time
from datetime import datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import ensure_csrf_cookie

from .. import assinaturas, consultas, detalhe, empresa, gestores, mudancas, privacidade, repetidos, situacao, uso
from ..arquivos import da_pagina
from ..catalogo import _tipos_despesa_labels, travar_catalogo
from ..comum import _is_gestor, _is_gestor_simples, _safe_next_url
from ..emails import (
    _moeda,
    _enviar_email_aprovacao_final,
    _enviar_email_aprovacao_gestor,
    _enviar_email_nova_solicitacao_gestor,
    _enviar_email_nova_solicitacao_gestor_admin,
)
from ..formulario import (
    AO_LADO,
    _anexos_atuais,
    _aplicar_dados_pagamento_solicitacao,
    _cpfs_de,
    _build_contexto_formulario_reembolso,
    _capturar_dados_pagamento_post,
    _comprovantes_recusados,
    _dados_recusados,
    _erros_da_quantidade,
    _erros_do_tamanho,
    _erros_do_pedido,
    _erros_dos_limites,
    _erros_dos_valores,
    _km_mudou,
    _manter_centavo_do_km,
    _manter_valor_sem_mudanca,
    _parse_itens_reembolso_post,
    _pode_editar_solicitacao_reembolso,
    _salvar_itens_reembolso,
    ComprovanteNaoGuardado,
    MAIOR_CENTRO_DE_CUSTO,
    MAIOR_VALOR,
    ZERO,
)
from ..models import ConsultaDados, HistoricoReembolso, SolicitacaoReembolso
from ..pedido_assinatura import _pedir_assinaturas
from ..pessoas import conta_que_assina_como_gestor, CONTA_PARADA, foi_excluida, segurar
from ..situacao import _get_status_descritivo, STATUS_ADMIN_LABELS
from ..textos import ate, numero


VALOR_ZERO = "O valor total do pedido não pode ser R$ 0,00."
SEM_LUGAR_PARA_ARQUIVOS = "Não foi possível guardar os comprovantes agora. Tente de novo em alguns minutos."


def _ler_formulario(request, rascunho=False, sol=None):
    """Centro de custo, itens, valor total e dados de pagamento enviados. `sol` é o pedido que a tela editava."""
    da_pagina(request)  # o tempo conta daqui: ler e conferir os comprovantes também demora
    itens, valor_total = _parse_itens_reembolso_post(request, rascunho=rascunho, sol=sol)
    repetidos.ler(request, itens)
    return (
        request.POST.get("centro_custo", "").strip(),
        itens,
        valor_total,
        _capturar_dados_pagamento_post(request),
    )


def _mostrar_erros(request, erros, centro_custo, itens, dados_pagamento, **contexto):
    """Volta ao formulário com os avisos e o que a pessoa tinha preenchido."""
    for erro in erros:
        messages.error(request, erro)
    if any(f"anexo_{item['idx']}" in request.FILES for item in itens):
        messages.info(request, "Nada foi salvo. Antes de enviar de novo, escolha outra vez os comprovantes que faltarem.")
    dados_post = {
        "centro_custo": centro_custo,
        **dados_pagamento,
        "status_descritivo": request.POST.get("status_descritivo") or request.POST.get("status_admin", ""),
        "motivo_rejeicao": request.POST.get("motivo_rejeicao", ""),
        "data_pagamento": request.POST.get("data_pagamento", ""),
    }
    return render(request, "intra/reembolso.html", {
        **_build_contexto_formulario_reembolso(request, dados_post=dados_post, itens=itens, **contexto),
        "falta": {campo: aviso for campo, aviso in AO_LADO.items() if aviso in erros},
    })


def _avisar_tela_velha(request, alteracoes):
    messages.error(
        request,
        "O pedido mudou enquanto esta tela estava aberta, e nada foi salvo. Confira os dados atuais e refaça "
        "a mudança." + (" Na sua tela estava diferente: " + "; ".join(alteracoes) + "." if alteracoes else ""),
    )


def _chegou_pela_metade(request, novo=False):
    """A internet caiu ou a pessoa parou o envio: gravar o que chegou tiraria do pedido os itens que faltam."""
    pela_metade = "inicio" in request.POST and "fim" not in request.POST
    if pela_metade:
        fazer = "Preencha e envie de novo." if novo else "Abra o pedido e tente de novo."
        messages.error(request, f"O envio parou no meio, e nada foi gravado. {fazer}")
    return pela_metade


def _conta_parada(request):
    messages.error(request, CONTA_PARADA)
    return redirect("intra:login")


def _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos):
    sol.centro_custo = centro_custo
    sol.cod_despesa = ""  # o código fica em cada item
    sol.valor_total = valor_total
    cpfs = _cpfs_de(sol.user, (sol.pix_cpf, sol.transf_cpf))
    _aplicar_dados_pagamento_solicitacao(sol, dados_pagamento)
    sol.save()
    antes = [(item.anexo.storage, item.anexo.name) for item in sol.itens.all() if item.anexo]
    _salvar_itens_reembolso(
        sol, itens, request, anexos_existentes=anexos, outro_cpf=cpfs != _cpfs_de(sol.user, (sol.pix_cpf, sol.transf_cpf)),
    )
    ficaram = set(sol.itens.values_list("anexo", flat=True))
    antes = [(onde, nome) for onde, nome in antes if nome not in ficaram]
    if antes:  # o comprovante trocado ou tirado sai; o que outro pedido usa fica
        transaction.on_commit(lambda: privacidade.apagar_arquivos(antes, seguidos=da_pagina(request)))


def _erro_do_limite(valor_total):
    limite = empresa.atual().limite_por_pedido
    return [f"O pedido passa do limite de {_moeda(limite)}."] if limite is not None and valor_total > limite else []


# --- Edição pelo financeiro ---


def _impedimento_da_edicao(user, sol):
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return "Não é possível modificar um rascunho pelo painel administrativo."
    if empresa.bloqueia_proprio_pedido(user, sol):
        return "Outra pessoa do financeiro precisa modificar o seu pedido."
    return ""


def _mostrar_edicao(request, sol, next_url, versao, erros=(), centro_custo="", itens=(), dados_pagamento=None):
    consultas.registrar_pedido(request.user, sol, ConsultaDados.EDICAO)
    contexto = {
        "solicitacao_editar": sol, "eh_edicao_admin": True, "next_url": next_url,
        "versao": versao, "pode_excluir": not privacidade.ja_foi_pago(sol),
    }
    if erros:
        return _mostrar_erros(request, erros, centro_custo, itens, dados_pagamento, **contexto)
    return render(request, "intra/reembolso.html", _build_contexto_formulario_reembolso(request, **contexto))


@login_required
@ensure_csrf_cookie
def reembolso_admin_editar(request, pk):
    """Permite ao gestor administrativo modificar qualquer campo da solicitação."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    get_object_or_404(SolicitacaoReembolso, pk=pk)
    next_url = _safe_next_url(
        request.POST.get("next") or request.GET.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )
    if request.method == "POST":
        if _chegou_pela_metade(request):
            return redirect("intra:ultimos_reembolsos")  # o endereço de volta também pode ter vindo cortado
        try:
            return _salvar_edicao(request, pk, next_url)
        except ComprovanteNaoGuardado:
            sol = SolicitacaoReembolso.objects.get(pk=pk)
            centro_custo, itens, _, dados_pagamento = _ler_formulario(request, sol=sol)
            return _mostrar_edicao(
                request, sol, next_url, request.POST.get("versao", ""),
                [SEM_LUGAR_PARA_ARQUIVOS], centro_custo, itens, dados_pagamento,
            )

    # A versão vem antes dos dados: se o pedido mudar no meio, a tela já nasce velha e não salva.
    versao = situacao.versao(pk)
    sol = SolicitacaoReembolso.objects.prefetch_related("itens").get(pk=pk)
    impedimento = _impedimento_da_edicao(request.user, sol)
    if impedimento:
        messages.error(request, impedimento)
        return redirect("intra:aprovar_reembolsos")
    return _mostrar_edicao(request, sol, next_url, versao)


def _data_do_pagamento(request):
    try:
        return datetime.strptime(request.POST.get("data_pagamento", "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None


def _escolhas_da_tela(sol, alvo, motivo, data):
    """O que a tela velha traz além do conteúdo, para a pessoa saber tudo o que precisa refazer."""
    escolhas = []
    if alvo in STATUS_ADMIN_LABELS and alvo != _get_status_descritivo(sol):
        escolhas.append(f"Situação: {STATUS_ADMIN_LABELS[alvo]}")
    if alvo == "pagamento_agendado" and data and data != sol.data_pagamento_programada:
        escolhas.append(f"Data do pagamento: {data:%d/%m/%Y}")
    if alvo in situacao.REJEICOES and motivo and motivo.split() != sol.motivo_da_rejeicao.split():
        escolhas.append(f"Motivo da rejeição: {motivo}")
    return escolhas


def _mudar_situacao(sol, alvo, usuario, motivo, data):
    """Aplica a situação escolhida, registra pagamento feito ou desfeito e devolve o que mudou, em texto."""
    pago_em, data_antes = sol.pago_em, sol.data_pagamento_programada
    estava_pago, estava_concluido, valor = sol.pago, sol.concluido, _moeda(sol.valor_total)
    if alvo in situacao.REJEICOES and alvo == _get_status_descritivo(sol):
        # Só o motivo mudou: o resto do pedido fica como está.
        situacao._decidir(sol, alvo.removeprefix("rejeitado_"), sol.STATUS_REJEITADO, usuario, motivo)
        return [f"Motivo da rejeição: {motivo}"]
    situacao._aplicar_status_admin(sol, alvo, usuario, motivo, data)

    def registrar(acao, descricao):
        HistoricoReembolso.objects.create(solicitacao=sol, usuario=usuario, acao=acao, descricao=descricao)

    if estava_pago and not sol.pago:
        quando = f" de {timezone.localtime(pago_em):%d/%m/%Y}" if pago_em else ""
        registrar("PAGAMENTO_DESFEITO", f"Pagamento{quando} desfeito. Valor: {valor}.")
    elif estava_concluido and not sol.pago:
        # Pedido antigo, concluído sem marca de pago. O registro também o guarda pelo prazo da empresa.
        registrar("CONCLUSAO_DESFEITA", f"O pedido estava concluído e não constava como pago. Valor: {valor}.")
    elif sol.pago and not estava_pago:
        assinaturas.descartar(sol, usuario)
        registrar("PAGAMENTO_REALIZADO", "Marcada como paga na edição do pedido.")
    mudancas = []
    if data_antes != sol.data_pagamento_programada:
        antes, depois = (f"{d:%d/%m/%Y}" if d else "—" for d in (data_antes, sol.data_pagamento_programada))
        mudancas.append(f"Data de pagamento: {antes} → {depois}")
    if alvo in situacao.REJEICOES:
        mudancas.append(f"Motivo da rejeição: {motivo}")
    return mudancas


def _salvar_edicao(request, pk, next_url):
    """Relê o pedido com trava, confere se a tela ainda vale e grava tudo junto."""
    # A conferência dos comprovantes e o documento, se já foi pago, cabem juntos no tempo do servidor.
    request.comeco_dos_pagamentos = time.monotonic()
    centro_custo, itens, _, dados_pagamento = _ler_formulario(
        request, sol=get_object_or_404(SolicitacaoReembolso, pk=pk)
    )
    nome_gestor = dados_pagamento["nome_gestor"]
    motivo, data = ate(500, request.POST.get("motivo_rejeicao")), _data_do_pagamento(request)
    alvo = (request.POST.get("status_admin") or request.POST.get("status_descritivo") or "").strip()
    gestor_da_tela = nome_gestor
    if situacao.deixa_de_ser_pago(alvo):
        nome_gestor = dados_pagamento["nome_gestor"] = gestores.email_de_hoje(pk, nome_gestor)

    with transaction.atomic():
        travar_catalogo(so_ler=True)
        gestores.travar(nome_gestor)
        sol = get_object_or_404(SolicitacaoReembolso.objects.select_for_update(), pk=pk)
        if not segurar(request.user, nome_gestor):
            return _conta_parada(request)
        impedimento = _impedimento_da_edicao(request.user, sol)
        if impedimento:
            messages.error(request, impedimento)
            return redirect("intra:aprovar_reembolsos")
        valor_total = _manter_valor_sem_mudanca(request, itens, sol)
        if (sol.pago or sol.concluido) and valor_total == sum(item.valor for item in sol.itens.all()):
            valor_total = sol.valor_total  # pedido antigo pode ter total diferente da soma: aqui ninguém mudou valor
        conteudo, resto = mudancas.do_pedido(sol, centro_custo, itens, valor_total, dados_pagamento, request)
        alteracoes = conteudo + resto
        versao = request.POST.get("versao", "")
        if not constant_time_compare(versao, situacao.versao(pk)):
            _avisar_tela_velha(request, alteracoes + _escolhas_da_tela(sol, alvo, motivo, data))
            return redirect(f"{reverse('intra:reembolso_admin_editar', args=[pk])}?{urlencode({'next': next_url})}")

        atual = _get_status_descritivo(sol)
        alvo = alvo if alvo in STATUS_ADMIN_LABELS else atual
        aumenta = valor_total > sol.valor_total
        passou = situacao.passou_do_gestor(atual)
        if aumenta and passou and alvo == atual:
            alvo = "aguardando_gestor"
        voltou = aumenta and alvo == "aguardando_gestor" and sol.status_gestor == sol.STATUS_APROVADO
        if aumenta or passou:  # já aprovado e ainda marcado: sobra de uma volta de versão
            sol.so_gestor_decide = aumenta
        # O pedido passou a esperar por ele agora: sem aviso, ficaria parado.
        avisar_gestor = alvo == "aguardando_gestor" and (
            alvo != atual or gestores.normalizar(nome_gestor) != gestores.normalizar(sol.nome_gestor)
        )
        muda_data = alvo == "pagamento_agendado" and data and data != sol.data_pagamento_programada
        # Comparado sem espaços e quebras de linha: o navegador os muda ao devolver o texto.
        muda_motivo = (
            alvo in situacao.REJEICOES and alvo == atual and "motivo_rejeicao" in request.POST
            and motivo.split() != sol.motivo_da_rejeicao[:500].split()
        )
        muda_situacao = alvo != atual or muda_data or muda_motivo
        anexos = _anexos_atuais(sol, request)
        erros = _erros_do_pedido(
            request, centro_custo, itens, dados_pagamento, sol.user, anexos, sol=sol,
            gestor_ja_aceito=gestor_da_tela == (sol.nome_gestor or "") and not aumenta
            and (alvo == atual or alvo != "aguardando_gestor"),
        )
        erros += _erros_dos_limites(itens, sol.itens.all())
        if alvo == "aguardando_gestor" and not nome_gestor and not aumenta:
            erros.append("Indique o gestor que vai aprovar.")
        if aumenta:
            erros += _erro_do_limite(valor_total)
            if not nome_gestor:
                erros.append("O valor aumentou: indique o gestor que vai aprovar.")
        if itens and not valor_total and sol.valor_total and not _erros_dos_valores(itens):
            erros.append(VALOR_ZERO)
        if valor_total != sol.valor_total and (sol.pago or sol.concluido):
            erro = "Este pedido já foi pago, e o valor não pode mudar. Desfaça o pagamento e salve antes de mudar o valor."
        else:
            erro = situacao.erro_da_mudanca(sol, alvo, request.user, motivo, data) if muda_situacao else ""
        if erro:
            erros.append(erro)
        if erros:
            return _mostrar_edicao(request, sol, next_url, versao, erros, centro_custo, itens, dados_pagamento)

        retrato_antes = assinaturas.retrato(sol)
        gestor_antes, financeiro_antes = sol.status_gestor, sol.status_gestor_admin
        foi_o_gestor = muda_motivo and situacao.gestor_decidiu(sol)  # lido antes: o gestor indicado pode mudar aqui
        if muda_situacao:
            alteracoes += _mudar_situacao(sol, alvo, request.user, motivo, data)
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
        concluiu = sol.concluido
        falta_assinar = assinaturas.substituir_se_mudou(sol, retrato_antes, request)
        # Mudar o conteúdo de um pedido concluído pede novas assinaturas.
        nao_concluiu = concluiu and not sol.concluido
        final = "pago_aguardando_assinaturas" if nao_concluiu else alvo
        if (muda_situacao or nao_concluiu) and final != atual:
            alteracoes.append(f"Status: '{STATUS_ADMIN_LABELS[atual]}' → '{STATUS_ADMIN_LABELS[final]}'")
        descricao = "Solicitação modificada pelo gestor administrativo."
        if voltou:
            descricao += " O valor aumentou, e o pedido voltou ao gestor."
        if alteracoes:
            descricao += " Alterações: " + "; ".join(alteracoes)
        HistoricoReembolso.objects.create(
            solicitacao=sol,
            acao=situacao.MODIFICADA,
            descricao=descricao,
            usuario=request.user,
        )
        if (
            sol.status_gestor not in (gestor_antes, sol.STATUS_PENDENTE)
            and sol.gestor_id == request.user.pk and _is_gestor_simples(request.user)
        ):
            foi_o_gestor = True
            HistoricoReembolso.objects.create(
                solicitacao=sol,
                acao="Aprovada pelo gestor" if sol.status_gestor == sol.STATUS_APROVADO else "Rejeitada pelo gestor",
                descricao="Decidida em Modificar por quem o pedido indica como gestor.",
                usuario=request.user,
            )

    if nao_concluiu:
        messages.warning(request, "O conteúdo do pedido mudou: ele precisa ser assinado de novo e não está concluído.")
    if falta_assinar:
        tag, detalhe = _pedir_assinaturas(sol, request)
        if tag == "error":
            messages.warning(request, f"O pedido foi salvo, mas o pedido de assinatura falhou: {detalhe}.")
        elif tag == "sem_aviso":
            messages.warning(request, f"O pedido foi salvo, mas {detalhe}.")
        gestor = conta_que_assina_como_gestor(sol)
        if gestor and foi_excluida(gestor):
            messages.warning(
                request, "A conta do gestor que aprovou foi excluída, e ninguém pode assinar por ela. "
                "Para encerrar o pedido, abra Modificar e escolha Concluído.",
            )
    if muda_situacao and alvo == "rejeitado_gestor":
        _enviar_email_aprovacao_gestor(sol, aprovado=False, pelo_financeiro=not foi_o_gestor)
    elif muda_situacao and alvo == "rejeitado_gestor_admin":
        _enviar_email_aprovacao_final(sol, aprovado=False)
    elif sol.status_gestor_admin == sol.STATUS_APROVADO != financeiro_antes:
        _enviar_email_aprovacao_final(sol, aprovado=True)
    elif sol.status_gestor == sol.STATUS_APROVADO != gestor_antes:
        _enviar_email_aprovacao_gestor(sol, aprovado=True, pelo_financeiro=not foi_o_gestor)
    if muda_situacao and alvo == "aguardando_gestor_admin" and empresa.atual().pessoas_diferentes:
        _enviar_email_nova_solicitacao_gestor_admin(sol, request)  # quem modificou pode não ser quem dá a segunda
    aviso_gestor = ""
    if sol.status_gestor == SolicitacaoReembolso.STATUS_PENDENTE and nome_gestor:
        if not gestores.pode_aprovar(nome_gestor):
            gestores.pedir_confirmacao(request, sol)
            aviso_gestor = f" Falta confirmar {nome_gestor} em Gestores para o pedido seguir."
        elif avisar_gestor:
            _enviar_email_nova_solicitacao_gestor(sol, request, nome_gestor, voltou=voltou)
    if voltou:
        messages.warning(request, "O valor aumentou: o pedido voltou ao gestor e só segue quando ele aprovar.")
    messages.success(request, f"Solicitação #{sol.pk} modificada com sucesso.{aviso_gestor}")
    return redirect(next_url)


@login_required
def reembolso_admin_excluir(request, pk):
    """Exclui permanentemente uma solicitação que nunca foi paga (apenas gestor administrativo)."""
    if not _is_gestor(request.user):
        raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
    if request.method != "POST":
        return HttpResponse("Método não permitido.", status=405)

    next_url = _safe_next_url(
        request.POST.get("next") or "",
        default_name="intra:ultimos_reembolsos",
    )
    with transaction.atomic():
        sol = get_object_or_404(SolicitacaoReembolso.objects.select_for_update(), pk=pk)
        if privacidade.ja_foi_pago(sol):
            messages.error(
                request, f"A solicitação #{pk} já foi paga e não pode ser excluída: o registro do pagamento fica guardado."
            )
            return redirect(next_url)
        solicitante = sol.user.email if sol.user_id else "—"
        privacidade.apagar_pedido(sol, por=request.user, seguidos=da_pagina(request))
    messages.success(
        request,
        f"Solicitação #{pk} ({solicitante}) excluída com sucesso.",
    )
    return redirect(next_url)


# --- Pedido de quem gastou ---


def _reabrir(sol, so_financeiro):
    """Volta o pedido para a fila do gestor, ou do financeiro se a aprovação do gestor continua valendo."""
    sol.status = sol.status_gestor_admin = SolicitacaoReembolso.STATUS_PENDENTE
    if so_financeiro:
        sol.status_gestor = SolicitacaoReembolso.STATUS_APROVADO
    else:
        sol.status_gestor = SolicitacaoReembolso.STATUS_PENDENTE
        sol.aprovado_por_gestor = None
        sol.aprovado_em_gestor = None
    sol.motivo_rejeicao_gestor = sol.motivo_rejeicao_gestor_admin = ""
    sol.aprovado_por_gestor_admin = None
    sol.aprovado_em_gestor_admin = None
    sol.pago = sol.concluido = sol.aprovacao_guardada = False
    sol.pago_em = sol.concluido_em = sol.data_pagamento_programada = None
    sol.rascunho_em = sol.aviso_apagar_em = None
    sol.envelope_id_docusign = sol.status_docusign = ""
    sol.criado_em = timezone.now()


def _gestor_ja_aprovou(sol):
    """Vale também para o pedido rejeitado que a pessoa guardou como rascunho antes de reenviar."""
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        return bool(sol.aprovado_em_gestor) and not sol.motivo_rejeicao_gestor
    return sol.status_gestor == SolicitacaoReembolso.STATUS_APROVADO


def _aprovacao_do_gestor_vale(sol, conteudo, nome_gestor):
    """Pedido rejeitado pelo financeiro que volta igual ao que o gestor aprovou, e com o mesmo gestor."""
    if sol.status == SolicitacaoReembolso.STATUS_RASCUNHO:
        rejeitado_pelo_financeiro = sol.aprovacao_guardada
    else:
        rejeitado_pelo_financeiro = sol.status_gestor_admin == SolicitacaoReembolso.STATUS_REJEITADO
    return (
        rejeitado_pelo_financeiro
        and _gestor_ja_aprovou(sol)
        and not conteudo
        and not sol.so_gestor_decide
        and gestores.normalizar(nome_gestor) == gestores.normalizar(sol.nome_gestor)
        and not situacao.aprovador_saiu(sol)
        and (not sol.aprovado_por_gestor or sol.aprovado_por_gestor.is_active)  # sem entrar, não assina
    )


def _motivo_da_rejeicao(sol):
    if sol.status == sol.STATUS_RASCUNHO:  # a situação saiu, os motivos ficaram
        do_gestor, motivo = bool(sol.motivo_rejeicao_gestor), sol.motivo_rejeicao_gestor or sol.motivo_rejeicao_gestor_admin
    else:
        do_gestor, motivo = sol.status_gestor == sol.STATUS_REJEITADO, sol.motivo_da_rejeicao
    quem = "gestor" if do_gestor and situacao.gestor_decidiu(sol) else "gestor administrativo"
    motivo = (motivo or "").rstrip(".")
    return f" Motivo da rejeição pelo {quem}: {motivo}." if motivo else ""


def _avisar_quem_decide(request, sol, volta_ao_financeiro, voltou=False):
    """Avisa o próximo a decidir. Devolve um complemento para a mensagem da tela."""
    if volta_ao_financeiro:
        _enviar_email_nova_solicitacao_gestor_admin(sol, request)
    elif sol.nome_gestor and not gestores.pode_aprovar(sol.nome_gestor):
        gestores.pedir_confirmacao(request, sol)
        return (
            f" {sol.nome_gestor} ainda não é gestor na plataforma: o pedido segue "
            "assim que o financeiro confirmar."
        )
    elif sol.nome_gestor:
        _enviar_email_nova_solicitacao_gestor(sol, request, sol.nome_gestor, voltou=voltou)
    return ""


def _travar_para_editar(request, editado):
    """Relê o pedido com trava. Se ele já não pode ser editado, avisa e devolve None."""
    sol = SolicitacaoReembolso.objects.select_for_update().filter(pk=editado.pk).first()
    if sol and _pode_editar_solicitacao_reembolso(sol):
        return sol
    messages.error(request, "Esta solicitação não pode ser editada.")
    return None


def _tela_velha(request, sol, *lidos):
    """A pessoa editou o pedido noutra tela: a posição dos itens pode ter mudado, e com ela os comprovantes.

    A tela que não manda a versão foi aberta antes de uma atualização do sistema, e também não se sabe o que mostrava.
    """
    if constant_time_compare(request.POST.get("versao", ""), situacao.versao(sol.pk)):
        return None
    _avisar_tela_velha(request, sum(mudancas.do_pedido(sol, *lidos, request), []))
    return redirect(f"{reverse('intra:reembolso')}?editar={sol.pk}")


def _salvar_rascunho(request, sol):
    centro_custo, itens, valor_total, dados_pagamento = _ler_formulario(request, rascunho=True, sol=sol)
    demais = _erros_da_quantidade(itens, sol) or _erros_do_tamanho(request, itens, sol)
    if demais:
        return _mostrar_erros(
            request, demais, centro_custo, itens, dados_pagamento, solicitacao_editar=sol,
            eh_rascunho=bool(sol) and sol.status == SolicitacaoReembolso.STATUS_RASCUNHO,
            versao=request.POST.get("versao", ""),
        )
    # Cortado, o nome passaria no envio sem ser o de nenhum centro de custo.
    centro_longo = len(centro_custo) > MAIOR_CENTRO_DE_CUSTO
    centro_custo = "" if centro_longo else centro_custo
    erros = _erros_dos_valores(itens)
    if valor_total > MAIOR_VALOR:
        valor_total = ZERO  # não cabe no banco; a conta é refeita no envio
    recusados = _dados_recusados(dados_pagamento)
    dados_pagamento.update(dict.fromkeys(recusados, ""))
    sem_comprovante = _comprovantes_recusados(request, itens, _anexos_atuais(sol, request) if sol else {})
    for campo in sem_comprovante:
        del request.FILES[campo]
    with transaction.atomic():
        if sol:
            sol = _travar_para_editar(request, sol)
            if not sol:
                return redirect("intra:meus_reembolsos")
            velha = _tela_velha(request, sol, centro_custo, itens, valor_total, dados_pagamento)
            if velha:
                return velha
        if not segurar(request.user, dados_pagamento["nome_gestor"]):
            return _conta_parada(request)
        anexos = _anexos_atuais(sol, request) if sol else {}
        sol = sol or SolicitacaoReembolso(user=request.user)
        sol.valor_km = empresa.valor_do_km(sol)
        km_mudou = _km_mudou(request, itens, sol.valor_km)
        alteracoes, guarda = [], False
        if sol.aprovado_em_gestor:  # pedido que já foi decidido: o que muda aqui também fica no histórico
            valor_total = _manter_centavo_do_km(itens, sol)
            conteudo, resto = mudancas.do_pedido(sol, centro_custo, itens, valor_total, dados_pagamento, request)
            alteracoes = conteudo + resto
            guarda = _aprovacao_do_gestor_vale(sol, conteudo, dados_pagamento["nome_gestor"])
            if _gestor_ja_aprovou(sol) and valor_total > sol.valor_total:
                sol.so_gestor_decide = True
        sol.aprovacao_guardada = guarda
        sol.status = sol.status_gestor = sol.status_gestor_admin = SolicitacaoReembolso.STATUS_RASCUNHO
        sol.rascunho_em, sol.aviso_apagar_em = timezone.now(), None
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
        if alteracoes or privacidade.ja_foi_pago(sol):
            # O prazo de guarda conta do último registro: sem este, o rascunho em uso poderia vencer.
            HistoricoReembolso.objects.create(
                solicitacao=sol, usuario=request.user, acao="Rascunho salvo",
                descricao="Alterações: " + "; ".join(alteracoes) if alteracoes else "",
            )
    for erro in erros:
        messages.warning(request, f"{erro} No rascunho ficou zero.")
    for aviso in km_mudou:
        messages.warning(request, aviso)
    if centro_longo:
        messages.warning(request, f"O nome do centro de custo passa de {MAIOR_CENTRO_DE_CUSTO} letras. No rascunho ficou vazio.")
    for erro in recusados.values():
        messages.warning(request, f"{erro} No rascunho ficou vazio.")
    for erro in sem_comprovante.values():
        messages.warning(request, f"{erro} Ele não foi guardado.")
    messages.success(
        request,
        f"Rascunho #{sol.pk} salvo! Você pode continuar depois em Meus Reembolsos, clicando em Continuar.",
    )
    return redirect("intra:meus_reembolsos")


def _enviar_pedido(request, editado):
    """Envia um pedido novo, um rascunho ou um pedido rejeitado que foi corrigido."""
    centro_custo, itens, valor_total, dados_pagamento = _ler_formulario(request, sol=editado)
    with transaction.atomic():
        travar_catalogo(so_ler=True)
        gestores.travar(dados_pagamento["nome_gestor"])
        if editado:
            editado = _travar_para_editar(request, editado)
            if not editado:
                return redirect("intra:meus_reembolsos")
            velha = _tela_velha(request, editado, centro_custo, itens, valor_total, dados_pagamento)
            if velha:
                return velha
        if not segurar(request.user, dados_pagamento["nome_gestor"]):
            return _conta_parada(request)
        eh_rascunho = bool(editado) and editado.status == SolicitacaoReembolso.STATUS_RASCUNHO
        reenvio = bool(editado) and (not eh_rascunho or bool(editado.aprovado_em_gestor))
        conteudo, resto = [], []
        if reenvio:
            valor_total = _manter_centavo_do_km(itens, editado)
            conteudo, resto = mudancas.do_pedido(
                editado, centro_custo, itens, valor_total, dados_pagamento, request
            )
        valor_km = empresa.valor_do_km(editado)
        volta_ao_financeiro = reenvio and _aprovacao_do_gestor_vale(editado, conteudo, dados_pagamento["nome_gestor"])
        # O gestor já tinha aprovado, e a correção pede que ele veja de novo.
        voltou = reenvio and not volta_ao_financeiro and _gestor_ja_aprovou(editado)
        aumentou = voltou and valor_total > editado.valor_total
        anexos = _anexos_atuais(editado, request) if editado else {}

        erros = _erros_do_pedido(
            request, centro_custo, itens, dados_pagamento, request.user, anexos, sol=editado,
            gestor_ja_aceito=volta_ao_financeiro,
        ) + _erro_do_limite(valor_total) + _erros_dos_limites(itens) + _km_mudou(request, itens, valor_km)
        if not volta_ao_financeiro and not dados_pagamento["nome_gestor"]:
            erros.append("Informe o e-mail do gestor que vai aprovar.")
        if itens and not valor_total and not _erros_dos_valores(itens):
            erros.append(VALOR_ZERO)
        if erros:
            return _mostrar_erros(
                request, erros, centro_custo, itens, dados_pagamento, solicitacao_editar=editado,
                eh_rascunho=eh_rascunho, versao=request.POST.get("versao", ""),
            )

        historico = ""
        if reenvio:
            alteracoes = conteudo + resto
            if not alteracoes and not eh_rascunho:
                messages.warning(
                    request, "Nenhuma alteração detectada. Faça alguma mudança antes de reenviar a solicitação."
                )
                return redirect(f"{reverse('intra:reembolso')}?editar={editado.pk}")
            historico = "Solicitação editada e reenviada após rejeição." + _motivo_da_rejeicao(editado)
            if voltou:
                historico += " O pedido voltou ao gestor."
            if alteracoes:
                historico += " Alterações: " + "; ".join(alteracoes)

        sol = editado or SolicitacaoReembolso(user=request.user)
        sol.valor_km = valor_km
        if sol.pago:  # só em rascunho antigo; o financeiro não edita rascunho, então recusar o prenderia
            HistoricoReembolso.objects.create(
                solicitacao=sol, usuario=request.user, acao="PAGAMENTO_DESFEITO",
                descricao=f"Rascunho que constava como pago foi enviado de novo. Valor: {_moeda(sol.valor_total)}.",
            )
        if editado:
            _reabrir(sol, volta_ao_financeiro)
            sol.so_gestor_decide = sol.so_gestor_decide or aumentou
        _gravar(sol, request, centro_custo, itens, valor_total, dados_pagamento, anexos)
        uso.contar_envio(request.user)
        if historico:
            HistoricoReembolso.objects.create(
                solicitacao=sol, acao="Solicitação editada", descricao=historico, usuario=request.user
            )

    aviso = _avisar_quem_decide(request, sol, volta_ao_financeiro, voltou)
    if voltou:
        aviso = f" Como o pedido mudou, ele volta ao gestor antes do financeiro.{aviso}"
    if reenvio:
        messages.success(
            request,
            f"Solicitação de reembolso editada e reenviada com sucesso! ID da solicitação: #{sol.pk}.{aviso}",
        )
        return redirect("intra:meus_reembolsos")
    messages.success(request, f"Pedido #{sol.pk} enviado.{aviso or ' Agora é com seu gestor.'}")
    return redirect("intra:reembolso_enviado", sol.pk)


@login_required
def reembolso_enviado(request, pk):
    """O recibo do pedido que a pessoa acabou de enviar. Só quem pediu vê."""
    sol = get_object_or_404(SolicitacaoReembolso, pk=pk, user=request.user)
    situacao_atual = _get_status_descritivo(sol)
    if situacao_atual == "rascunho" or situacao_atual in situacao.REJEICOES:
        return redirect("intra:meus_reembolsos")  # é lá que se continua, se lê o motivo e se corrige
    nomes = _tipos_despesa_labels()
    return render(request, "intra/reembolso_enviado.html", {
        "pedido": sol,
        "despesas": [
            {"nome": item.descricao or nomes.get(item.tipo_despesa, item.tipo_despesa), "valor": item.valor}
            for item in sol.itens.all()
        ],
        "caminho": detalhe.caminho(sol, situacao_atual),
    })


@login_required
def reembolso(request):
    """Formulário de reembolso: pedido novo, rascunho ou pedido rejeitado."""
    editado, versao = None, ""
    editar_id = request.GET.get("editar", "").strip() or request.POST.get("editar_id", "").strip()
    if editar_id:
        # A versão vem antes dos dados: se o pedido mudar no meio, a tela já nasce velha e não salva.
        versao = situacao.versoes([numero(editar_id)]).get(numero(editar_id), "")
        editado = SolicitacaoReembolso.objects.filter(
            pk=numero(editar_id), user=request.user
        ).first()
        erro = ""
        if not editado:
            erro = "Solicitação não encontrada."
        elif not _pode_editar_solicitacao_reembolso(editado):
            erro = "Esta solicitação não pode ser editada."
        if erro:
            messages.error(request, erro)
            return redirect("intra:meus_reembolsos")

    if request.method == "POST":
        if _chegou_pela_metade(request, novo=not editado):
            return redirect("intra:meus_reembolsos")
        gravar = _salvar_rascunho if request.POST.get("acao") == "rascunho" else _enviar_pedido
        try:
            return gravar(request, editado)
        except ComprovanteNaoGuardado:
            centro_custo, itens, _, dados_pagamento = _ler_formulario(request, rascunho=True, sol=editado)
            return _mostrar_erros(
                request, [SEM_LUGAR_PARA_ARQUIVOS], centro_custo, itens, dados_pagamento,
                solicitacao_editar=editado, versao=request.POST.get("versao", ""),
                eh_rascunho=bool(editado) and editado.status == SolicitacaoReembolso.STATUS_RASCUNHO,
            )

    return render(request, "intra/reembolso.html", _build_contexto_formulario_reembolso(
        request,
        solicitacao_editar=editado,
        eh_rascunho=bool(editado) and editado.status == SolicitacaoReembolso.STATUS_RASCUNHO,
        versao=versao,
    ))
