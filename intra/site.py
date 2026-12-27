"""Site de apresentação da Reeflua: o que aparece antes do login.

Só existe com SITE_ATIVO ligado. Numa instalação de cliente fica desligado, e a raiz leva ao login.
O site não cria conta nem cobra: o pedido vai por e-mail a SITE_EMAIL, e uma pessoa responde. Onde não sai e-mail,
como na demonstração, o WhatsApp entra no lugar do formulário.
"""
import logging
from dataclasses import dataclass
from urllib.parse import quote

from django.conf import settings
from django.core.mail import EmailMessage

from . import tentativas

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Plano:
    codigo: str
    nome: str
    tamanho: str
    antes: str  # a palavra que vem antes do número grande
    numero: str
    comeco: str  # como a empresa começa: é o que muda de um plano para o outro
    preco: str = ""  # vazio: "Valor na proposta"


PLANOS = (
    Plano("essencial", "Essencial", "Até 150 pessoas", "até", "150",
          "Vocês fazem os cadastros com o manual e uma conversa por vídeo."),
    Plano("acompanhado", "Acompanhado", "De 151 a 500 pessoas", "de 151 a", "500",
          "Fazemos os primeiros cadastros com vocês e treinamos gestores e financeiro."),
    Plano("sob-medida", "Sob medida", "Mais de 500 pessoas", "mais de", "500",
          "Desenhamos juntos os cadastros e o começo por etapas."),
)
TAMANHOS = [plano.tamanho for plano in PLANOS]
ASSINAR, DEMONSTRACAO, ENVIADO = "assinar", "demonstracao", "enviado"
ASSUNTOS = {ASSINAR: "Reeflua: pedido de assinatura", DEMONSTRACAO: "Reeflua: pedido de demonstração"}
CONVERSAS = {
    "": "Olá! Quero conhecer a Reeflua.",
    DEMONSTRACAO: "Olá! Quero agendar uma demonstração da Reeflua.",
    ASSINAR: "Olá! Quero assinar a Reeflua.",
    ENVIADO: "Olá! Acabei de mandar um pedido pelo site da Reeflua.",
}

SAINDO = "Este pedido já está sendo enviado. Espere um minuto antes de tentar de novo."
CHEIO = "Recebemos muitos pedidos agora, e o seu não foi enviado. Tente de novo em uma hora."
FALHOU = "Não conseguimos enviar. O que você escreveu continua aqui: tente de novo em alguns minutos."


def ligado():
    """Sem endereço, ou na demonstração, que não manda e-mail, o formulário não aparece."""
    return bool(settings.SITE_EMAIL) and not settings.DEMO


def whatsapp(tipo="", plano=None):
    """Link que abre a conversa com a mensagem pronta. Vazio sem número. Nada do que a pessoa escreveu vai no endereço."""
    if not settings.SITE_WHATSAPP:
        return ""
    texto = CONVERSAS[tipo] + (f" Plano {plano.nome} ({plano.tamanho.lower()})." if plano else "")
    return f"https://wa.me/{settings.SITE_WHATSAPP}?text={quote(texto, safe='')}"


def enviar(tipo, email, campos):
    """`campos`: pares de rótulo e valor. Devolve a mensagem de erro, ou vazio se o e-mail saiu."""
    texto = "\n".join(f"{rotulo}: {valor}" for rotulo, valor in campos if valor)
    # O mesmo pedido, de novo, não vira outro e-mail. "Recebido" só se o primeiro já saiu.
    anotado, recusa = tentativas.anotar_pedido_do_site(email, f"{tipo}\n{texto}")
    if recusa:
        return {tentativas.SITE_SAIU: "", tentativas.SITE_SAINDO: SAINDO, tentativas.SITE_CHEIO: CHEIO}[recusa]
    try:
        enviados = EmailMessage(
            ASSUNTOS[tipo],
            f"{texto}\n\nPara responder, use o botão Responder: a mensagem vai para {email}.",
            to=[settings.SITE_EMAIL],
            reply_to=[email],
        ).send()
    except Exception:
        logger.exception("O pedido feito no site não saiu por e-mail")
        enviados = 0
    if not enviados:
        tentativas.pedido_do_site_falhou(anotado)
        return FALHOU
    tentativas.confirmar_pedido_do_site(anotado)
    return ""
