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
    antes: str  # a palavra que vem antes do número grande
    numero: str
    comeco: str  # como a empresa começa: é o que muda de um plano para o outro
    preco: str = ""  # vazio: "Valor na proposta"

    @property
    def faixa(self):
        """Quantas pessoas pedem reembolso. Quem só aprova, paga ou consulta não conta."""
        return f"{self.antes} {self.numero}"

    def __str__(self):
        return f"{self.nome} ({self.faixa} pessoas que pedem reembolso)"


PLANOS = (
    Plano("essencial", "Essencial", "até", "30", "Vocês cadastram, com o manual e uma conversa por vídeo."),
    Plano("acompanhado", "Acompanhado", "de 31 a", "120",
          "Cadastramos os primeiros com vocês e treinamos gestores e financeiro."),
    Plano("sob-medida", "Sob medida", "mais de", "120", "Desenhamos com vocês os cadastros e o começo por etapas."),
)
FAIXAS = [plano.faixa.capitalize() for plano in PLANOS]
ASSINAR, DEMONSTRACAO, ENVIADO = "assinar", "demonstracao", "enviado"
ASSUNTOS = {ASSINAR: "Reeflua: pedido de contratação", DEMONSTRACAO: "Reeflua: pedido de demonstração"}
CONVERSAS = {
    "": "Olá! Quero conhecer a Reeflua.",
    DEMONSTRACAO: "Olá! Quero agendar uma demonstração da Reeflua.",
    ASSINAR: "Olá! Quero contratar a Reeflua.",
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
    texto = CONVERSAS[tipo] + (f" Plano {plano}." if plano else "")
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
