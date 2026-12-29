"""Código do celular: além da senha, seis números de um aplicativo autenticador (TOTP, RFC 6238).

Quem entra com a senha fica com a sessão presa (`FALTA`) até digitar o código. `SegundoFatorMiddleware` só deixa
a sessão presa abrir a tela do passo que falta, venha a entrada do login ou do painel. A marca é posta ao entrar:
ligar o código ou torná-lo obrigatório não interrompe quem já está com uma tela aberta.
"""
import base64
import hashlib
import hmac
import re
import secrets
import unicodedata
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth.signals import user_logged_in
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone
from django.utils.safestring import mark_safe
from reportlab.graphics.barcode import qrencoder

from . import emails, empresa, protecao, segundo_plano, tentativas
from .models import MudancaAcesso, RegraUsuario, SegundoFator
from .permissao import tem_papel
from .pessoas import travar_contas

FALTA = "falta_segundo_fator"
SEGREDO_NOVO = "segundo_fator_novo"
CODIGO, CADASTRAR = "codigo", "cadastrar"  # o que falta para a sessão presa
PASSO = 30  # segundos
RESERVAS = 10
LETRAS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # sem I, L, O, 0 e 1, que se confundem no papel
TAMANHO_RESERVA = 12
RESERVA = re.compile(f"[{LETRAS}]{{{TAMANHO_RESERVA}}}")
ERRADO = (
    "Código incorreto ou vencido. Digite o que o aplicativo mostra agora. "
    "Se não resolver, confira se a data e a hora do celular estão automáticas."
)
REPETIDO = "Este código já foi usado. Espere o aplicativo mostrar o próximo."
RESERVA_ERRADA = "Código de reserva incorreto ou já usado."
MUITOS = "Muitos códigos errados. Entre com um código de reserva ou espere 24 horas."
JA_ENVIADO = (
    "Esta tela já tinha sido enviada, e o código do celular está ligado. "
    "Se não guardou os códigos de reserva, gere outros abaixo."
)
VAZIO = "Digite o código do celular."
MUDOU = "O código do celular desta conta mudou enquanto esta tela estava aberta. Confira e tente de novo."


def do_usuario(user):
    return SegundoFator.objects.filter(user=user).first()


def exigido(user):
    """A empresa pode obrigar quem vê CPF e PIX de todos: o financeiro e os administradores."""
    if settings.DEMO or not empresa.atual().exigir_segundo_fator:
        return False
    return user.is_superuser or user.is_staff or tem_papel(user, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)


def falta(request):
    """O passo que a sessão ainda deve, ou vazio. Confere na hora: o código pode ter sido tirado enquanto isso."""
    if not request.session.get(FALTA) or not request.user.is_authenticated:
        return ""
    if passo := _passo(request.user):
        return passo
    del request.session[FALTA]
    return ""


def _passo(user):
    if settings.DEMO:  # as contas são de todos: um visitante trancaria os outros
        return ""
    if SegundoFator.objects.filter(user=user).exists():
        return CODIGO
    return CADASTRAR if exigido(user) else ""


@receiver(user_logged_in)
def _entrou(sender, request, user, **kwargs):
    if _passo(user):
        request.session[FALTA] = True
    else:
        request.session.pop(FALTA, None)


def liberar(request):
    request.session.pop(FALTA, None)
    request.session.cycle_key()


# --- Códigos ---


def novo_segredo():
    return base64.b32encode(secrets.token_bytes(20)).decode()


def segredo_em_aberto(request):
    """O segredo mostrado na tela, até ser confirmado. O mesmo ao recarregar, para o QR code já lido continuar valendo."""
    try:
        return protecao.decifrar(request.session[SEGREDO_NOVO])
    except (KeyError, protecao.ChaveErrada):
        segredo = novo_segredo()
        request.session[SEGREDO_NOVO] = protecao.cifrar(segredo)
        return segredo


def repetido(request):
    """A página recarregada depois de ligar envia tudo de novo, e o segredo já saiu da sessão."""
    return SEGREDO_NOVO not in request.session and SegundoFator.objects.filter(user=request.user).exists()


def _passo_do_relogio():
    return int(timezone.now().timestamp()) // PASSO


def codigo(segredo, passo):
    resumo = hmac.digest(base64.b32decode(segredo), passo.to_bytes(8, "big"), hashlib.sha1)
    inicio = resumo[-1] & 15
    return f"{(int.from_bytes(resumo[inicio:inicio + 4], 'big') & 0x7FFFFFFF) % 10**6:06d}"


def _limpo(texto):
    return re.sub(r"[\s-]", "", unicodedata.normalize("NFKC", texto or "")).upper()


def _passo_do_codigo(segredo, texto):
    """O maior passo, entre o anterior, o atual e o próximo, em que este código vale. O relógio do celular pode variar."""
    agora = _passo_do_relogio()
    certos = [p for p in (agora - 1, agora, agora + 1) if hmac.compare_digest(codigo(segredo, p).encode(), _limpo(texto).encode())]
    return max(certos, default=None)


def _novas_reservas():
    return ["".join(secrets.choice(LETRAS) for _ in range(TAMANHO_RESERVA)) for _ in range(RESERVAS)]


def legivel(reserva):
    return "-".join(reserva[i:i + 4] for i in range(0, len(reserva), 4))


def _travar(user):
    """Chame dentro de uma transação. A conta vem antes do código, como na exclusão de dados."""
    conta = travar_contas(user.pk).get(user.pk)
    return SegundoFator.objects.select_for_update().filter(user=conta).first() if conta and conta.is_active else None


def _conferir(fator, texto):
    """O código do aplicativo, uma vez cada. Conta a tentativa antes de conferir."""
    if not _limpo(texto):
        return VAZIO
    contada = tentativas.registrar(tentativas.CODIGO, fator.user)
    if not contada:
        return MUITOS
    passo = _passo_do_codigo(fator.segredo, texto)
    if passo is None:
        return ERRADO
    if passo <= fator.ultimo_passo:
        tentativas.desfazer(contada)  # o código está certo: não é quem tenta adivinhar
        return REPETIDO
    fator.ultimo_passo = passo
    fator.save(update_fields=["ultimo_passo"])
    tentativas.limpar_codigos(fator.user)
    return ""


def _gastar_reserva(fator, texto):
    """Sem limite de tentativas: são 31^12 combinações. Assim, quem errou demais ainda tem por onde entrar."""
    limpo, guardadas = _limpo(texto), fator.reservas.split()
    if not RESERVA.fullmatch(limpo) or limpo not in guardadas:
        return RESERVA_ERRADA
    guardadas.remove(limpo)
    fator.reservas = " ".join(guardadas)
    fator.save(update_fields=["reservas"])
    tentativas.limpar_codigos(fator.user)
    _anotar(fator.user, fator.user, MudancaAcesso.RESERVA)
    return ""


@transaction.atomic
def conferir(user, texto="", reserva=""):
    """O código do aplicativo ou um de reserva. Devolve o erro, ou vazio se vale."""
    fator = _travar(user)
    if not fator:
        return MUDOU
    return _gastar_reserva(fator, reserva) if reserva else _conferir(fator, texto)


# --- Ligar, trocar de celular e desligar ---


def _anotar(pessoa, quem, o_que):
    MudancaAcesso.objects.create(pessoa=pessoa, quem=quem, o_que=o_que)


def _avisar(user, mudou):
    segundo_plano.depois(emails.avisar_codigo_do_celular, user.email, mudou)


def ligar(user, segredo, texto, atual="", reserva=""):
    """Liga, ou troca de celular se já estiver ligado. Devolve o erro e os códigos de reserva: um dos dois vem vazio."""
    erro, reservas, mudou = _ligar(user, segredo, texto, atual, reserva)
    if mudou:
        _avisar(user, mudou)
    return erro, [legivel(r) for r in reservas]


@transaction.atomic
def _ligar(user, segredo, texto, atual, reserva):
    conta = travar_contas(user.pk).get(user.pk)
    if not conta or not conta.is_active:
        return MUDOU, [], ""
    fator = SegundoFator.objects.select_for_update().filter(user=conta).first()
    # Antes de gastar o código do celular antigo.
    passo = _passo_do_codigo(segredo, texto)
    if passo is None:
        return ERRADO, [], ""
    if fator and fator.segredo == segredo:  # o mesmo envio, repetido: a pessoa ainda precisa ver os códigos de reserva
        return "", fator.reservas.split(), ""
    if fator and (erro := _gastar_reserva(fator, reserva) if reserva else _conferir(fator, atual)):
        return f"Celular atual: {erro}", [], ""
    reservas = _novas_reservas()
    SegundoFator.objects.update_or_create(user=conta, defaults={
        "segredo": segredo, "reservas": " ".join(reservas), "ultimo_passo": passo, "ligado_em": timezone.now(),
    })
    _anotar(conta, conta, MudancaAcesso.CELULAR_LIGADO)
    return "", reservas, "foi trocado para outro celular" if fator else "foi ligado"


@transaction.atomic
def novas_reservas(user, texto):
    """Troca os códigos de reserva. Os antigos deixam de valer. Devolve o mesmo que `ligar`."""
    fator = _travar(user)
    if erro := _conferir(fator, texto) if fator else MUDOU:
        return erro, []
    reservas = _novas_reservas()
    fator.reservas = " ".join(reservas)
    fator.save(update_fields=["reservas"])
    return "", [legivel(r) for r in reservas]


def desligar(user, texto="", reserva=""):
    """A própria pessoa. Devolve o erro, ou vazio."""
    erro = _desligar(user, texto, reserva)
    if not erro:
        _avisar(user, "foi desligado")
    return erro


@transaction.atomic
def _desligar(user, texto, reserva):
    if exigido(user):
        return "Na sua empresa, o código do celular é obrigatório para o seu acesso. Dá para trocar de celular."
    fator = _travar(user)
    if not fator:
        return MUDOU
    if erro := _gastar_reserva(fator, reserva) if reserva else _conferir(fator, texto):
        return erro
    fator.delete()
    _anotar(user, user, MudancaAcesso.CELULAR_TIRADO)
    return ""


def tirar(pessoa, quem):
    """Para quem perdeu o celular. Chame dentro de uma transação, com a conta travada. Devolve se havia o que tirar."""
    tirados, _ = SegundoFator.objects.filter(user=pessoa).delete()
    if tirados:
        tentativas.limpar_codigos(pessoa)
        _anotar(pessoa, quem, MudancaAcesso.CELULAR_TIRADO)
    return bool(tirados)


# --- QR code ---


def endereco(user, segredo):
    """O que o aplicativo lê: a conta, a empresa e o segredo."""
    nome = empresa.atual().nome.replace(":", " ")
    conta = (user.email or user.get_username()).replace(":", " ")
    return f"otpauth://totp/{quote(nome)}:{quote(conta)}?secret={segredo}&issuer={quote(nome)}"


def qr_code(texto):
    """SVG feito aqui: o segredo não passa por nenhum serviço de fora."""
    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(texto)
    qr.make()
    lado = qr.getModuleCount()
    pontos = "".join(f"M{x} {y}h1v1h-1z" for y in range(lado) for x in range(lado) if qr.isDark(y, x))
    return mark_safe(  # só números
        f'<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="-4 -4 {lado + 8} {lado + 8}" role="img" '
        f'aria-label="QR code para o aplicativo autenticador" shape-rendering="crispEdges">'
        f'<path fill="#fff" d="M-4 -4h{lado + 8}v{lado + 8}h-{lado + 8}z"/><path d="{pontos}"/></svg>'
    )
