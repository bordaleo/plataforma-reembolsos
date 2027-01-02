import os
import re
from decimal import Decimal

from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator
from django.core.files.storage import FileSystemStorage
from django.utils import timezone
from django.utils.deconstruct import deconstructible

from .arquivos import NoDisco, no_s3
from .pessoas import conta_do_email
from .protecao import CampoProtegido
from .textos import CARTEIRA, erro_da_chave_da_carteira

VALOR_KM_PADRAO = Decimal("1.10")
ANEXO_REEMBOLSO_UPLOAD_PREFIX = "reembolsos/anexos/"
ANEXO_REEMBOLSO_MAX_NOME = 100  # o disco aceita nomes de até 255 bytes, e letra com acento ocupa dois


def anexo_reembolso_upload_to(instance, filename):
    """Gera caminho de upload com nome seguro e limitado ao max_length do campo."""
    name, ext = os.path.splitext(os.path.basename(filename))
    # O nome pode ter só símbolos, que o Django tira ou recusa.
    name = re.sub(r"[^-\w.]", "", name.strip().replace(" ", "_")).strip(".")[:ANEXO_REEMBOLSO_MAX_NOME]
    ext = re.sub(r"[^\w.]", "", ext)[:10]
    return f"{ANEXO_REEMBOLSO_UPLOAD_PREFIX}{name or 'comprovante'}{ext}"


def _aws_configurado():
    return bool(
        getattr(settings, "AWS_ACCESS_KEY_ID", "")
        and getattr(settings, "AWS_SECRET_ACCESS_KEY", "")
        and getattr(settings, "AWS_STORAGE_BUCKET_NAME", "")
    )


def get_media_storage():
    """Local em desenvolvimento; S3 quando AWS_* estiver configurado. Nos dois, os arquivos ficam cifrados."""
    if _aws_configurado():
        return no_s3()(location="", file_overwrite=False)
    return NoDisco()


@deconstructible
class MediaStorage(FileSystemStorage):
    """Storage local de anexos (compatível com migrações antigas)."""

    file_overwrite = False


class PerfilSolicitante(models.Model):
    """Dados obrigatórios do solicitante (primeiro acesso)."""

    CONTA_TIPO = [
        ("CORRENTE", "Conta Corrente"),
        ("POUPANCA", "Poupança"),
    ]

    FORMA_PAGAMENTO_CHOICES = [
        ("PIX", "PIX"),
        ("TRANSFERENCIA", "Transferência Bancária"),
    ]

    TIPO_PESSOA_CHOICES = [
        ("PF", "Pessoa Física"),
        ("PJ", "Pessoa Jurídica"),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="perfil_solicitante",
    )
    nome_solicitante = models.CharField("Nome do solicitante", max_length=200, blank=True)
    tipo_pessoa = models.CharField(
        "Tipo de pessoa",
        max_length=2,
        choices=TIPO_PESSOA_CHOICES,
        blank=True,
    )
    cnpj = models.CharField("CNPJ", max_length=18, blank=True)
    forma_pagamento = models.CharField(
        "Forma de Pagamento",
        max_length=20,
        choices=FORMA_PAGAMENTO_CHOICES,
        blank=True,
    )
    # Campos para PIX
    chave_pix = CampoProtegido("Chave PIX", max_length=100, blank=True)
    banco_pix = models.CharField("Banco (PIX)", max_length=100, blank=True)
    cpf_pix = CampoProtegido("CPF/CNPJ (PIX)", max_length=18, blank=True)
    # Campos para Transferência Bancária
    banco = models.CharField("Banco", max_length=100, blank=True)
    agencia = CampoProtegido("Agência", max_length=20, blank=True)
    conta_tipo = models.CharField(
        "Tipo de conta",
        max_length=10,
        choices=CONTA_TIPO,
        blank=True,
    )
    conta_numero = CampoProtegido("Conta Corrente ou Poupança", max_length=100, blank=True)
    cpf_transferencia = CampoProtegido("CPF/CNPJ (Transferência)", max_length=18, blank=True)
    # Campos de gestor (mantidos para compatibilidade, mas não mais obrigatórios no cadastro)
    nome_gestor = models.CharField("Nome do gestor", max_length=200, blank=True)
    email_gestor = models.EmailField("E-mail do gestor", max_length=200, blank=True)

    CONVITE_NA_FILA, CONVITE_SAINDO, CONVITE_ENVIADO, CONVITE_FALHOU = "FILA", "SAINDO", "ENVIADO", "FALHOU"
    CONVITE_CHOICES = [
        (CONVITE_NA_FILA, "Na fila"), (CONVITE_SAINDO, "Saindo"), (CONVITE_ENVIADO, "Enviado"),
        (CONVITE_FALHOU, "O endereço recusou"),
    ]
    convite = models.CharField("Convite", max_length=10, choices=CONVITE_CHOICES, blank=True, default="", db_default="")
    convite_em = models.DateTimeField("Última tentativa do convite", null=True, blank=True)

    class Meta:
        verbose_name = "Perfil do solicitante"
        verbose_name_plural = "Perfis dos solicitantes"

    @property
    def dados_completos(self):
        """True se todos os campos obrigatórios estão preenchidos.

        tipo_pessoa não bloqueia quem já tinha cadastro completo;
        a migração para PJ é opcional no perfil.
        """
        if not self.nome_solicitante or not self.nome_solicitante.strip():
            return False
        
        if not self.forma_pagamento:
            return False
        
        if self.forma_pagamento == "PIX":
            return bool(
                self.chave_pix and self.chave_pix.strip()
                and self.banco_pix and self.banco_pix.strip()
                and self.cpf_pix and self.cpf_pix.strip()
            )
        elif self.forma_pagamento == "TRANSFERENCIA" and self.banco == CARTEIRA:
            return not erro_da_chave_da_carteira(self.conta_numero) and bool((self.cpf_transferencia or "").strip())
        elif self.forma_pagamento == "TRANSFERENCIA":
            return bool(
                self.banco and self.banco.strip()
                and self.agencia and self.agencia.strip()
                and self.conta_tipo
                and self.conta_numero and self.conta_numero.strip()
                and self.cpf_transferencia and self.cpf_transferencia.strip()
            )
        
        return False

    def __str__(self):
        return self.nome_solicitante or str(self.user)


CAMPOS_DO_PIX = ("pix_chave", "pix_banco", "pix_cpf")
CAMPOS_DA_TRANSFERENCIA = (
    "transf_banco", "transf_agencia", "transf_conta_tipo", "transf_conta_numero", "transf_cpf",
)
CAMPOS_DA_CARTEIRA = ("transf_banco", "transf_conta_numero", "transf_cpf")


def campos_do_deposito(forma, banco):
    """Os campos que valem para a forma escolhida. O formulário manda também os que estavam escondidos."""
    if forma == "PIX":
        return CAMPOS_DO_PIX
    if forma == "TRANSFERENCIA":
        return CAMPOS_DA_CARTEIRA if banco == CARTEIRA else CAMPOS_DA_TRANSFERENCIA
    return CAMPOS_DO_PIX + CAMPOS_DA_TRANSFERENCIA


class SolicitacaoReembolso(models.Model):
    """Solicitação de reembolso enviada pelo usuário."""

    STATUS_PENDENTE = "PENDENTE"
    STATUS_RASCUNHO = "RASCUNHO"
    STATUS_APROVADO = "APROVADO"
    STATUS_REJEITADO = "REJEITADO"
    STATUS_AGUARDANDO_PAGAMENTO = "AGUARDANDO_PAGAMENTO"
    STATUS_PAGAMENTO_AGENDADO = "PAGAMENTO_AGENDADO"
    STATUS_PAGO_AGUARDANDO_ASSINATURAS = "PAGO_AGUARDANDO_ASSINATURAS"
    STATUS_ASSINADO_TODAS_PARTES = "ASSINADO_TODAS_PARTES"
    STATUS_CONCLUIDO = "CONCLUIDO"
    STATUS_CHOICES = [
        (STATUS_PENDENTE, "Pendente"),
        (STATUS_RASCUNHO, "Rascunho"),
        (STATUS_APROVADO, "Aprovado"),
        (STATUS_REJEITADO, "Rejeitado"),
        (STATUS_AGUARDANDO_PAGAMENTO, "Aprovado - Aguardando pagamento"),
        (STATUS_PAGAMENTO_AGENDADO, "Solicitação aprovada - Pagamento agendado"),
        (STATUS_PAGO_AGUARDANDO_ASSINATURAS, "Pago - Aguardando assinaturas"),
        (STATUS_ASSINADO_TODAS_PARTES, "Assinado por todas as partes"),
        (STATUS_CONCLUIDO, "Concluído"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="solicitacoes_reembolso",
    )
    centro_custo = models.CharField("Centro de custo", max_length=50, blank=True)
    cod_despesa = models.CharField("Código no orçamento", max_length=50)
    valor_total = models.DecimalField(
        "Valor total",
        max_digits=12,
        decimal_places=2,
        default=0,
    )
    criado_em = models.DateTimeField("Data da solicitação", auto_now_add=True)
    # Status geral (final) - será APROVADO apenas quando gestor admin aprovar
    status = models.CharField(
        "Status",
        max_length=50,
        choices=STATUS_CHOICES,
        default=STATUS_PENDENTE,
    )
    # Campos de aprovação do Gestor (primeiro nível)
    status_gestor = models.CharField(
        "Status do Gestor",
        max_length=50,
        choices=STATUS_CHOICES,
        default=STATUS_PENDENTE,
    )
    aprovado_por_gestor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reembolsos_aprovados_gestor",
    )
    aprovado_em_gestor = models.DateTimeField("Data da decisão do gestor", null=True, blank=True)
    motivo_rejeicao_gestor = models.CharField(
        "Motivo da rejeição pelo gestor",
        max_length=500,
        blank=True,
    )
    # Campos de aprovação do Gestor Administrativo (segundo nível)
    status_gestor_admin = models.CharField(
        "Status do Gestor Administrativo",
        max_length=50,
        choices=STATUS_CHOICES,
        default=STATUS_PENDENTE,
    )
    aprovado_por_gestor_admin = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reembolsos_aprovados_gestor_admin",
    )
    aprovado_em_gestor_admin = models.DateTimeField("Data da decisão do gestor administrativo", null=True, blank=True)
    motivo_rejeicao_gestor_admin = models.CharField(
        "Motivo da rejeição pelo gestor administrativo",
        max_length=500,
        blank=True,
    )
    # Campos legados (mantidos para compatibilidade, mas não mais usados)
    aprovado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reembolsos_aprovados",
    )
    aprovado_em = models.DateTimeField("Data da decisão", null=True, blank=True)
    motivo_rejeicao = models.CharField(
        "Motivo da rejeição",
        max_length=500,
        blank=True,
    )
    # Campo para marcar como concluído pelo gestor administrativo
    concluido = models.BooleanField(
        "Concluído",
        default=False,
        help_text="Marcado quando o gestor administrativo conclui a solicitação"
    )
    concluido_em = models.DateTimeField("Data da conclusão", null=True, blank=True)
    # Campo para marcar como pago
    pago = models.BooleanField(
        "Pago",
        default=False,
        help_text="Marcado quando o gestor administrativo marca como pago"
    )
    pago_em = models.DateTimeField("Data do pagamento", null=True, blank=True)
    # Campo para data de pagamento programada
    data_pagamento_programada = models.DateField(
        "Data de pagamento programada",
        null=True,
        blank=True,
        help_text="Data programada para o pagamento pelo gestor administrativo"
    )
    # Campos DocuSign
    envelope_id_docusign = models.CharField(
        "ID do Envelope DocuSign",
        max_length=200,
        blank=True,
        null=True,
    )
    status_docusign = models.CharField(
        "Status da Assinatura DocuSign",
        max_length=50,
        blank=True,
        null=True,
    )
    # Campos de forma de pagamento
    FORMA_PAGAMENTO_CHOICES = [
        ("PIX", "PIX"),
        ("TRANSFERENCIA", "Transferência Bancária"),
    ]
    forma_pagamento = models.CharField(
        "Forma de Pagamento",
        max_length=20,
        choices=FORMA_PAGAMENTO_CHOICES,
        blank=True,
        null=True,
    )
    # Campos para PIX
    pix_chave = CampoProtegido("Chave PIX", max_length=100, blank=True, null=True)
    pix_banco = models.CharField("Banco (PIX)", max_length=100, blank=True, null=True)
    pix_cpf = CampoProtegido("CPF/CNPJ (PIX)", max_length=18, blank=True, null=True)
    # Campos para Transferência
    transf_banco = models.CharField("Banco (Transferência)", max_length=100, blank=True, null=True)
    transf_agencia = CampoProtegido("Agência (Transferência)", max_length=20, blank=True, null=True)
    transf_conta_tipo = models.CharField(
        "Tipo de Conta (Transferência)",
        max_length=10,
        choices=PerfilSolicitante.CONTA_TIPO,
        blank=True,
        null=True,
    )
    transf_conta_numero = CampoProtegido("Conta (Transferência)", max_length=100, blank=True, null=True)
    transf_cpf = CampoProtegido("CPF/CNPJ (Transferência)", max_length=18, blank=True, null=True)
    # E-mail digitado no pedido. Pode ser de alguém que ainda não tem conta.
    nome_gestor = models.CharField("Nome do Gestor", max_length=200, blank=True, null=True)
    # Conta de quem faz a primeira aprovação. É por ela que o sistema decide quem pode agir.
    gestor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pedidos_indicados",
        verbose_name="Conta do gestor",
    )
    # O valor do km que valia no envio. Mudar a regra da empresa depois não muda um pedido já enviado.
    valor_km = models.DecimalField(
        "Valor do km", max_digits=4, decimal_places=2,
        default=VALOR_KM_PADRAO, db_default=VALOR_KM_PADRAO, editable=False,
    )
    # O valor aumentou por mão do financeiro ou depois da aprovação do gestor: ninguém decide no lugar do gestor até ele aprovar.
    # db_default: a versão anterior do sistema continua gravando se for preciso voltar.
    so_gestor_decide = models.BooleanField("Só o gestor decide", default=False, db_default=False)
    # Só em rascunho: o financeiro rejeitou, e desde a aprovação do gestor nada do que ele aprovou mudou.
    aprovacao_guardada = models.BooleanField("Aprovação do gestor guardada", default=False, db_default=False)
    rascunho_em = models.DateTimeField("Rascunho salvo em", null=True, blank=True, editable=False)
    aviso_tentado_em = models.DateTimeField("Aviso tentado em", null=True, blank=True, editable=False)
    # Só depois que o e-mail sai. Sem este aviso, o rascunho parado não é apagado. Salvar de novo o desfaz.
    aviso_apagar_em = models.DateTimeField("Avisado de que será apagado em", null=True, blank=True, editable=False)
    assinatura_pedida_em = models.DateTimeField("Último e-mail de assinatura em", null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "Solicitação de reembolso"
        verbose_name_plural = "Solicitações de reembolso"
        ordering = ["-criado_em"]

    def __str__(self):
        return f"Reembolso {self.pk} - {self.valor_total}"

    @property
    def motivo_da_rejeicao(self):
        """O motivo de quem rejeitou por último."""
        if self.status_gestor == self.STATUS_REJEITADO:
            return self.motivo_rejeicao_gestor or ""
        return self.motivo_rejeicao_gestor_admin or ""

    def indicar_gestor(self, email):
        """Troca o gestor indicado. A conta dele é ligada ao salvar."""
        if (self.nome_gestor or "").strip().lower() != email.strip().lower():
            self.gestor = None
        self.nome_gestor = email or None

    def save(self, *args, **kwargs):
        # Evita inconsistência (ex.: status Concluído no admin sem marcar concluido),
        # que fazia o mesmo pedido aparecer em "Em processo" e em "Concluídos".
        if self.status == self.STATUS_CONCLUIDO and not self.concluido:
            self.concluido = True
        # Data de conclusão oficial: se concluído sem data, usa a do pagamento (quando houver), senão agora.
        if self.concluido and self.status == self.STATUS_CONCLUIDO and not self.concluido_em:
            self.concluido_em = self.pago_em or timezone.now()
        if not kwargs.get("update_fields") and self.nome_gestor and not self.gestor_id:
            self.gestor = conta_do_email(self.nome_gestor)
        super().save(*args, **kwargs)


class RegraUsuario(models.Model):
    """Regra de permissionamento do usuário (role). Atribuído no Admin em cada User."""

    ROLE_GESTOR = "gestor"
    ROLE_GESTOR_ADMINISTRATIVO = "gestor_administrativo"
    ROLE_CHOICES = [
        (ROLE_GESTOR, "Gestor"),
        (ROLE_GESTOR_ADMINISTRATIVO, "Gestor Administrativo"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="regras_usuario",
        verbose_name="Usuário",
    )
    role = models.CharField(
        "Tipo de permissionamento",
        max_length=50,
        choices=ROLE_CHOICES,
    )

    class Meta:
        verbose_name = "Regra de usuário"
        verbose_name_plural = "Regras de usuários"
        unique_together = [("user", "role")]

    def __str__(self):
        return f"{self.user} — {self.get_role_display()}"


def documento_assinatura_upload_to(instance, filename):
    return f"reembolsos/assinaturas/{filename}"


class DocumentoAssinatura(models.Model):
    """PDF guardado como estava quando a assinatura foi pedida."""

    solicitacao = models.ForeignKey(
        SolicitacaoReembolso,
        on_delete=models.CASCADE,
        related_name="documentos_assinatura",
    )
    arquivo = models.FileField(
        "Arquivo",
        upload_to=documento_assinatura_upload_to,
        storage=get_media_storage,
        max_length=300,
    )
    sha256 = models.CharField("Impressão digital (SHA-256)", max_length=64)
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    substituido_em = models.DateTimeField("Substituído em", null=True, blank=True)

    class Meta:
        verbose_name = "Documento para assinatura"
        verbose_name_plural = "Documentos para assinatura"
        constraints = [
            models.UniqueConstraint(
                fields=["solicitacao"],
                condition=models.Q(substituido_em=None),
                name="um_documento_atual_por_solicitacao",
            )
        ]

    def __str__(self):
        return f"Documento da solicitação {self.solicitacao_id}"


class AssinaturaReembolso(models.Model):
    """Assinatura de uma das partes, com o que comprova quem assinou e o quê."""

    SOLICITANTE = "SOLICITANTE"
    GESTOR = "GESTOR"
    PAPEL_CHOICES = [(SOLICITANTE, "Solicitante"), (GESTOR, "Gestor")]
    PAPEL_CHOICES_DICT = dict(PAPEL_CHOICES)

    documento = models.ForeignKey(
        DocumentoAssinatura, on_delete=models.CASCADE, related_name="assinaturas"
    )
    papel = models.CharField("Papel", max_length=20, choices=PAPEL_CHOICES)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="assinaturas_reembolso",
    )
    # Nome e e-mail do dia da assinatura, mesmo que o cadastro mude depois.
    nome = models.CharField("Nome", max_length=200)
    email = models.EmailField("E-mail", max_length=254)
    ip = models.CharField("Endereço IP", max_length=200, blank=True)
    navegador = models.CharField("Navegador", max_length=300, blank=True)
    termo = models.TextField("Declaração aceita")
    assinado_em = models.DateTimeField("Assinado em", auto_now_add=True)

    class Meta:
        verbose_name = "Assinatura"
        verbose_name_plural = "Assinaturas"
        ordering = ["assinado_em"]
        constraints = [
            models.UniqueConstraint(
                fields=["documento", "papel"], name="uma_assinatura_por_papel"
            )
        ]

    def __str__(self):
        return f"{self.nome} ({self.get_papel_display()})"


class SegundoFator(models.Model):
    """Código do celular ligado nesta conta. Grave por `segundo_fator.py`."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="segundo_fator", verbose_name="Conta"
    )
    segredo = CampoProtegido("Segredo do aplicativo", max_length=64)
    reservas = CampoProtegido("Códigos de reserva", max_length=200, blank=True)
    # O mesmo código não entra duas vezes, nem um anterior a ele.
    ultimo_passo = models.BigIntegerField("Último código usado", default=0)
    ligado_em = models.DateTimeField("Ligado em", default=timezone.now)

    class Meta:
        verbose_name = "Código do celular"
        verbose_name_plural = "Códigos do celular"

    def __str__(self):
        return f"Código do celular de {self.user}"


class TentativaAcesso(models.Model):
    """Senha errada ou pedido de link recente. Veja `tentativas.py`."""

    tipo = models.CharField(max_length=10)
    chave = models.CharField(max_length=254)
    criada_em = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "Tentativa de acesso"
        verbose_name_plural = "Tentativas de acesso"
        indexes = [models.Index(fields=["tipo", "chave", "criada_em"], name="tentativa_busca")]


class GestorAutorizado(models.Model):
    """E-mail que pode fazer a primeira aprovação, mesmo antes de ter conta."""

    PENDENTE = "PENDENTE"
    AUTORIZADO = "AUTORIZADO"
    RECUSADO = "RECUSADO"
    SITUACAO_CHOICES = [
        (PENDENTE, "Aguardando confirmação"),
        (AUTORIZADO, "Autorizado"),
        (RECUSADO, "Não autorizado"),
    ]

    email = models.EmailField("E-mail", max_length=254, unique=True)
    situacao = models.CharField(
        "Situação", max_length=20, choices=SITUACAO_CHOICES, default=PENDENTE
    )
    indicado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="gestores_indicados",
    )
    criado_em = models.DateTimeField("Criado em", auto_now_add=True)
    decidido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="gestores_decididos",
    )
    decidido_em = models.DateTimeField("Decidido em", null=True, blank=True)
    aviso_saiu = models.BooleanField("Financeiro avisado", default=False, db_default=False)

    class Meta:
        verbose_name = "Gestor autorizado"
        verbose_name_plural = "Gestores autorizados"

    def __str__(self):
        return f"{self.email} ({self.get_situacao_display()})"


class ItemReembolso(models.Model):
    """Item (linha) de uma solicitação de reembolso."""

    solicitacao = models.ForeignKey(
        SolicitacaoReembolso,
        on_delete=models.CASCADE,
        related_name="itens",
    )
    tipo_despesa = models.CharField("Tipo de despesa", max_length=30)
    cod_despesa = models.CharField("Código no orçamento", max_length=50, blank=True)
    data_despesa = models.DateField("Data da despesa", null=True, blank=True)
    descricao = models.TextField(max_length=300)  # ou CharField(max_length=300)
    valor = models.DecimalField("Valor", max_digits=12, decimal_places=2, default=0)
    km = models.DecimalField("KM (deslocamento)", max_digits=10, decimal_places=2, null=True, blank=True)
    anexo = models.FileField(
        "Anexo",
        upload_to=anexo_reembolso_upload_to,
        storage=get_media_storage,
        max_length=500,
        blank=True,
        null=True,
    )
    # Do comprovante, para reconhecê-lo em outro pedido (repetidos.py). Vazios nos enviados antes disso.
    digital = models.CharField("SHA-256 do comprovante", max_length=64, blank=True, default="", db_default="", db_index=True)
    chave_nota = models.CharField("Chave da nota", max_length=50, blank=True, default="", db_default="", db_index=True)
    # Só a conclusão (empresa.em_nome_de): o CPF que está na nota não é guardado aqui.
    nota_de = models.CharField("Em nome de quem está a nota", max_length=10, blank=True, default="", db_default="")
    nota_regra = models.CharField("Regra usada na conferência da nota", max_length=20, blank=True, default="", db_default="")

    class Meta:
        verbose_name = "Item de reembolso"
        verbose_name_plural = "Itens de reembolso"
        ordering = ["pk"]  # a posição do item diz de quem é cada comprovante

class CentroCusto(models.Model):
    PROGRAMA = models.CharField(max_length=150000, null=True, blank=True)
    CODIGO = models.CharField(max_length=150000, null=True, blank=True)
    DESCRICAO = models.CharField(max_length=150000, null=True, blank=True)
    ativo = models.BooleanField("Ativo", default=True)

    class Meta:
        verbose_name = "Código no orçamento"
        verbose_name_plural = "Códigos no orçamento"

    def __str__(self):
        return f"{self.CODIGO} - {self.DESCRICAO}"


class Programa(models.Model):
    """Programa / centro de custo exibido no formulário de reembolso."""

    nome = models.CharField("Nome", max_length=200, unique=True)
    ordem = models.PositiveSmallIntegerField("Ordem", default=0)
    ativo = models.BooleanField("Ativo", default=True)

    class Meta:
        verbose_name = "Programa"
        verbose_name_plural = "Programas"
        ordering = ["ordem", "nome"]

    def __str__(self):
        return self.nome


class TipoDespesa(models.Model):
    """Tipo de despesa disponível no formulário de reembolso."""

    codigo = models.CharField("Código interno", max_length=30, unique=True)
    nome = models.CharField("Nome", max_length=80)
    rotulo_pdf = models.CharField("Rótulo no PDF", max_length=80, blank=True)
    ordem = models.PositiveSmallIntegerField("Ordem", default=0)
    ativo = models.BooleanField("Ativo", default=True)
    exige_km = models.BooleanField(
        "Reembolso por KM",
        default=False,
        help_text="Abre o cálculo de quilometragem: km vezes o valor do km.",
    )
    anexo_opcional = models.BooleanField(
        "Anexo opcional",
        default=False,
        help_text="Não exige comprovante anexado (como Passagens de Ônibus).",
    )
    limite = models.DecimalField(
        "Limite por despesa", max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    class Meta:
        verbose_name = "Tipo de despesa"
        verbose_name_plural = "Tipos de despesa"
        ordering = ["ordem", "nome"]

    def __str__(self):
        return self.nome


class HistoricoReembolso(models.Model):
    """Histórico de alterações de uma solicitação de reembolso."""
    
    solicitacao = models.ForeignKey(
        SolicitacaoReembolso,
        on_delete=models.CASCADE,
        related_name="historico",
    )
    acao = models.CharField("Ação", max_length=100)
    descricao = models.TextField("Descrição", blank=True)
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="historico_reembolsos",
    )
    criado_em = models.DateTimeField("Data", auto_now_add=True)
    
    class Meta:
        verbose_name = "Histórico de reembolso"
        verbose_name_plural = "Históricos de reembolsos"
        ordering = ["-criado_em"]
    
    def __str__(self):
        return f"{self.solicitacao.pk} - {self.acao} - {self.criado_em}"

class Configuracao(models.Model):
    """Marca e regras da empresa. Existe no máximo uma. Leia por `empresa.atual()`."""

    nome = models.CharField("Nome", max_length=60, default="Reeflua")
    cor = models.CharField("Cor", max_length=7, default="#2c3e50")
    logo = models.BinaryField("Logo em PNG", null=True, blank=True)
    financeiro_aprova_proprio = models.BooleanField("Financeiro aprova o próprio pedido", default=True)
    limite_por_pedido = models.DecimalField(
        "Limite por pedido", max_digits=10, decimal_places=2, null=True, blank=True
    )
    # db_default: a versão anterior do sistema continua gravando se for preciso voltar.
    pessoas_diferentes = models.BooleanField(
        "Duas pessoas diferentes nas aprovações", default=False, db_default=False
    )
    exigir_segundo_fator = models.BooleanField(
        "Código do celular obrigatório no financeiro", default=False, db_default=False
    )
    valor_km = models.DecimalField(
        "Valor do km", max_digits=4, decimal_places=2, default=VALOR_KM_PADRAO, db_default=VALOR_KM_PADRAO
    )
    cidade = models.CharField("Cidade", max_length=60, default="São Paulo", db_default="São Paulo")
    NOTAS = [
        ("", "Não conferir"),
        ("EMPRESA", "Só no CNPJ da empresa"),
        ("PESSOA", "Só no CPF de quem pede"),
        ("AMBOS", "No CNPJ da empresa ou no CPF de quem pede"),
    ]
    nota_aceita = models.CharField(
        "Nota em nome de", max_length=10, choices=NOTAS, blank=True, default="", db_default=""
    )
    cnpj = models.CharField("CNPJ da empresa", max_length=18, blank=True, default="", db_default="")
    atualizado_em = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Configuração da empresa"
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="uma_configuracao")]

    def __str__(self):
        return self.nome

    def save(self, *args, **kwargs):
        # A primeira só cria. Sem isto, gravaria por cima da que outra pessoa acabou de criar.
        kwargs.setdefault("force_insert", self.pk is None)
        self.pk = 1
        super().save(*args, **kwargs)


class PoliticaReembolso(models.Model):
    """O PDF da política da empresa. Existe no máximo um. Separado de Configuracao, que é lida em toda tela."""

    arquivo = models.BinaryField("PDF")
    nome_arquivo = models.CharField("Nome do arquivo", max_length=200)
    paginas = models.PositiveIntegerField("Páginas")
    enviado_em = models.DateTimeField("Enviada em", default=timezone.now)

    class Meta:
        verbose_name = "Política de reembolso"
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name="uma_politica")]

    def __str__(self):
        return self.nome_arquivo

    @property
    def versao(self):
        return self.enviado_em.isoformat()


class MudancaRegra(models.Model):
    """Regra da empresa trocada em Configurações: o que era, o que ficou e quem trocou."""

    quem = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="Quem trocou"
    )
    # Fica até o registro vencer, mesmo que a conta saia antes.
    quem_nome = models.CharField("Nome de quem trocou", max_length=200)
    descricao = models.CharField("O que mudou", max_length=500)
    criado_em = models.DateTimeField("Data", auto_now_add=True)

    class Meta:
        verbose_name = "Troca de regra"
        verbose_name_plural = "Trocas de regras"
        ordering = ["-criado_em", "-pk"]

    def __str__(self):
        return self.descricao


class EnvioNoMes(models.Model):
    """Uma linha por pessoa em cada mês em que enviou pedido. Fica mesmo que o pedido ou a conta saiam."""

    pessoa = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+", verbose_name="Quem pediu"
    )
    mes = models.DateField("Mês", help_text="Sempre o dia 1.")

    class Meta:
        verbose_name = "Pessoa que pediu no mês"
        verbose_name_plural = "Pessoas que pediram por mês"
        ordering = ["-mes"]
        constraints = [models.UniqueConstraint(fields=["pessoa", "mes"], name="uma_vez_por_mes")]

    def __str__(self):
        return f"{self.mes:%m/%Y}"


class PedidoExclusao(models.Model):
    """Pedido de exclusão dos dados pessoais e a resposta. Prova que foi atendido."""

    ABERTO = "ABERTO"
    ATENDIDO = "ATENDIDO"
    RECUSADO = "RECUSADO"
    SITUACAO_CHOICES = [(ABERTO, "Em aberto"), (ATENDIDO, "Atendido"), (RECUSADO, "Recusado")]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="pedidos_exclusao"
    )
    situacao = models.CharField("Situação", max_length=20, choices=SITUACAO_CHOICES, default=ABERTO)
    resposta = models.CharField("Resposta", max_length=500, blank=True)
    criado_em = models.DateTimeField("Pedido em", auto_now_add=True)
    decidido_em = models.DateTimeField("Respondido em", null=True, blank=True)
    decidido_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        verbose_name = "Pedido de exclusão"
        verbose_name_plural = "Pedidos de exclusão"
        ordering = ["-criado_em"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"], condition=models.Q(situacao="ABERTO"), name="uma_exclusao_aberta_por_pessoa"
            )
        ]

    def __str__(self):
        return f"Exclusão #{self.pk} ({self.get_situacao_display()})"


class ConsultaDados(models.Model):
    """Quem viu CPF, PIX ou conta de outra pessoa. Grave por `consultas.registrar`."""

    DETALHE = "DETALHE"
    PDF = "PDF"
    EDICAO = "EDICAO"
    CADASTRO = "CADASTRO"
    COPIA = "COPIA"
    PAINEL = "PAINEL"
    ONDE_CHOICES = [
        (DETALHE, "Detalhe do pedido"),
        (PDF, "PDF do pedido"),
        (EDICAO, "Edição do pedido"),
        (CADASTRO, "Cadastro"),
        (COPIA, "Cópia dos dados"),
        (PAINEL, "Painel de administração"),
    ]

    pessoa = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="consultas_recebidas",
        verbose_name="Dona dos dados",
    )
    quem = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="consultas_feitas",
        verbose_name="Quem consultou",
    )
    # Só o número: o registro continua contando a história se o pedido for apagado.
    pedido = models.PositiveBigIntegerField("Pedido", null=True)
    onde = models.CharField("Onde", max_length=20, choices=ONDE_CHOICES)
    criado_em = models.DateTimeField("Data", auto_now_add=True)

    class Meta:
        verbose_name = "Consulta a dados pessoais"
        verbose_name_plural = "Consultas a dados pessoais"
        ordering = ["-criado_em", "-pk"]

    def __str__(self):
        return f"{self.get_onde_display()} - {self.criado_em}"


class MudancaAcesso(models.Model):
    """Senha, e-mail ou dados de pagamento trocados na Gestão de cadastros, e o código do celular. Sem os valores."""

    SENHA = "SENHA"
    EMAIL = "EMAIL"
    PAGAMENTO = "PAGAMENTO"
    CELULAR_LIGADO = "CEL_LIGADO"
    CELULAR_TIRADO = "CEL_TIRADO"
    RESERVA = "RESERVA"
    O_QUE_CHOICES = [
        (SENHA, "Senha"), (EMAIL, "E-mail"), (PAGAMENTO, "Dados de pagamento"),
        (CELULAR_LIGADO, "Código do celular ligado"), (CELULAR_TIRADO, "Código do celular desligado"),
        (RESERVA, "Uso de código de reserva"),
    ]

    pessoa = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="mudancas_de_acesso",
        verbose_name="Dona da conta",
    )
    quem = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="mudancas_de_acesso_feitas",
        verbose_name="Quem trocou",
    )
    o_que = models.CharField("O que mudou", max_length=10, choices=O_QUE_CHOICES)
    criado_em = models.DateTimeField("Data", auto_now_add=True)

    class Meta:
        verbose_name = "Troca no cadastro"
        verbose_name_plural = "Trocas no cadastro"
        ordering = ["-criado_em", "-pk"]

    def __str__(self):
        return f"{self.get_o_que_display()} - {self.criado_em}"


class ExclusaoPedido(models.Model):
    """Pedido nunca pago que o financeiro ou o administrador excluiu. Grave por `privacidade.apagar_pedido`."""

    # Só o número: o pedido não existe mais.
    pedido = models.PositiveBigIntegerField("Pedido")
    quem = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="exclusoes_feitas", verbose_name="Quem excluiu",
    )
    # Fica até o registro vencer, mesmo que a conta de quem excluiu saia antes.
    quem_nome = models.CharField("Nome de quem excluiu", max_length=200)
    pessoa = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True,
        related_name="pedidos_excluidos", verbose_name="Quem pediu o reembolso",
    )
    valor = models.DecimalField("Valor", max_digits=12, decimal_places=2)
    situacao = models.CharField("Situação em que estava", max_length=60)
    criado_em = models.DateTimeField("Excluído em", auto_now_add=True)

    class Meta:
        verbose_name = "Pedido excluído"
        verbose_name_plural = "Pedidos excluídos"
        ordering = ["-criado_em", "-pk"]

    def __str__(self):
        return f"Pedido {self.pedido} - {self.situacao}"


class SinalDoSistema(models.Model):
    """O último resultado de cada tarefa. Grave por `saude.anotar`."""

    nome = models.CharField("O quê", max_length=60, unique=True)
    ok_em = models.DateTimeField("Deu certo em", null=True)
    falhou_em = models.DateTimeField("Falhou em", null=True)
    texto = models.CharField("Resultado", max_length=1000)

    class Meta:
        verbose_name = "Saúde do sistema"
        verbose_name_plural = "Saúde do sistema"
        ordering = ["nome"]

    def __str__(self):
        return self.nome

    @property
    def ultima_vez(self):
        return max(quando for quando in (self.ok_em, self.falhou_em) if quando)


class ErroDoSistema(models.Model):
    """Um erro, com o tipo e o lugar no código, nunca o texto, que pode ter dado de pessoa. Grave por `saude.registrar_erro`."""

    chave = models.CharField(max_length=64, unique=True, editable=False)
    tipo = models.CharField("Tipo", max_length=100)
    onde = models.CharField("Onde", max_length=250)
    linha = models.PositiveIntegerField("Linha", default=0)
    rota = models.CharField("Tela", max_length=200, blank=True)
    vezes = models.PositiveIntegerField("Vezes, no mínimo", default=0)
    primeiro_em = models.DateTimeField("Primeira vez")
    ultimo_em = models.DateTimeField("Última vez")
    avisado_em = models.DateTimeField("Avisado por e-mail em", null=True)

    class Meta:
        verbose_name = "Erro do sistema"
        verbose_name_plural = "Erros do sistema"
        ordering = ["-ultimo_em", "-pk"]

    def __str__(self):
        return f"{self.tipo} em {self.onde}"
