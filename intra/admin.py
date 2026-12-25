from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.core.exceptions import ValidationError
from django.db import connection, transaction

from . import consultas, privacidade, tentativas
from .models import CAMPOS_DA_TRANSFERENCIA, CAMPOS_DO_PIX, AssinaturaReembolso, ConsultaDados, GestorAutorizado, MudancaAcesso, PerfilSolicitante, RegraUsuario, SolicitacaoReembolso, CentroCusto, TipoDespesa, Programa

User = get_user_model()


class EntradaAdminForm(AdminAuthenticationForm):
    """Diz quando a recusa é bloqueio, com os mesmos avisos do login."""

    def get_invalid_login_error(self):
        if tentativas.bloqueado(tentativas.SENHA, self.cleaned_data.get("username"), por_nome=True):
            return ValidationError(tentativas.AVISO)
        if tentativas.senha_bloqueada(self.cleaned_data.get("password")):
            return ValidationError(tentativas.AVISO_REPETIDA)
        return super().get_invalid_login_error()


admin.site.login_form = EntradaAdminForm


class RegraUsuarioInline(admin.TabularInline):
    model = RegraUsuario
    extra = 0
    verbose_name = "Regra de usuário"
    verbose_name_plural = "Regras de usuários"
    fields = ("role",)  # user já é o do formulário


# Estende o User admin para incluir a seção "Regras de usuários"
class UserAdminComRegras(BaseUserAdmin):
    """Trava a conta ao salvar ou apagar, para não desfazer uma troca de senha em andamento."""

    inlines = [RegraUsuarioInline]

    def get_object(self, request, object_id, from_field=None):
        obj = super().get_object(request, object_id, from_field)
        if obj and request.method == "POST" and connection.in_atomic_block:
            # no_key: o registro de ações aponta para a conta de quem salva, e dois administradores
            # podem salvar a conta um do outro. Ainda espera a troca feita pelo financeiro.
            obj = User.objects.select_for_update(no_key=True).filter(pk=obj.pk).first()
        return obj

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            contas = User.objects.filter(pk__in=list(queryset.values_list("pk", flat=True)))
            list(contas.select_for_update().order_by("pk"))
            contas.delete()


# Só registra se o User ainda estiver com o admin padrão (evita duplicar)
if User in admin.site._registry:
    admin.site.unregister(User)
admin.site.register(User, UserAdminComRegras)


@admin.register(RegraUsuario)
class RegraUsuarioAdmin(admin.ModelAdmin):
    list_display = ("user", "role")
    list_filter = ("role",)
    search_fields = ("user__email",)
    autocomplete_fields = ("user",)


@admin.register(AssinaturaReembolso)
class AssinaturaReembolsoAdmin(admin.ModelAdmin):
    """Só consulta: assinatura não é criada, mudada nem apagada à mão."""

    list_display = ("documento", "papel", "nome", "email", "assinado_em", "ip")
    search_fields = ("nome", "email")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(GestorAutorizado)
class GestorAutorizadoAdmin(admin.ModelAdmin):
    """Só consulta: autorizar ou recusar é pela tela de Gestores, que também ajusta o papel."""

    list_display = ("email", "situacao", "indicado_por", "decidido_por", "decidido_em")
    list_filter = ("situacao",)
    search_fields = ("email",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(ConsultaDados)
class ConsultaDadosAdmin(admin.ModelAdmin):
    """Só consulta: o registro de quem viu os dados não é criado, mudado nem apagado à mão."""

    list_display = ("criado_em", "quem", "pessoa", "onde", "pedido")
    list_filter = ("onde", "criado_em")
    list_select_related = ("quem", "pessoa")
    search_fields = ("quem__email", "pessoa__email")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Só sai junto com a pessoa, quando a conta dela é apagada no painel.
        return request.resolver_match.url_name in ("auth_user_delete", "auth_user_changelist")


@admin.register(MudancaAcesso)
class MudancaAcessoAdmin(ConsultaDadosAdmin):
    list_display = ("criado_em", "quem", "pessoa", "o_que")
    list_filter = ("o_que", "criado_em")


class RegistraConsulta:
    """Abrir o formulário mostra CPF, PIX e conta: fica registrado."""

    def render_change_form(self, request, context, *args, obj=None, **kwargs):
        # O `obj` já pode ter o que foi digitado e recusado. Vale o que está gravado.
        gravado = obj and self.model.objects.select_related("user").get(pk=obj.pk)
        if consultas.tem_dados(gravado):
            pedido = gravado.pk if self.model is SolicitacaoReembolso else None
            consultas.registrar(request.user, gravado.user, ConsultaDados.PAINEL, pedido)
        return super().render_change_form(request, context, *args, obj=obj, **kwargs)


@admin.register(PerfilSolicitante)
class PerfilSolicitanteAdmin(RegistraConsulta, admin.ModelAdmin):
    list_display = ("user", "nome_solicitante", "tipo_pessoa", "cnpj", "banco", "conta_tipo")
    list_filter = ("tipo_pessoa",)
    search_fields = ("nome_solicitante", "cnpj", "user__email")


@admin.register(SolicitacaoReembolso)
class SolicitacaoReembolsoAdmin(RegistraConsulta, admin.ModelAdmin):
    list_display = ("user", "centro_custo", "cod_despesa", "valor_total", "status", "criado_em")
    list_filter = ("status", "criado_em")
    search_fields = ("user__email", "centro_custo", "cod_despesa")
    # Aprovar, pagar e mudar valor é nas telas do sistema, que conferem, travam e registram no histórico.
    so_leitura = (
        "centro_custo", "nome_gestor", "gestor", "valor_total", "status", "status_gestor", "status_gestor_admin", "aprovado_por", "aprovado_em",
        "aprovado_por_gestor", "aprovado_em_gestor", "aprovado_por_gestor_admin", "aprovado_em_gestor_admin",
        "motivo_rejeicao_gestor", "motivo_rejeicao_gestor_admin",
        "pago", "pago_em", "data_pagamento_programada", "concluido", "concluido_em", "so_gestor_decide",
        "user", "forma_pagamento", *CAMPOS_DO_PIX, *CAMPOS_DA_TRANSFERENCIA, "envelope_id_docusign", "status_docusign",
    )

    readonly_fields = so_leitura

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        # O Django pergunta isto de cada pedido, também na ação em lote e ao apagar a conta da pessoa.
        return super().has_delete_permission(request, obj) and not (obj and privacidade.ja_foi_pago(obj))

    def get_object(self, request, object_id, from_field=None):
        obj = super().get_object(request, object_id, from_field)
        if obj and request.method == "POST" and connection.in_atomic_block:
            obj = SolicitacaoReembolso.objects.select_for_update().filter(pk=obj.pk).first()
        return obj


@admin.register(TipoDespesa)
class TipoDespesaAdmin(admin.ModelAdmin):
    list_display = ("nome", "codigo", "rotulo_pdf", "ordem", "ativo", "exige_km", "anexo_opcional")
    list_filter = ("ativo", "exige_km", "anexo_opcional")
    search_fields = ("nome", "codigo", "rotulo_pdf")
    ordering = ("ordem", "nome")


@admin.register(CentroCusto)
class CentroCustoAdmin(admin.ModelAdmin):
    list_display = ("PROGRAMA", "CODIGO", "DESCRICAO", "ativo")
    list_filter = ("PROGRAMA", "ativo")
    search_fields = ("PROGRAMA", "CODIGO", "DESCRICAO")
    ordering = ("PROGRAMA", "CODIGO")


@admin.register(Programa)
class ProgramaAdmin(admin.ModelAdmin):
    list_display = ("nome", "ordem", "ativo")
    list_filter = ("ativo",)
    search_fields = ("nome",)
    ordering = ("ordem", "nome")
