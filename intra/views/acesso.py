"""Entrada, saída, senha, cadastro da própria pessoa e tela inicial."""
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.views import PasswordResetConfirmView
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .. import assinaturas, empresa, gestores, tentativas
from ..comum import _is_gestor, _is_gestor_simples, _safe_next_url, medir_tempo
from ..enderecos import url_publica
from ..forms import (
    CompletarCadastroForm,
    EditarDadosAcessoForm,
    EditarPagamentoForm,
    EsqueceuAcessoForm,
    LoginForm,
    TrocarSenhaForm,
)
from ..models import PerfilSolicitante, RegraUsuario

logger = logging.getLogger(__name__)
User = get_user_model()


def login_view(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)
    form = LoginForm(request.POST or None)
    if form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        password = form.cleaned_data["password"]
        user = authenticate(request, email=email, password=password)
        if user is not None:
            login(request, user)
            return redirect(_safe_next_url(request.GET.get("next"), default_name="intra:home"))
        if tentativas.bloqueado(tentativas.SENHA, email):
            erro = tentativas.AVISO
        elif tentativas.senha_bloqueada(password):
            erro = tentativas.AVISO_REPETIDA
        else:
            erro = "E-mail ou senha incorretos."
        messages.error(request, erro)
    return render(request, "intra/login.html", {"form": form})


def logout_view(request):
    logout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


def _enviar_email_acesso(request, user, primeiro_acesso):
    """Envia o link de uso único para definir a senha. A senha atual continua valendo."""
    nome = empresa.atual().nome
    if _is_gestor(user):
        assunto = f"{nome} - Pedido de nova senha"
        texto = (
            "Olá,\n\n"
            "Recebemos um pedido de nova senha para esta conta. A senha de Gestor "
            "Administrativo é definida somente no painel administrativo: "
            "entre em contato com o administrador.\n\n"
            "Se não foi você quem pediu, ignore esta mensagem. Sua senha não mudou."
        )
    else:
        link = url_publica(
            request,
            reverse(
                "intra:redefinir_senha",
                args=[
                    urlsafe_base64_encode(force_bytes(user.pk)),
                    default_token_generator.make_token(user),
                ],
            ),
        )
        validade = settings.PASSWORD_RESET_TIMEOUT // 3600
        if primeiro_acesso:
            assunto = f"{nome} - Crie sua senha"
            abertura = f"Seu acesso foi criado: {nome}."
            aviso = "Se não foi você quem pediu, ignore esta mensagem."
        else:
            assunto = f"{nome} - Redefinir senha"
            abertura = "Recebemos um pedido para redefinir sua senha."
            aviso = "Se não foi você quem pediu, ignore esta mensagem. Sua senha não mudou."
        texto = (
            f"Olá,\n\n{abertura}\n\n"
            f"Defina sua senha neste link:\n{link}\n\n"
            f"O link vale por {validade} horas e só pode ser usado uma vez.\n\n{aviso}"
        )
    send_mail(
        subject=assunto,
        message=texto,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[user.email],
        fail_silently=False,
    )


def esqueceu_acesso_view(request):
    """Primeiro acesso ou senha esquecida: manda um link, com a mesma resposta para todos."""
    if settings.DEMO:
        messages.info(request, "Na demonstração, use uma das contas de exemplo.")
        return redirect("intra:login")
    form = EsqueceuAcessoForm(request.POST or None)
    enviado = False
    email = form.cleaned_data["email"].strip().lower() if form.is_valid() else ""
    if email and tentativas.bloqueado(tentativas.LINK, email):
        enviado = True  # mesma resposta, sem mandar outro e-mail
    elif email:
        tentativas.registrar(tentativas.LINK, email)
        user = User.objects.filter(email__iexact=email).order_by("-is_active", "pk").first()
        primeiro_acesso = user is None
        if primeiro_acesso:
            user = User.objects.create_user(username=email[:150], email=email)
            PerfilSolicitante.objects.get_or_create(user=user)
            gestores.conceder_se_autorizado(user)
        try:
            if user.is_active:
                _enviar_email_acesso(
                    request, user, primeiro_acesso or not user.has_usable_password()
                )
            enviado = True
        except Exception:
            logger.exception("Falha ao enviar e-mail de acesso (usuário #%s)", user.pk)
            messages.error(
                request,
                "Não foi possível enviar o e-mail agora. Tente novamente em alguns minutos.",
            )

    return render(
        request,
        "intra/esqueceu_acesso.html",
        {"form": form, "enviado": enviado},
    )


class DefinirSenhaForm(SetPasswordForm):
    """Grava só a senha: a conta pode ter sido desativada enquanto a página estava aberta."""

    def save(self, commit=True):
        user = super().save(commit=False)
        if commit:
            user.save(update_fields=["password"])
        return user


class RedefinirSenhaConfirmView(PasswordResetConfirmView):
    form_class = DefinirSenhaForm
    template_name = "intra/redefinir_senha_confirm.html"
    success_url = "/login/"
    post_reset_login = False

    def form_valid(self, form):
        result = super().form_valid(form)
        tentativas.limpar(self.user)
        messages.success(self.request, "Senha redefinida. Faça login com sua nova senha.")
        return result


@login_required
def completar_cadastro_view(request):
    """Primeiro acesso: obriga preenchimento de nome e dados de pagamento."""
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
    form = CompletarCadastroForm(request.POST or None, instance=perfil)
    if form.is_valid():
        form.save()

        # Normaliza roles legadas após o primeiro cadastro.
        # Quem está na lista do financeiro entra como gestor; os demais, como solicitante.
        allowed_roles = {
            RegraUsuario.ROLE_GESTOR,
            RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO,
        }
        request.user.regras_usuario.exclude(role__in=allowed_roles).delete()
        gestores.conceder_se_autorizado(request.user)
        gestores.ligar_pedidos(request.user)

        messages.success(request, "Cadastro concluído. Você já pode usar a plataforma.")
        next_url = request.POST.get("next") or request.GET.get("next")
        return redirect(_safe_next_url(next_url, default_name="intra:home"))
    return render(request, "intra/completar_cadastro.html", {"form": form})


@login_required
def home(request):
    """Página inicial com sidebar."""
    papel = "admin" if _is_gestor(request.user) else "gestor" if _is_gestor_simples(request.user) else "solicitante"
    return render(
        request,
        "intra/home.html",
        {
            "para_assinar": assinaturas.pendentes_de(request.user),
            "tela": {"chaveDoTour": f"tour_completo_{request.user.pk}_{papel}"},
        },
    )


@login_required
@medir_tempo
def meu_perfil(request):
    """Visualização e edição das informações do perfil do usuário."""
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
    
    # Processar formulário de trocar senha
    senha_form = TrocarSenhaForm(user=request.user, data=request.POST if 'trocar_senha' in request.POST else None)
    if 'trocar_senha' in request.POST:
        if senha_form.is_valid():
            request.user.set_password(senha_form.cleaned_data['nova_senha'])
            request.user.save(update_fields=["password"])
            messages.success(request, "Senha alterada com sucesso!")
            return redirect("intra:meu_perfil")
        else:
            # Capturar erros específicos do formulário
            error_messages = []
            for field, errors in senha_form.errors.items():
                for error in errors:
                    error_messages.append(str(error))
            
            # Se houver erros de campo específicos, usar o primeiro
            if error_messages:
                messages.error(request, error_messages[0])
            else:
                messages.error(request, "Erro ao alterar senha. Verifique os campos e tente novamente.")
    

    # Processar formulário de editar dados de acesso (tipo PF/PJ)
    acesso_form = EditarDadosAcessoForm(
        request.POST if request.method == 'POST' and 'editar_acesso' in request.POST else None,
        instance=perfil,
    )
    if request.method == 'POST' and 'editar_acesso' in request.POST:
        if acesso_form.is_valid():
            acesso_form.save()
            messages.success(request, "Dados de acesso atualizados com sucesso!")
            return redirect("intra:meu_perfil")
    else:
        acesso_form = EditarDadosAcessoForm(instance=perfil)
    
    # Processar formulário de editar pagamento
    if request.method == 'POST' and 'editar_pagamento' in request.POST:
        form = EditarPagamentoForm(request.POST, instance=perfil)
        if form.is_valid():
            # Salvar uma cópia dos valores originais antes de salvar
            original_values = {}
            fields_to_check = [
                'forma_pagamento', 'chave_pix', 'banco_pix', 'cpf_pix',
                'banco', 'agencia', 'conta_tipo', 'conta_numero', 'cpf_transferencia'
            ]
            
            # Obter valores originais do perfil
            perfil.refresh_from_db()
            for field in fields_to_check:
                value = getattr(perfil, field, None)
                original_values[field] = str(value).strip() if value else ''
            
            # Obter valores do formulário após clean (que já processa os campos hidden)
            cleaned_data = form.cleaned_data
            new_values = {}
            for field in fields_to_check:
                value = cleaned_data.get(field)
                new_values[field] = str(value).strip() if value else ''
            
            # Comparar valores antes de salvar
            has_changes = False
            for field in fields_to_check:
                old_value = original_values.get(field, '')
                new_value = new_values.get(field, '')
                
                if old_value != new_value:
                    has_changes = True
                    break
            
            # Sempre salvar o formulário (o método save() já limpa os campos corretamente)
            form.save()
            
            if has_changes:
                messages.success(request, "Dados de pagamento atualizados com sucesso!")
            else:
                messages.info(request, "Nenhuma alteração foi detectada nos dados de pagamento.")
            return redirect("intra:meu_perfil")
        else:
            # Não redirecionar quando houver erros - manter em modo de edição
            # Os erros serão exibidos inline nos campos do formulário
            pass
    else:
        form = EditarPagamentoForm(instance=perfil)
    
    # Se não foi POST de trocar senha, criar formulário vazio
    if 'trocar_senha' not in request.POST:
        senha_form = TrocarSenhaForm(user=request.user)
    
    perfil.refresh_from_db()  # fora do formulário, a tela mostra o que está gravado
    return render(request, "intra/meu_perfil.html", {
        "perfil": perfil,
        "form": form,
        "acesso_form": acesso_form,
        "senha_form": senha_form
    })
