"""Dados pessoais: cópia para a pessoa, pedido de exclusão e prazo de guarda.

O que se apaga e o que fica:

- Cadastro, dados bancários, senha, rascunhos e pedidos nunca pagos: apagados na exclusão.
- Pedidos pagos, ou que já estiveram pagos: ficam, com o nome de quem recebeu, até vencer o prazo de guarda da
  empresa (PRAZO_GUARDA_ANOS), contado da conclusão ou, se faltou assinatura, do pagamento. Depois, `python manage.py limpar_dados` os apaga.
- Rejeitado nunca pago: o mesmo comando o apaga um ano depois da rejeição ou do último registro no histórico.
- Rascunho nunca pago e parado há um ano: o mesmo comando o apaga, 30 dias depois do aviso a quem o fez
  (`lembretes.py`). Sem aviso que tenha saído, ele fica.
- Registro de quem consultou os dados: fica pelo mesmo prazo e sai no mesmo comando, ou
  antes, junto com a conta, quando não resta pedido ligado à pessoa excluída.
"""
import json
import logging
import os
import re
import zipfile
from datetime import timedelta
from functools import reduce
from io import BytesIO
from operator import or_

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Font

from . import assinaturas, empresa, gestores, tentativas
from .arquivos import EmSequencia, Temporario
from .formulario import CAMPOS_DE_PAGAMENTO
from .models import (
    AssinaturaReembolso,
    ConsultaDados,
    DocumentoAssinatura,
    EnvioNoMes,
    ExclusaoPedido,
    MudancaRegra,
    GestorAutorizado,
    HistoricoReembolso,
    ItemReembolso,
    MudancaAcesso,
    PedidoExclusao,
    PerfilSolicitante,
    RegraUsuario,
    SegundoFator,
    SolicitacaoReembolso as S,
    TentativaAcesso,
)
from .pessoas import EXCLUIDA, SEM_CONTA, foi_excluida, nome_de
from .situacao import _get_status_descritivo, nome_da_situacao
from .textos import FORA_DO_XML

logger = logging.getLogger(__name__)
User = get_user_model()

PAGAMENTO = ("PAGAMENTO_REALIZADO", "PAGAMENTO_DESFEITO", "CONCLUSAO_DESFEITA")
PAGO = (  # está pago ou já esteve
    Q(pago=True) | Q(concluido=True)
    | Q(pk__in=HistoricoReembolso.objects.filter(acao__in=PAGAMENTO).values("solicitacao_id"))
)
ENCERRADO = Q(concluido=True) | Q(status__in=[S.STATUS_RASCUNHO, S.STATUS_REJEITADO], pago=False)


class NaoPodeExcluir(Exception):
    """Mensagem pronta para mostrar à pessoa."""


# --- Cópia dos dados ---


def _texto(valor):
    if valor is None:
        return ""
    if isinstance(valor, bool):
        return "Sim" if valor else "Não"
    if hasattr(valor, "tzinfo"):
        return timezone.localtime(valor).strftime("%d/%m/%Y %H:%M")
    if hasattr(valor, "strftime"):
        return valor.strftime("%d/%m/%Y")
    return str(valor)


def _aba(livro, titulo, cabecalho, linhas):
    aba = livro.create_sheet(titulo)
    aba.append(cabecalho)
    for celula in aba[1]:
        celula.font = Font(bold=True)
    for numero, linha in enumerate(linhas, 2):
        for coluna, valor in enumerate(linha, 1):
            celula = aba.cell(numero, coluna, FORA_DO_XML.sub("", _texto(valor))[:32000])
            celula.data_type = "s"  # "=..." digitado por alguém é texto, não fórmula
    for coluna in aba.columns:
        maior = max(len(str(c.value or "")) for c in coluna)
        aba.column_dimensions[coluna[0].column_letter].width = min(maior + 2, 60)
    aba.freeze_panes = "A2"


def _campos(objeto, fora=()):
    """Pares de rótulo e valor de um registro, para nenhum campo novo ficar de fora."""
    for campo in objeto._meta.fields:
        if campo.name in fora or campo.is_relation:
            continue
        exibir = getattr(objeto, f"get_{campo.name}_display", None)
        yield str(campo.verbose_name), exibir() if exibir else getattr(objeto, campo.name)


def _planilha(user, pedidos):
    livro = Workbook()
    livro.remove(livro.active)
    perfil = PerfilSolicitante.objects.filter(user=user).first()
    cadastro = [
        ("E-mail", user.email),
        ("Conta criada em", user.date_joined),
        ("Último acesso", user.last_login),
        ("Permissões", ", ".join(r.get_role_display() for r in user.regras_usuario.all()) or "Solicitante"),
        ("Código do celular", SegundoFator.objects.filter(user=user).values_list("ligado_em", flat=True).first() or "Desligado"),
    ]
    if perfil:
        cadastro += _campos(perfil, {"id"})
    _aba(livro, "Cadastro", ["Dado", "Valor"], cadastro)

    fora = {"id", "envelope_id_docusign", "status_docusign", "aprovado_em", "motivo_rejeicao"}
    linhas = [[("Pedido", p.pk), *_campos(p, fora)] for p in pedidos]
    rotulos = [r for r, _ in linhas[0]] if linhas else ["Pedido"]
    _aba(livro, "Pedidos", rotulos, [[v for _, v in linha] for linha in linhas])

    _aba(
        livro, "Despesas",
        ["Pedido", "Data", "Tipo", "Código", "Descrição", "Valor", "KM", "Comprovante", "Marca do arquivo (SHA-256)", "Chave da nota", "Nota em nome de"],
        [
            [p.pk, i.data_despesa, i.tipo_despesa, i.cod_despesa, i.descricao, i.valor, i.km, _nome_no_zip(p, i), i.digital, i.chave_nota, empresa.conclusao(i.nota_de, i.nota_regra)]
            for p in pedidos for i in p.itens.all()
        ],
    )
    _aba(
        livro, "Andamento", ["Pedido", "Data", "O que aconteceu", "Detalhe"],
        [[p.pk, h.criado_em, h.acao, h.descricao] for p in pedidos for h in p.historico.all()],
    )
    _aba(
        livro, "Decisões que tomei", ["Pedido", "Data", "Ação"],
        HistoricoReembolso.objects.filter(usuario=user).exclude(solicitacao__user=user)
        .order_by("criado_em").values_list("solicitacao_id", "criado_em", "acao"),
    )
    _aba(
        livro, "Assinaturas", ["Pedido", "Data", "Nome", "E-mail", "Endereço IP", "Navegador"],
        AssinaturaReembolso.objects.filter(usuario=user).values_list(
            "documento__solicitacao_id", "assinado_em", "nome", "email", "ip", "navegador"
        ),
    )
    _aba(
        livro, "Meses com pedido", ["Mês"],
        [[f"{mes:%m/%Y}"] for mes in EnvioNoMes.objects.filter(pessoa=user).values_list("mes", flat=True)],
    )
    saida = BytesIO()
    livro.save(saida)
    return saida.getvalue()


def _nome_no_zip(pedido, item):
    if not item.anexo:
        return ""
    return f"comprovantes/pedido-{pedido.pk}-{item.pk}-{os.path.basename(item.anexo.name)}"


def copia(user):
    """Arquivo ZIP com a planilha dos dados e os comprovantes da pessoa."""
    pedidos = list(
        S.objects.filter(user=user).order_by("pk").prefetch_related("itens", "historico")
    )
    faltam, seguidos = [], EmSequencia()
    # Acima de 10 MB vai para o disco, para não ocupar a memória do servidor.
    saida = Temporario(max_size=10 * 1024 * 1024)
    # Sem comprimir: foto, PDF e planilha já vêm comprimidos, e tentar de novo ocuparia o servidor inteiro à toa.
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_STORED) as pacote:
        pacote.writestr("meus-dados.xlsx", _planilha(user, pedidos))
        for pedido in pedidos:
            for item in pedido.itens.all():
                nome = _nome_no_zip(pedido, item)
                if not nome:
                    continue
                if not seguidos.segue(item.anexo.storage):
                    faltam.append(nome)
                    continue
                try:
                    origem = item.anexo.open("rb")
                except Exception as erro:
                    logger.exception("Comprovante do item #%s fora da cópia", item.pk)
                    seguidos.falhou(erro)
                    faltam.append(nome)
                    continue
                with origem, pacote.open(nome, "w") as destino:  # um erro aqui é do pacote inteiro, que sairia estragado
                    for parte in origem.chunks():
                        destino.write(parte)
        if faltam:
            pacote.writestr(
                "LEIA-ME.txt",
                "Não consegui incluir estes comprovantes agora. Baixe de novo mais tarde e, se eles continuarem de fora, "
                "peça ao financeiro:\n" + "\n".join(faltam),
            )
    saida.seek(0)
    return saida


# --- Apagar pedidos e arquivos ---


def _em_uso(nome):
    return (
        ItemReembolso.objects.filter(anexo=nome).exists()
        or DocumentoAssinatura.objects.filter(arquivo=nome).exists()
    )


def apagar_arquivos(arquivos, ficaram=None, seguidos=None):
    """Devolve quantos foram apagados. `ficaram`: lista que recebe um item por arquivo que não saiu.

    `seguidos`: numa página, o `EmSequencia` dela. O que ele não deixa tentar também fica para `limpar_dados`.
    """
    apagados = 0
    for armazenamento, nome in arquivos:
        if seguidos and not seguidos.segue(armazenamento):
            continue
        try:
            if not _em_uso(nome):
                armazenamento.delete(nome)
                apagados += 1
        except Exception as erro:
            # Fica sem dono, e `limpar_dados` tenta de novo. O texto do erro traz o nome do comprovante.
            logger.error("Não consegui apagar um arquivo (%s)", type(erro).__name__)
            if seguidos:
                seguidos.falhou(erro)
            if ficaram is not None:
                ficaram.append(nome)
    return apagados


def ja_foi_pago(sol):
    """Está pago ou já esteve: o registro fica guardado pelo prazo da empresa."""
    return sol.pago or sol.concluido or sol.historico.filter(acao__in=PAGAMENTO).exists()


def anotar_no_log(o_que, pk):
    """Só o número, fora do banco: se o banco se perder e uma cópia voltar, é daqui que sai o que excluir de novo."""
    transaction.on_commit(lambda: logger.info("Excluído: %s %s", o_que, pk))


def apagar_pedido(sol, por=None, abertos=None, anotado=False, ficaram=None, seguidos=None):
    """Apaga o pedido e, confirmada a gravação, os arquivos dele, e cancela o envelope que ainda espera assinatura.

    `por`: quem decidiu excluir, para o registro. `abertos` recebe pedido e envelope que o DocuSign não cancelou, e
    `ficaram`, os arquivos que não saíram. `seguidos`: o mesmo `EmSequencia` para todos os pedidos apagados numa página.
    Quem apaga vários na mesma gravação anota todos antes e passa `anotado`: remover arquivos demora, e pode parar no meio.
    """
    pk, envelope = sol.pk, sol.envelope_id_docusign

    def cancelar():
        # Aqui, o envelope que todos já assinaram também não tem o que cancelar.
        fechado = assinaturas.cancelar_no_docusign(
            pk, envelope, motivo="O pedido foi apagado.", bastam=assinaturas.ENVELOPE_ENCERRADO
        )
        if not fechado and abertos is not None:
            abertos.append((pk, envelope))

    if por:
        ExclusaoPedido.objects.create(
            pedido=sol.pk, quem=por, quem_nome=(nome_de(por) or por.get_username())[:200], pessoa=sol.user, valor=sol.valor_total,
            situacao=nome_da_situacao(_get_status_descritivo(sol)),
        )
    arquivos = [(i.anexo.storage, i.anexo.name) for i in sol.itens.all() if i.anexo]
    arquivos += [(d.arquivo.storage, d.arquivo.name) for d in sol.documentos_assinatura.all()]
    sol.delete()
    if not anotado:
        anotar_no_log("pedido", pk)
    transaction.on_commit(lambda: apagar_arquivos(arquivos, ficaram, seguidos))
    if envelope and (sol.status_docusign or "").lower() not in assinaturas.ENVELOPE_ENCERRADO:
        transaction.on_commit(cancelar)


# --- Exclusão da pessoa ---


def pedir_exclusao(user):
    """Registra o pedido. Devolve o registro e se ele é novo."""
    return PedidoExclusao.objects.get_or_create(user=user, situacao=PedidoExclusao.ABERTO)


def recusar_exclusao(user, por, motivo):
    """Responde que a exclusão não será feita. Devolve se havia pedido em aberto."""
    return PedidoExclusao.objects.filter(user=user, situacao=PedidoExclusao.ABERTO).update(
        situacao=PedidoExclusao.RECUSADO, resposta=motivo,
        decidido_por=por, decidido_em=timezone.now(),
    )


def impedimentos(user, por=None):
    """O que precisa ser resolvido antes de excluir, em frases prontas."""
    motivos = []
    if settings.DEMO:
        motivos.append("Na demonstração, a exclusão fica desligada.")
    if user.is_staff or user.is_superuser:
        motivos.append("A conta é de administrador. Tire essa permissão no painel antes.")
    if por and por.pk == user.pk:
        motivos.append("Outra pessoa do financeiro precisa excluir a sua conta.")
    proprios = S.objects.filter(user=user).exclude(ENCERRADO).count()
    if proprios:
        motivos.append(f"Há {proprios} pedido(s) em andamento feitos por esta pessoa.")
    dos_outros = (
        S.objects.filter(_indicado(user) | Q(aprovado_por_gestor=user))
        .exclude(user=user).exclude(ENCERRADO).count()
    )
    if dos_outros:
        motivos.append(f"Há {dos_outros} pedido(s) em andamento que dependem desta pessoa como gestor.")
    financeiro = RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
    if user.regras_usuario.filter(role=financeiro).exists() and not (
        RegraUsuario.objects.filter(role=financeiro, user__is_active=True).exclude(user=user).exists()
    ):
        motivos.append("É a única pessoa do financeiro. Autorize outra antes.")
    return motivos


def resumo(user):
    """O que será apagado e o que ficará guardado."""
    pedidos = S.objects.filter(user=user)
    return {
        "apaga": pedidos.exclude(PAGO).count(),
        "guarda": pedidos.filter(PAGO).count(),
        "decidiu": S.objects.exclude(user=user).filter(_participou(user)).distinct().count(),
        "docusign": pedidos.exclude(envelope_id_docusign=None).exclude(envelope_id_docusign="").count(),
        "anos": settings.PRAZO_GUARDA_ANOS,
    }


def _participou(user):
    return (
        Q(aprovado_por_gestor=user) | Q(aprovado_por_gestor_admin=user) | Q(aprovado_por=user)
        | Q(historico__usuario=user) | Q(documentos_assinatura__assinaturas__usuario=user)
    )


def _indicado(user):
    """Pedido de colega que traz o e-mail desta pessoa como gestor, mesmo sem ligação com a conta."""
    return Q(gestor=user) | Q(gestor=None, nome_gestor__iexact=user.email) if user.email else Q(gestor=user)


def _emails_que_usou(user):
    """O de agora e os antigos que ficaram nos pedidos ligados à conta, menos os que hoje são de outra pessoa."""
    antigos = S.objects.filter(gestor=user).exclude(nome_gestor=None).values_list("nome_gestor", flat=True)
    emails = {gestores.normalizar(e) for e in (user.email, *antigos) if e and "@" in e}
    return sorted(
        e for e in emails if not User.objects.filter(email__iexact=e).exclude(pk=user.pk).exists()
    )


def _tirar_do_historico(email):
    """O histórico dos colegas diz para quem o pedido foi: o e-mail sai, o resto da frase fica."""
    if not email:
        return
    inteiro = re.compile(rf"(?<![\w.+-]){re.escape(email)}(?![\w-]|\.\w)", re.IGNORECASE)
    for registro in HistoricoReembolso.objects.filter(descricao__icontains=email):
        # Um registro pode sair junto com o pedido dele enquanto isto roda: update não reclama.
        HistoricoReembolso.objects.filter(pk=registro.pk).update(
            descricao=inteiro.sub("pessoa excluída", registro.descricao)
        )


def tirar_email_dos_registros(user):
    """Quem não tem nome aparece pelo e-mail no que excluiu ou trocou, e o e-mail sai com a conta."""
    user.exclusoes_feitas.filter(quem_nome__contains="@").update(quem_nome="Pessoa excluída")
    MudancaRegra.objects.filter(quem=user, quem_nome__contains="@").update(quem_nome="Pessoa excluída")


def _tirar_do_painel(user, perfil, emails):
    """O registro de ações do painel guarda como a conta se chamava, também no que era ligado a ela."""
    def acoes(modelo, *texto, **filtro):
        return LogEntry.objects.filter(*texto, content_type=ContentType.objects.get_for_model(modelo), **filtro)

    da_conta = acoes(User, object_id=str(user.pk))
    # O papel ou o código já tirado não tem mais número que leve à conta: vale o texto, com cada nome que ela já teve.
    nomes = {user.get_username(), *emails, *da_conta.values_list("object_repr", flat=True)}
    de_outra = Q(username__in=nomes) | Q(email__in=nomes)
    for outra in User.objects.filter(de_outra).exclude(pk=user.pk):
        nomes -= {outra.get_username(), outra.email}
    papeis = [f"{nome} — {papel}" for nome in nomes for _, papel in RegraUsuario.ROLE_CHOICES]
    codigos = [f"Código do celular de {nome}" for nome in nomes]
    fora = {"object_repr": "Pessoa excluída"}
    na_lista = [f"{nome} ({situacao})" for nome in nomes for _, situacao in GestorAutorizado.SITUACAO_CHOICES]
    acoes(GestorAutorizado, object_repr__in=na_lista).update(**fora)
    acoes(RegraUsuario, object_repr__in=papeis).update(**fora)
    acoes(SegundoFator, object_repr__in=codigos).update(**fora)
    if perfil:
        acoes(PerfilSolicitante, object_id=str(perfil.pk)).update(**fora)
    for acao in da_conta.filter(change_message__startswith="[", change_message__contains='"object"'):  # cada papel mudado na tela da conta
        partes = json.loads(acao.change_message)
        for parte in partes:
            for mudou in parte.values():
                if "object" in mudou:
                    mudou["object"] = "Pessoa excluída"
        LogEntry.objects.filter(pk=acao.pk).update(change_message=json.dumps(partes))
    da_conta.update(**fora)


def _tem_registro(user, fora=()):
    return S.objects.filter(Q(user=user) | _participou(user)).exclude(pk__in=fora).exists()


def _completar_pagamento(sol, perfil):
    """Pedido antigo sem dados bancários usava os do cadastro no PDF. Passa a ter os seus."""
    if sol.forma_pagamento or not perfil or not perfil.forma_pagamento:
        return
    sol.forma_pagamento = perfil.forma_pagamento
    if perfil.forma_pagamento == "PIX":
        sol.pix_chave, sol.pix_banco, sol.pix_cpf = perfil.chave_pix, perfil.banco_pix, perfil.cpf_pix
    else:
        sol.transf_banco, sol.transf_agencia = perfil.banco, perfil.agencia
        sol.transf_conta_tipo, sol.transf_conta_numero = perfil.conta_tipo, perfil.conta_numero
        sol.transf_cpf = perfil.cpf_transferencia
    sol.save(update_fields=CAMPOS_DE_PAGAMENTO)


def excluir(user, por, pedido=None):
    """Apaga os dados pessoais. Devolve o resumo do que foi feito.

    `pedido`: o pedido de exclusão que a tela mostrava. Se ele não está mais em aberto, nada é apagado.
    """
    with transaction.atomic():
        # Duas pessoas do financeiro não se excluem ao mesmo tempo: a segunda espera aqui.
        financeiro = RegraUsuario.objects.filter(role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        list(financeiro.select_for_update().order_by("pk"))
        if por and not User.objects.filter(pk=por.pk, is_active=True).exists():
            raise NaoPodeExcluir("A sua conta não está mais ativa.")
        # A lista de gestores e os pedidos vêm antes da pessoa, na mesma ordem das outras telas: na ordem
        # inversa, uma espera a outra para sempre. Quem estava aprovando ou enviando termina, e os
        # impedimentos já contam com isso.
        # Também os e-mails que ela indicou ou decidiu: apagar a conta mexe neles.
        dela = GestorAutorizado.objects.filter(Q(indicado_por=user) | Q(decidido_por=user))
        gestores.travar(user.email, *dela.values_list("email", flat=True))
        ligados = Q(user=user) | _indicado(user) | Q(aprovado_por_gestor=user)
        list(S.objects.select_for_update().filter(ligados).order_by("pk"))
        pk = user.pk
        user = User.objects.select_for_update().filter(pk=pk).first()
        if not user or foi_excluida(user):
            raise NaoPodeExcluir("Esta pessoa já foi excluída.")
        abertos = PedidoExclusao.objects.select_for_update().filter(user=user, situacao=PedidoExclusao.ABERTO)
        if pedido and not abertos.filter(pk=pedido).first():
            raise NaoPodeExcluir(
                "O pedido de exclusão que esta tela mostrava foi cancelado ou já foi respondido. Nada foi apagado."
            )
        motivos = impedimentos(user, por)
        if motivos:
            raise NaoPodeExcluir(" ".join(motivos))
        feito = resumo(user)
        nome, email = nome_de(user), gestores.normalizar(user.email)
        if not nome or re.search(r"\S@\S", nome):  # sem nome, vale o e-mail, que não pode ficar no lugar dele
            nome = "Pessoa excluída"
        perfil = PerfilSolicitante.objects.filter(user=user).first()

        saem = []
        for sol in S.objects.select_for_update().filter(user=user).order_by("pk"):
            if ja_foi_pago(sol):
                _completar_pagamento(sol, perfil)
            else:
                saem.append(sol)
        anotar_no_log("conta", pk)
        for sol in saem:
            anotar_no_log("pedido", sol.pk)
        seguidos = EmSequencia()
        for sol in saem:
            apagar_pedido(sol, por=por, anotado=True, seguidos=seguidos)
        # Rascunhos e rejeitados de colegas que indicavam esta pessoa pedem outro gestor. No concluído sai o
        # e-mail, e quem aprovou ou assinou continua ligado pela conta, que só guarda o nome.
        emails = _emails_que_usou(user)
        S.objects.filter(_indicado(user), ENCERRADO, concluido=False).update(gestor=None, nome_gestor=None)
        S.objects.filter(_indicado(user)).update(nome_gestor=None)
        for usado in emails:
            _tirar_do_historico(usado)
            PerfilSolicitante.objects.filter(email_gestor__iexact=usado).update(nome_gestor="", email_gestor="")

        PedidoExclusao.objects.filter(user=user, situacao=PedidoExclusao.ABERTO).update(
            situacao=PedidoExclusao.ATENDIDO, decidido_por=por, decidido_em=timezone.now()
        )
        if email and not gestores.lista_e_de_outra(user, email):
            GestorAutorizado.objects.filter(email=email).delete()
        TentativaAcesso.objects.filter(chave__in=tentativas.chaves_da_conta(user)).delete()
        _tirar_do_painel(user, perfil, emails)
        user.pedidos_excluidos.update(pessoa=None)
        EnvioNoMes.objects.filter(pessoa=user).update(pessoa=None)
        tirar_email_dos_registros(user)
        user.regras_usuario.all().delete()
        SegundoFator.objects.filter(user=user).delete()
        PerfilSolicitante.objects.filter(user=user).delete()
        if _tem_registro(user):
            # O pagamento continua dizendo a quem foi feito e quem aprovou. O CNPJ só serve ao documento de quem pediu.
            pediu = perfil and S.objects.filter(user=user).exists()
            PerfilSolicitante.objects.create(
                user=user, nome_solicitante=nome[:200],
                tipo_pessoa=perfil.tipo_pessoa if pediu else "", cnpj=perfil.cnpj if pediu else "",
            )
            user.username = f"{SEM_CONTA}{user.pk}"
            user.email = user.first_name = user.last_name = ""
            user.is_active = False
            user.last_login = None
            user.set_unusable_password()
            user.save()
        else:
            user.delete()
    return feito


# --- Prazo de guarda ---


UM_ANO = timedelta(days=365.25)
AVISO_ANTES = timedelta(days=30)


def _limite():
    return timezone.now() - UM_ANO * settings.PRAZO_GUARDA_ANOS


def _sem_registro_desde(limite):
    return ~Q(pk__in=HistoricoReembolso.objects.filter(criado_em__gte=limite).values("solicitacao_id"))


def rascunhos_parados(ha):
    """Rascunhos que nunca foram pagos e que ninguém salva há este tempo."""
    limite = timezone.now() - ha
    return S.objects.annotate(parado_desde=Coalesce("rascunho_em", "criado_em")).filter(
        ~PAGO, _sem_registro_desde(limite), status=S.STATUS_RASCUNHO, parado_desde__lt=limite,
    )


def apaga_em(sol):
    """A partir de quando o rascunho avisado pode ser apagado, ou None."""
    if sol.status != S.STATUS_RASCUNHO or not sol.aviso_apagar_em:
        return None
    return max((sol.rascunho_em or sol.criado_em) + UM_ANO, sol.aviso_apagar_em + AVISO_ANTES)


def _regras():
    """Cada prazo: como se chama e quais pedidos venceram."""
    avisados = rascunhos_parados(UM_ANO).filter(aviso_apagar_em__lt=timezone.now() - AVISO_ANTES)
    ha_um_ano = timezone.now() - UM_ANO
    rejeitados = S.objects.annotate(
        do_gestor=Coalesce("aprovado_em_gestor", "criado_em"),
        do_financeiro=Coalesce("aprovado_em_gestor_admin", "criado_em"),
    ).filter(
        ~PAGO, _sem_registro_desde(ha_um_ano), status=S.STATUS_REJEITADO,
        criado_em__lt=ha_um_ano, do_gestor__lt=ha_um_ano, do_financeiro__lt=ha_um_ano,
    )
    return (
        # Conta da conclusão ou, sem todas as assinaturas, do pagamento, mesmo que o pedido tenha mudado depois. O que
        # já esteve pago e terminou rejeitado ou como rascunho não tem nenhuma das duas: vale o último registro.
        (
            f"Já pagos, há mais de {settings.PRAZO_GUARDA_ANOS} anos",
            Q(concluido=True, concluido_em__lt=_limite())
            | Q(concluido=False, pago=True, pago_em__lt=_limite())
            | Q(PAGO, ENCERRADO, _sem_registro_desde(_limite()), concluido=False),
        ),
        ("Rascunhos nunca pagos, parados há mais de 1 ano e avisados", Q(pk__in=avisados.values("pk"))),
        ("Rejeitados nunca pagos, há mais de 1 ano", Q(pk__in=rejeitados.values("pk"))),
    )


def pedidos_vencidos():
    """Pedidos cujo prazo de guarda terminou."""
    return S.objects.filter(reduce(or_, (quais for _, quais in _regras())))


def sem_data():
    """Pagos ou concluídos antigos, de quando a data não era gravada: não há de onde contar, e ninguém os apaga."""
    return list(S.objects.filter(
        Q(concluido=True, concluido_em=None) | Q(concluido=False, pago=True, pago_em=None)
    ).order_by("pk").values_list("pk", flat=True))


def vencidos_por_regra():
    """O nome de cada regra e os números dos pedidos que venceram por ela."""
    return [(nome, list(S.objects.filter(quais).order_by("pk").values_list("pk", flat=True))) for nome, quais in _regras()]


# Quem viu os dados e quem trocou a senha, o e-mail ou os dados de pagamento de cada pessoa.
REGISTROS = (ConsultaDados, MudancaAcesso)
# Estes têm o mesmo prazo, mas não saem com a conta: continuam dizendo o que foi feito e por quem.
SEM_CONTA_CONTINUAM = (ExclusaoPedido, MudancaRegra)


def _listar(armazenamento, pasta):
    try:
        pastas, arquivos = armazenamento.listdir(pasta)
    except FileNotFoundError:
        return
    yield from (f"{pasta}{a}" for a in arquivos if a)
    for p in pastas:
        yield from _listar(armazenamento, f"{pasta}{p}/")


PASTAS = (  # onde cada campo guarda
    (ItemReembolso._meta.get_field("anexo"), "reembolsos/anexos/"),
    (DocumentoAssinatura._meta.get_field("arquivo"), "reembolsos/assinaturas/"),
)


def arquivos_guardados():
    """Tudo o que está no lugar dos comprovantes e documentos, em uso ou não."""
    for campo, pasta in PASTAS:
        for nome in _listar(campo.storage, pasta):
            yield campo.storage, nome.replace("\\", "/")


def arquivos_sem_dono():
    """Comprovantes trocados ou de pedidos apagados. Ignora os do último dia."""
    usados = set(ItemReembolso.objects.exclude(anexo=None).values_list("anexo", flat=True))
    usados |= set(DocumentoAssinatura.objects.values_list("arquivo", flat=True))
    ontem = timezone.now() - timedelta(days=1)
    soltos = []
    for guarda, nome in arquivos_guardados():
        try:
            if nome not in usados and guarda.get_modified_time(nome) < ontem:
                soltos.append((guarda, nome))
        except FileNotFoundError:
            pass  # alguém o apagou enquanto a lista era feita
    return soltos


def contas_sem_registro(fora=()):
    """Pessoas excluídas cujos pedidos já venceram: o nome não precisa mais ficar.

    `fora`: pedidos que ainda existem, mas serão apagados na mesma limpeza.
    """
    fechadas = User.objects.filter(EXCLUIDA)
    return [u for u in fechadas if not _tem_registro(u, fora)]


def contar_vencidos():
    """O que `limpar_vencidos` apagaria agora, na mesma ordem."""
    pedidos = set(pedidos_vencidos().values_list("pk", flat=True))
    contas = contas_sem_registro(pedidos)
    # Os registros saem junto com a conta, mesmo dentro do prazo.
    vencidos = Q(criado_em__lt=_limite()) | Q(pessoa__in=contas)
    registros = sum(modelo.objects.filter(vencidos).count() for modelo in REGISTROS)
    registros += sum(modelo.objects.filter(criado_em__lt=_limite()).count() for modelo in SEM_CONTA_CONTINUAM)
    return len(pedidos), len(arquivos_sem_dono()), len(contas), registros


def limpar_vencidos(abertos=None, ficaram=None, sem_dono=True):
    """Apaga o que venceu. Devolve quantos pedidos, arquivos, nomes e registros foram apagados.

    `abertos`: lista que recebe os envelopes que o DocuSign não cancelou. `ficaram`: os arquivos que não saíram.
    `sem_dono`: se apaga também os arquivos que nenhum pedido usa. Eles não estão em cópia de segurança nenhuma.
    """
    registros = sum(m.objects.filter(criado_em__lt=_limite()).delete()[0] for m in REGISTROS + SEM_CONTA_CONTINUAM)
    pedidos = 0
    for pk in list(pedidos_vencidos().values_list("pk", flat=True)):
        with transaction.atomic():
            # Confere de novo com o pedido travado: ele pode ter sido reaberto durante a limpeza.
            if S.objects.select_for_update().filter(pk=pk) and (sol := pedidos_vencidos().filter(pk=pk).first()):
                apagar_pedido(sol, abertos=abertos, ficaram=ficaram)
                pedidos += 1
    arquivos = 0
    if sem_dono:
        soltos = arquivos_sem_dono()
        if ficaram:
            # O arquivo que não saiu com o pedido já está entre os sem dono, e tem aqui a segunda chance: conta uma vez só.
            nomes = {nome for _, nome in soltos}
            ficaram[:] = [nome for nome in ficaram if nome not in nomes]
        arquivos = apagar_arquivos(soltos, ficaram)
    contas = contas_sem_registro()
    for conta in contas:
        _, por_tipo = conta.delete()
        registros += sum(por_tipo.get(m._meta.label, 0) for m in REGISTROS)
    return pedidos, arquivos, len(contas), registros
