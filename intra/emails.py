"""E-mails enviados em cada etapa do pedido.

O texto de cada aviso fica aqui; o desenho fica em templates/intra/emails/.
"""
import logging
from email.mime.image import MIMEImage
from functools import partial

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, send_mail
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.timezone import localtime

from . import correio, empresa
from .enderecos import url_publica
from .models import MudancaAcesso
from .permissao import financeiro_ativo
from .pessoas import gestor_indicado, nome_de
from .situacao import gestor_decidiu
from .textos import moeda as _moeda

logger = logging.getLogger(__name__)
ASSINATURA = "Atenciosamente,\nFinanceiro"


def _quando(data):
    return localtime(data).strftime("%d/%m/%Y %H:%M") if data else ""


def _texto(saudacao, titulo, linhas, fecho):
    """Versão em texto puro, para programas de e-mail que não mostram HTML."""
    detalhes = "\n".join(f"{rotulo}: {valor}" for rotulo, valor in linhas)
    return (
        f"{saudacao},\n\n{'=' * 60}\n{titulo}\n{'=' * 60}\n\n"
        f"Detalhes do pedido:\n{'-' * 60}\n{detalhes}\n{'-' * 60}\n\n"
        f"{fecho}\n\n{ASSINATURA}"
    )


def _enviar(sol, assunto, para, texto, modelo, contexto):
    """Um e-mail que falha não pode desfazer nem travar a decisão."""
    try:
        marca = empresa.atual()
        email = EmailMultiAlternatives(assunto, texto, settings.DEFAULT_FROM_EMAIL, para)
        email.attach_alternative(
            render_to_string(f"intra/emails/{modelo}.html", {**contexto, "marca": marca}), "text/html"
        )
        if marca.logo:
            logo = MIMEImage(bytes(marca.logo), "png")
            logo.add_header("Content-ID", "<logo>")
            logo.add_header("Content-Disposition", "inline", filename="logo.png")
            email.mixed_subtype = "related"
            email.attach(logo)
        email.send()
    except Exception:
        logger.exception("Erro ao enviar e-mail da solicitação #%s: %s", sol.pk, assunto)
        correio.nao_saiu()


def _avisar_decisao(sol, para, assunto, titulo, aprovado, rotulo_data, data, motivo, fecho, nome=""):
    """Conta se o pedido foi aprovado ou rejeitado a quem pediu ou, com `nome`, a outra pessoa."""
    linhas = [
        ("ID", sol.pk),
        ("Valor total", _moeda(sol.valor_total)),
        ("Centro de custo", sol.centro_custo),
        ("Data da solicitação", _quando(sol.criado_em)),
        (rotulo_data, _quando(data)),
    ]
    if not aprovado:
        motivo = motivo or "Não informado"
        fecho = f"Se tiver dúvidas sobre a rejeição, entre em contato com o {fecho}."
        linhas.append(("Motivo da rejeição", motivo))
    nome = nome or nome_de(sol.user)
    texto = _texto(f"Olá {nome}", titulo, linhas, fecho)
    _enviar(sol, f"{assunto} - {empresa.atual().nome}", para, texto, "decisao", {
        "nome": nome,
        "titulo": titulo,
        "aprovado": aprovado,
        "linhas": linhas,
        "fecho": fecho,
    })


def _enviar_email_aprovacao_gestor(solicitacao, aprovado=True, pelo_financeiro=False):
    """Avisa quem pediu da primeira decisão. `pelo_financeiro`: ela foi tomada em Modificar, no lugar do gestor."""
    if not solicitacao.user.email:
        return
    no_lugar = ", no lugar do gestor" if pelo_financeiro else ""
    _avisar_decisao(
        solicitacao,
        [solicitacao.user.email],
        f"Solicitação de Reembolso {'Aprovada' if aprovado else 'Rejeitada'} pelo {'Financeiro' if no_lugar else 'Gestor'}",
        f"Seu pedido foi {'aprovado' if aprovado else 'rejeitado'} pelo {'financeiro' if no_lugar else 'gestor'}{no_lugar}",
        aprovado,
        ("Data da aprovação" if no_lugar else "Data da aprovação pelo gestor") if aprovado else "Data da rejeição",
        solicitacao.aprovado_em_gestor,
        solicitacao.motivo_rejeicao_gestor,
        "A solicitação agora aguarda aprovação do gestor administrativo." if aprovado
        else "financeiro" if no_lugar else "gestor",
    )


def _enviar_email_aprovacao_final(solicitacao, aprovado=True):
    """Avisa quem pediu, e o gestor, que o financeiro aprovou ou rejeitou."""
    dono, (email_gestor, nome_gestor) = solicitacao.user.email, gestor_indicado(solicitacao)
    cartas = [(dono, "Seu pedido", "")]
    if (email_gestor or "").lower() != (dono or "").lower():
        cartas.append((email_gestor, f"O pedido de {nome_de(solicitacao.user)}", nome_gestor))
    for para, qual, nome in cartas:
        if not para:
            continue
        _avisar_decisao(
            solicitacao,
            [para],
            "Solicitação de Reembolso " + ("Aprovada" if aprovado else "Rejeitada pelo Gestor Administrativo"),
            f"{qual} foi " + ("aprovado" if aprovado else "rejeitado pelo financeiro"),
            aprovado,
            "Data da aprovação final" if aprovado else "Data da rejeição",
            solicitacao.aprovado_em_gestor_admin,
            solicitacao.motivo_rejeicao_gestor_admin,
            "O reembolso será processado conforme os procedimentos internos." if aprovado else "gestor administrativo",
            nome,
        )


def _pedir_decisao(sol, request, para, assunto, titulo, situacao, aviso):
    """Avisa quem precisa decidir, com o botão que abre a tela de aprovação."""
    url = url_publica(request, reverse("intra:aprovar_reembolsos"))
    nome, valor = nome_de(sol.user), _moeda(sol.valor_total)
    linhas = [
        ("ID", sol.pk),
        ("Solicitante", f"{nome} ({sol.user.email})"),
        ("Valor total", valor),
        ("Centro de custo", sol.centro_custo),
        ("Data da solicitação", _quando(sol.criado_em)),
        ("Status", situacao),
    ]
    texto = _texto("Olá", titulo, linhas, f"{aviso}\n\nPara visualizar e processar a solicitação, acesse:\n{url}")
    _enviar(sol, assunto, para, texto, "pedir_decisao", {
        "titulo": titulo,
        "aviso": aviso,
        "linhas": linhas,
        "url": url,
    })


def _enviar_email_nova_solicitacao_gestor(solicitacao, request, email_gestor, voltou=False):
    """Avisa o gestor que chegou um pedido para a primeira aprovação."""
    if not email_gestor:
        return
    _pedir_decisao(
        solicitacao,
        request,
        [email_gestor],
        "Nova Solicitação de Reembolso Aguardando sua Aprovação - " + empresa.atual().nome,
        "Novo pedido de reembolso para aprovar",
        "Pendente - Aguardando sua aprovação",
        "Este pedido já tinha sido aprovado e mudou. O histórico mostra o que mudou. Confira e aprove ou rejeite."
        if voltou
        else "Alguém indicou você como gestor. Confira os comprovantes e aprove ou rejeite.",
    )


def avisar_os_que_esperam(pedidos, request, email_gestor):
    """Os pedidos que passaram a esperar por este gestor: um e-mail cada."""
    correio.mandar([partial(_enviar_email_nova_solicitacao_gestor, sol, request, email_gestor) for sol in pedidos])


def _enviar_email_nova_solicitacao_gestor_admin(solicitacao, request):
    """Avisa o financeiro que um pedido espera a segunda aprovação."""
    todos = list(financeiro_ativo())
    podem = [
        user for user in todos
        if not empresa.bloqueia_proprio_pedido(user, solicitacao)
        and not empresa.bloqueia_segunda_aprovacao(user, solicitacao)
    ]
    # Se ninguém pode decidir, avisa todos: sem isso, o pedido ficaria parado sem ninguém saber.
    # Contas antigas podem ter o mesmo e-mail.
    para = list({user.email.lower(): user.email for user in podem or todos if user.email}.values())
    if not para:
        return
    if gestor_decidiu(solicitacao):
        assunto, titulo, estado = "Aprovada pelo Gestor", "Pedido aprovado pelo gestor", "Aprovada pelo Gestor"
    else:
        assunto, titulo, estado = "com a Primeira Aprovação", "Pedido com a primeira aprovação", "Primeira aprovação feita"
    _pedir_decisao(
        solicitacao,
        request,
        para,
        f"Nova Solicitação de Reembolso {assunto} - Aguardando Aprovação Administrativa",
        f"{titulo}, falta sua aprovação" if podem else f"{titulo}, falta outra pessoa aprovar",
        f"{estado} - Aguardando Aprovação Administrativa",
        "A primeira aprovação já foi feita. Confira e aprove para programar o pagamento, ou rejeite." if podem
        else "Pelas regras da empresa, ninguém do financeiro pode aprovar este pedido hoje. "
        "Dê acesso de financeiro a outra pessoa, ou troque a regra em Configurações.",
    )


def _enviar_texto(assunto, texto, para):
    """Devolve se o e-mail saiu. Quem chama conta à pessoa quando não saiu."""
    para = [e for e in para if e]
    if not para:
        return False
    try:
        send_mail(f"{empresa.atual().nome} - {assunto}", texto, settings.DEFAULT_FROM_EMAIL, para)
    except Exception as erro:  # o texto do erro traz o e-mail da pessoa
        logger.error("Falha ao enviar e-mail: %s (%s)", assunto, type(erro).__name__)
        return False
    return True


def avisar_troca(quem, email, o_que, novo_email=""):
    """Conta à dona da conta o que mudou no cadastro dela. Vai para o e-mail que ela tinha."""
    assunto, mudou = {
        MudancaAcesso.SENHA: ("Sua senha foi trocada", "trocou a senha da sua conta"),
        MudancaAcesso.EMAIL: ("Seu e-mail de acesso mudou", f"trocou o e-mail da sua conta para {novo_email}"),
        MudancaAcesso.PAGAMENTO: (
            "Seus dados de pagamento mudaram",
            "trocou o PIX ou a conta do seu cadastro. Confira em Meu perfil antes do próximo pedido",
        ),
        MudancaAcesso.CELULAR_TIRADO: (
            "O código do celular foi desligado",
            "desligou o código do celular da sua conta. Para entrar, agora basta a senha",
        ),
    }[o_que]
    # O nome é digitado pela própria pessoa: vai com o e-mail, para não se passar por outra.
    conta = quem.email or quem.get_username()
    return _enviar_texto(
        assunto,
        f"Olá,\n\n{nome_de(quem) or conta} ({conta}), do financeiro, {mudou}.\n\n"
        "Se você não pediu essa troca, avise o administrador da plataforma.",
        [email],
    )


def avisar_codigo_do_celular(email, mudou):
    """A própria pessoa mexeu. O aviso é para quando não foi ela."""
    return _enviar_texto(
        "Código do celular",
        f"Olá,\n\nO código do celular, pedido depois da senha, {mudou} na sua conta.\n\n"
        "Se não foi você, troque a sua senha e avise o financeiro ou o administrador da plataforma.",
        [email],
    )


def avisar_rascunho_parado(sol, apaga_em, link):
    """Conta a quem fez o rascunho que ele será apagado. Devolve se o e-mail saiu."""
    return _enviar_texto(
        f"Seu rascunho #{sol.pk} será apagado",
        f"Olá, {nome_de(sol.user)},\n\nO rascunho de reembolso #{sol.pk} não é salvo há muito tempo. "
        f"Se nada mudar, ele e os comprovantes podem ser apagados a partir de {localtime(apaga_em):%d/%m/%Y}.\n\n"
        f"Para continuar com ele, abra e envie, ou salve de novo:\n{link}\n\n"
        "Se não precisa mais dele, não é preciso fazer nada.",
        [sol.user.email],
    )


def avisar_envelope_interrompido(sol, request, o_que_houve, confira=""):
    """Conta ao financeiro que o DocuSign não vai mais receber as assinaturas. Devolve se o e-mail saiu."""
    link = url_publica(request, reverse("intra:ultimos_reembolsos"))
    return _enviar_texto(
        f"Falta assinar a solicitação #{sol.pk}",
        f"Olá,\n\nO documento da solicitação #{sol.pk}, de {_moeda(sol.valor_total)}, {o_que_houve} no DocuSign, e "
        f"falta assinatura. {confira + ' ' if confira else ''}O pagamento continua registrado.\n\n"
        f"Para mandar outro, use Pedir assinatura em:\n{link}",
        financeiro_ativo().values_list("email", flat=True),
    )


def avisar_exclusao_pedida(request, pessoa):
    """Avisa o financeiro que alguém pediu a exclusão dos dados."""
    link = url_publica(request, reverse("intra:gestao_cadastro_editar", args=[pessoa.pk]))
    saiu = _enviar_texto(
        "Pedido de exclusão de dados",
        f"Olá,\n\n{nome_de(pessoa)} pediu a exclusão dos dados pessoais.\n\n"
        f"Veja o que será apagado e responda em:\n{link}",
        financeiro_ativo().values_list("email", flat=True),
    )
    if not saiu:
        correio.nao_saiu()


def avisar_exclusao_respondida(request, email, motivo="", guardados=0, decididos=0):
    """Resposta a quem pediu. Vai para o e-mail que a conta tinha."""
    aviso = url_publica(request, reverse("intra:privacidade"))
    if motivo:
        texto = f"Seu pedido de exclusão de dados não foi atendido agora.\n\nMotivo: {motivo}"
    else:
        texto = "Sua conta e seus dados pessoais foram excluídos."
        if guardados:
            texto += (
                f"\n\n{guardados} pedido(s) que estão ou já estiveram pagos continuam guardados, com seu nome e "
                f"os dados do pagamento, por {settings.PRAZO_GUARDA_ANOS} anos depois da conclusão, do "
                "pagamento, se faltou assinatura, ou, se terminou rejeitado ou como rascunho, do último registro no "
                "histórico."
            )
        if decididos:
            texto += (
                f"\n\nSeu nome continua em {decididos} pedido(s) de colegas que você decidiu ou assinou, enquanto "
                "esses pedidos existirem. Nos que você assinou, ficam também o e-mail, o endereço IP e o navegador "
                "usados na assinatura."
            )
        texto += (
            "\n\nSe você já usou outro e-mail na plataforma, ele pode continuar escrito no histórico de pedidos "
            "de colegas. Para tirá-lo, diga ao financeiro qual era."
        )
    if not _enviar_texto("Exclusão de dados", f"Olá,\n\n{texto}\n\nAviso de privacidade:\n{aviso}", [email]):
        correio.nao_saiu()
