from functools import partial

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin.forms import AdminAuthenticationForm, AdminPasswordChangeForm
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm
from django.contrib.auth.views import PasswordChangeView
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import consultas, convites, gestores, privacidade, saude, segundo_fator, tentativas
from .arquivos import da_pagina
from .cadastro import PAGAMENTO
from .catalogo import avisos_de_programas_novos
from .emails import avisar_codigo_do_celular, avisar_os_que_esperam
from .models import CAMPOS_DA_TRANSFERENCIA, CAMPOS_DO_PIX, AssinaturaReembolso, ConsultaDados, ErroDoSistema, ExclusaoPedido, GestorAutorizado, MudancaAcesso, MudancaRegra, PerfilSolicitante, RegraUsuario, SegundoFator, SinalDoSistema, SolicitacaoReembolso, CentroCusto, TipoDespesa, Programa
from .pessoas import travar_contas

User = get_user_model()
APAGANDO_A_CONTA = ("auth_user_delete", "auth_user_changelist")


class EntradaAdminForm(AdminAuthenticationForm):
    """Diz quando a recusa é bloqueio, com os mesmos avisos do login."""

    def get_invalid_login_error(self):
        if tentativas.bloqueado(tentativas.SENHA, self.cleaned_data.get("username"), por_nome=True):
            return ValidationError(tentativas.AVISO)
        if tentativas.senha_bloqueada(self.cleaned_data.get("password")):
            return ValidationError(tentativas.AVISO_REPETIDA)
        return super().get_invalid_login_error()

    def confirm_login_allowed(self, user):
        # A senha está certa. Se a conta não é do painel, a recusa não conta como tentativa errada.
        tentativas.desfazer(getattr(self.request, "tentativas_a_desfazer", []))
        super().confirm_login_allowed(user)


admin.site.login_form = EntradaAdminForm


class TrocarSenhaAdminForm(AdminPasswordChangeForm):
    """A senha atual errada conta no mesmo limite do login."""

    def clean_old_password(self):
        senha = self.cleaned_data["old_password"]
        if erro := tentativas.erro_na_senha(self.user, senha):
            raise ValidationError(erro)
        return senha


def _trocar_senha_no_painel(request, extra_context=None):
    request.current_app = admin.site.name
    return PasswordChangeView.as_view(
        form_class=TrocarSenhaAdminForm,
        success_url=reverse("admin:password_change_done"),
        extra_context={**admin.site.each_context(request), **(extra_context or {})},
    )(request)


admin.site.password_change = _trocar_senha_no_painel


class ComEmail:
    """Sem e-mail, ou com o de outra conta, a pessoa não entra pela tela nem recebe avisos.

    A conta que já estava assim pode ser salva como está: senão, não daria para desativá-la nem tirar um acesso dela.
    """

    def _como_estava(self, email):
        return bool(self.instance.pk) and email == (self.initial.get("email") or "").strip().lower()

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if self._como_estava(email):
            return self.initial["email"]
        if email and not self.instance.pk:  # conta nova: a existente já foi segurada ao abrir
            gestores.travar(email)
        outras = User.objects.exclude(pk=self.instance.pk)
        if email and outras.filter(email__iexact=email).exists():
            raise ValidationError("Já existe um usuário com este e-mail.")
        if self.instance.pk and email and (erro := gestores.erro_na_troca(self.instance, email)):
            raise ValidationError(erro)
        return email

    def clean(self):
        dados = super().clean()
        email = dados.get("email") or ""
        if not self.errors.get("email") and not email and not dados.get("is_superuser") and not self._como_estava(""):
            self.add_error("email", "Informe o e-mail: é com ele que a pessoa entra.")
        return dados


class NovaContaForm(ComEmail, AdminUserCreationForm):
    email = forms.EmailField(label="E-mail", max_length=254, required=False)


class ContaForm(ComEmail, UserChangeForm):
    """O nome de usuário que era o e-mail acompanha a troca, como em Gestão de cadastros: preso, impediria outra conta."""

    novo_usuario = ""

    def clean_email(self):
        email = super().clean_email()
        antes, novo = gestores.normalizar(self.initial.get("email")), gestores.normalizar(email)
        if antes and novo and novo != antes and gestores.normalizar(self.cleaned_data.get("username")) == antes[:150]:
            self.novo_usuario = novo[:150]
            if User.objects.filter(username__iexact=self.novo_usuario).exclude(pk=self.instance.pk).exists():
                raise ValidationError("Já existe uma conta com este e-mail como nome de usuário.")
        return email


class RegraUsuarioInline(admin.TabularInline):
    model = RegraUsuario
    extra = 0
    verbose_name = "Regra de usuário"
    verbose_name_plural = "Regras de usuários (o papel de gestor é tirado na plataforma, em Gestores)"
    fields = ("role",)  # user já é o do formulário

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(role=RegraUsuario.ROLE_GESTOR)


def _segurar_para_apagar(quem, pks):
    """Segura a lista de gestores, os pedidos e as contas, nesta ordem, como as outras telas. A própria conta também.

    Dois administradores que apagam um ao outro não ficam se esperando: o segundo descobre que já não tem conta.
    """
    emails = {gestores.normalizar(e) for e in User.objects.filter(pk__in=pks).values_list("email", flat=True)} - {""}
    decididos = GestorAutorizado.objects.filter(Q(indicado_por__in=pks) | Q(decidido_por__in=pks))
    gestores.travar(*emails, *decididos.values_list("email", flat=True))
    ligados = (
        Q(user__in=pks) | Q(gestor__in=pks) | Q(aprovado_por_gestor__in=pks)
        | Q(aprovado_por_gestor_admin__in=pks) | Q(aprovado_por__in=pks)
    )
    for email in emails:
        ligados |= Q(gestor=None, nome_gestor__iexact=email)
    list(SolicitacaoReembolso.objects.select_for_update().filter(ligados).order_by("pk"))
    contas = travar_contas(quem.pk, *pks, no_key=False)
    if quem.pk not in contas:
        raise PermissionDenied("Esta conta foi excluída.")
    return contas


class ExcluiEmLote:
    """Em lote, o Django registra e anuncia tudo o que foi marcado, antes de saber o que saiu. Aqui, só o que saiu."""

    def log_deletions(self, request, queryset):
        if not request.resolver_match.url_name.endswith("_changelist"):
            super().log_deletions(request, queryset)

    def registrar(self, request, obj):
        super().log_deletions(request, [obj])

    def contar(self, request, quantos):
        request.excluidos_em_lote = True
        if quantos:
            super().message_user(request, f"{quantos} excluído(s).", messages.SUCCESS)

    def message_user(self, request, message, level=messages.INFO, *args, **kwargs):
        if not (level == messages.SUCCESS and getattr(request, "excluidos_em_lote", False)):
            super().message_user(request, message, level, *args, **kwargs)


# Estende o User admin para incluir a seção "Regras de usuários"
class UserAdminComRegras(ExcluiEmLote, BaseUserAdmin):
    """Trava a conta ao salvar ou apagar, para não desfazer uma troca de senha em andamento."""

    form = ContaForm
    add_form = NovaContaForm
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("username", "email", "usable_password", "password1", "password2")}),
    )
    inlines = [RegraUsuarioInline]

    def get_object(self, request, object_id, from_field=None):
        obj = super().get_object(request, object_id, from_field)
        if obj and request.method == "POST" and connection.in_atomic_block:
            if request.resolver_match.url_name == "auth_user_delete":
                return _segurar_para_apagar(request.user, [obj.pk]).get(obj.pk)
            # no_key: o registro de ações aponta para a conta de quem salva, e dois administradores
            # podem salvar a conta um do outro. Ainda espera a troca feita pelo financeiro.
            if "email" in request.POST:  # a lista de gestores e os pedidos vêm antes da conta
                gestores.travar(obj.email, request.POST["email"], pedidos=True)
            obj = travar_contas(request.user.pk, obj.pk).get(obj.pk)
        return obj

    def save_model(self, request, obj, form, change):
        antes = User.objects.values_list("email", flat=True).get(pk=obj.pk) if change else ""
        if change and form.novo_usuario:
            # Com o nome antigo no registro da conta, a exclusão dos dados acha o que foi anotado com ele.
            self.log_change(request, obj, "O nome de usuário acompanhou o e-mail.")
            obj.username = form.novo_usuario
        super().save_model(request, obj, form, change)
        if change and gestores.normalizar(antes) != gestores.normalizar(obj.email):
            transaction.on_commit(partial(avisar_os_que_esperam, gestores.trocar_email(obj, antes), request, obj.email))
            if convites.esquecer(obj):
                messages.warning(request, "O convite mandado ao e-mail antigo não vale mais. O financeiro pode convidar de novo.")
            if aviso := gestores.aviso_dos_proprios(obj):
                messages.warning(request, aviso)

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            pks = list(queryset.values_list("pk", flat=True))
            contas = _segurar_para_apagar(request.user, pks)
            pagos, saem = [], []
            # A própria conta sai por último: o registro de cada exclusão aponta para ela.
            for conta in sorted((contas[pk] for pk in pks if pk in contas), key=lambda c: c.pk == request.user.pk):
                if any(privacidade.ja_foi_pago(sol) for sol in conta.solicitacoes_reembolso.all()):
                    pagos.append(conta.get_username())
                else:
                    saem.append(conta)
            for conta in saem:
                self._anotar(conta)
            for conta in saem:
                self.registrar(request, conta)
                self._apagar(request, conta)
        self.contar(request, len(saem))
        if pagos:
            messages.warning(request, f"Têm pedido pago agora há pouco e continuam: {', '.join(pagos)}.")

    def delete_model(self, request, obj):
        self._anotar(obj)
        self._apagar(request, obj)

    def _anotar(self, obj):
        """Antes de apagar qualquer coisa: remover arquivos demora, e pode parar no meio."""
        privacidade.anotar_no_log("conta", obj.pk)
        for pk in obj.solicitacoes_reembolso.order_by("pk").values_list("pk", flat=True):
            privacidade.anotar_no_log("pedido", pk)

    def _apagar(self, request, obj):
        """Os pedidos saem um a um, para ficar registrado quem os excluiu. A autorização de gestor sai junto."""
        # Trava de novo: um pedido pode ter entrado antes de a conta ser segurada.
        for sol in obj.solicitacoes_reembolso.select_for_update().order_by("pk"):
            privacidade.apagar_pedido(sol, por=request.user, anotado=True, seguidos=da_pagina(request))
        if esperam := gestores.tirar_da_lista(obj):
            email = gestores.normalizar(obj.email)
            messages.warning(request, f"{esperam} pedido(s) esperam a aprovação de {email}. Resolva em Gestores.")
        privacidade.tirar_email_dos_registros(obj)
        obj.delete()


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

    # Tirado aqui, o papel de gestor voltaria sozinho, e os pedidos ficariam parados. A tela de Gestores
    # tira também a autorização do e-mail e devolve os pedidos.
    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not (obj and obj.role == RegraUsuario.ROLE_GESTOR)

    def has_delete_permission(self, request, obj=None):
        com_a_conta = request.resolver_match.url_name in APAGANDO_A_CONTA
        gestor = obj and obj.role == RegraUsuario.ROLE_GESTOR and not com_a_conta
        return super().has_delete_permission(request, obj) and not gestor

    def save_model(self, request, obj, form, change):
        # Espera a troca de senha ou de e-mail que o financeiro estiver fazendo nesta conta.
        travar_contas(request.user.pk, obj.user_id)
        super().save_model(request, obj, form, change)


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
        return request.resolver_match.url_name in APAGANDO_A_CONTA


@admin.register(MudancaAcesso)
class MudancaAcessoAdmin(ConsultaDadosAdmin):
    list_display = ("criado_em", "quem", "pessoa", "o_que")
    list_filter = ("o_que", "criado_em")


@admin.register(SegundoFator)
class SegundoFatorAdmin(ExcluiEmLote, admin.ModelAdmin):
    """Excluir é a saída de quem perdeu o celular. O segredo e os códigos de reserva nunca aparecem."""

    fields = readonly_fields = ("user", "ligado_em")
    list_display = ("user", "ligado_em")
    list_select_related = ("user",)
    search_fields = ("user__email", "user__username")

    def get_queryset(self, request):
        """Sem abrir os campos cifrados: a lista e a exclusão funcionam mesmo com a DADOS_CHAVE perdida."""
        return super().get_queryset(request).defer("segredo", "reservas")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def delete_model(self, request, obj):
        with transaction.atomic():
            travar_contas(request.user.pk, obj.user_id)
            tirou = segundo_fator.tirar(obj.user, request.user)
        if tirou:
            # A tela de um só já está numa transação: o e-mail espera, para não prender a conta.
            transaction.on_commit(partial(self._avisar, request, obj.user))

    def _avisar(self, request, pessoa):
        if not avisar_codigo_do_celular(pessoa.email, "foi desligado pelo administrador"):
            messages.warning(request, f"O aviso por e-mail a {pessoa} não saiu: conte à pessoa.")

    def delete_queryset(self, request, queryset):
        fatores = list(queryset.select_related("user"))
        for fator in fatores:
            self.registrar(request, fator)
            self.delete_model(request, fator)
        self.contar(request, len(fatores))


@admin.register(MudancaRegra)
class MudancaRegraAdmin(ConsultaDadosAdmin):
    list_display = ("criado_em", "quem_nome", "descricao")
    list_filter = ("criado_em",)
    list_select_related = ("quem",)
    search_fields = ("quem_nome", "quem__email", "descricao")


@admin.register(ExclusaoPedido)
class ExclusaoPedidoAdmin(ConsultaDadosAdmin):
    list_display = ("criado_em", "quem_nome", "pedido", "valor", "situacao", "pessoa")
    list_filter = ("situacao", "criado_em")
    search_fields = ("=pedido", "quem_nome", "quem__email", "pessoa__email")


class SoAdministrador:
    """Informação técnica: só o superusuário vê, mesmo que outra conta entre no painel com permissão."""

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(SinalDoSistema)
class SinalDoSistemaAdmin(SoAdministrador, admin.ModelAdmin):
    list_display = ("nome", "bem", "ok_em", "falhou_em", "texto")
    list_display_links = None

    def has_delete_permission(self, request, obj=None):
        # Para o sinal de algo que não existe mais: o que ainda roda grava o seu de novo.
        return self.has_module_permission(request)

    @admin.display(description="Está bem", boolean=True)
    def bem(self, sinal):
        return not saude.com_problema(sinal)

    def changelist_view(self, request, extra_context=None):
        if request.method == "GET" and self.has_view_permission(request):
            self._recados(request)
        return super().changelist_view(request, extra_context)

    def _recados(self, request):
        sinais = {sinal.nome: sinal for sinal in SinalDoSistema.objects.all()}
        if saude.TODAS not in sinais:
            messages.warning(request, "O comando tarefas_do_dia ainda não rodou aqui. Sem ele não há cópia de segurança automática.")
        elif sinais[saude.TODAS].ultima_vez < timezone.now() - saude.ATRASO:
            messages.error(request, "As tarefas de todo dia estão atrasadas. Confira o agendador do servidor.")
        if not settings.AVISO_DE_ERRO_EMAIL:
            messages.warning(request, "Ninguém recebe e-mail quando o sistema dá erro: defina AVISO_DE_ERRO_EMAIL.")


@admin.register(ErroDoSistema)
class ErroDoSistemaAdmin(SoAdministrador, admin.ModelAdmin):
    """Apagar serve para dizer que foi resolvido: se o erro voltar, avisa de novo."""

    list_display = ("ultimo_em", "tipo", "onde", "linha", "rota", "vezes", "primeiro_em", "avisado_em")
    list_filter = ("ultimo_em",)
    search_fields = ("tipo", "onde", "rota")

    def has_delete_permission(self, request, obj=None):
        return self.has_module_permission(request)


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
    readonly_fields = ("convite", "convite_em")  # quem muda é o envio, que pode terminar com esta tela aberta

    def save_model(self, request, obj, form, change):
        obj.save(update_fields=form.changed_data if change else None)

    # O pagamento muda em Gestão de cadastros, que confere, registra e avisa.
    def get_readonly_fields(self, request, obj=None):
        fixos = (*self.readonly_fields, *PAGAMENTO)
        return (*fixos, "user") if obj else fixos


@admin.register(SolicitacaoReembolso)
class SolicitacaoReembolsoAdmin(ExcluiEmLote, RegistraConsulta, admin.ModelAdmin):
    list_display = ("user", "centro_custo", "cod_despesa", "valor_total", "status", "criado_em")
    list_filter = ("status", "criado_em")
    search_fields = ("user__email", "centro_custo", "cod_despesa")
    # Aprovar, pagar e mudar valor é nas telas do sistema, que conferem, travam e registram no histórico.
    so_leitura = (
        "centro_custo", "nome_gestor", "gestor", "valor_total", "status", "status_gestor", "status_gestor_admin", "aprovado_por", "aprovado_em",
        "aprovado_por_gestor", "aprovado_em_gestor", "aprovado_por_gestor_admin", "aprovado_em_gestor_admin",
        "motivo_rejeicao_gestor", "motivo_rejeicao_gestor_admin",
        "pago", "pago_em", "data_pagamento_programada", "concluido", "concluido_em", "so_gestor_decide",
        "aprovacao_guardada",
        "user", "forma_pagamento", *CAMPOS_DO_PIX, *CAMPOS_DA_TRANSFERENCIA, "envelope_id_docusign", "status_docusign",
    )

    readonly_fields = so_leitura

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        # O Django pergunta isto de cada pedido, também na ação em lote e ao apagar a conta da pessoa.
        return super().has_delete_permission(request, obj) and not (obj and privacidade.ja_foi_pago(obj))

    def delete_queryset(self, request, queryset):
        """Em lote, o Django apaga sem travar: um pedido pago nesse meio-tempo sairia, ou a tela daria erro."""
        with transaction.atomic():
            escolhidos = SolicitacaoReembolso.objects.filter(pk__in=list(queryset.values_list("pk", flat=True)))
            pagos, saem = [], []
            for sol in escolhidos.select_for_update().order_by("pk"):
                if privacidade.ja_foi_pago(sol):
                    pagos.append(f"#{sol.pk}")
                else:
                    saem.append(sol)
            for sol in saem:
                privacidade.anotar_no_log("pedido", sol.pk)
            for sol in saem:
                self.registrar(request, sol)
                privacidade.apagar_pedido(sol, por=request.user, anotado=True, seguidos=da_pagina(request))
        self.contar(request, len(saem))
        if pagos:
            messages.warning(request, f"Pagos agora há pouco, continuam guardados: {', '.join(pagos)}.")

    def delete_model(self, request, obj):
        privacidade.apagar_pedido(obj, por=request.user, seguidos=da_pagina(request))

    def get_object(self, request, object_id, from_field=None):
        obj = super().get_object(request, object_id, from_field)
        if obj and request.method == "POST" and connection.in_atomic_block:
            obj = SolicitacaoReembolso.objects.select_for_update().filter(pk=obj.pk).first()
        return obj


class TipoDespesaForm(forms.ModelForm):
    def clean_codigo(self):
        codigo = self.cleaned_data["codigo"].upper()
        if TipoDespesa.objects.filter(codigo__iexact=codigo).exists():
            raise ValidationError("Já existe um tipo de despesa com este código.")
        return codigo


@admin.register(TipoDespesa)
class TipoDespesaAdmin(admin.ModelAdmin):
    form = TipoDespesaForm
    list_display = ("nome", "codigo", "rotulo_pdf", "ordem", "ativo", "exige_km", "anexo_opcional", "limite")
    list_filter = ("ativo", "exige_km", "anexo_opcional")
    search_fields = ("nome", "codigo", "rotulo_pdf")
    ordering = ("ordem", "nome")

    # O limite muda no Catálogo de despesas, que registra quem trocou. O código já está nas despesas enviadas.
    def get_readonly_fields(self, request, obj=None):
        return ("limite", "codigo") if obj else ("limite",)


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

    # Renomear e excluir é no Catálogo de despesas, que cuida dos códigos e dos pedidos.
    def get_readonly_fields(self, request, obj=None):
        return ("nome",) if obj else ()

    def save_model(self, request, obj, form, change):
        for aviso in [] if change else avisos_de_programas_novos([obj.nome]):
            messages.warning(request, aviso)
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False
