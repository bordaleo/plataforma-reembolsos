"""Entrada, saída, senha, cadastro da própria pessoa e tela inicial."""
import logging
from datetime import timedelta
from smtplib import SMTPRecipientsRefused

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.hashers import UNUSABLE_PASSWORD_PREFIX
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.views import PasswordResetConfirmView
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .. import assinaturas, cadastro, decisoes, empresa, gestores, lembretes, segundo_fator, segundo_plano, tentativas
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
from ..models import GestorAutorizado, PerfilSolicitante, RegraUsuario

logger = logging.getLogger(__name__)
User = get_user_model()


def login_view(request):
    if request.user.is_authenticated:
        return redirect(_safe_next_url(request.GET.get("next"), default_name="intra:home"))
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
    return render(request, "intra/login.html", {"form": form, "next": request.GET.get("next", "")})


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


def _conta_do_primeiro_acesso(email):
    """A conta deste e-mail, criada se faltar, e se ela é nova. (None, False) quando não dá para criar."""
    busca = User.objects.filter(email__iexact=email).order_by("-is_active", "pk")
    if user := busca.first():
        return user, False
    # Conta do painel sem e-mail, com este texto como nome de usuário: o administrador precisa completar.
    if User.objects.filter(username__iexact=email[:150]).exists():
        logger.warning("Primeiro acesso recusado: o nome de usuário já é de uma conta sem este e-mail.")
        return None, False
    # Quem criou a senha sai da conta. O teto vale só para contas novas: recuperar a senha nunca para.
    # Quem o financeiro já autorizou não é um estranho e passa.
    autorizado = GestorAutorizado.objects.filter(
        email=gestores.normalizar(email), situacao=GestorAutorizado.AUTORIZADO
    ).exists()
    sem_senha = User.objects.filter(
        date_joined__gt=timezone.now() - timedelta(hours=1), password__startswith=UNUSABLE_PASSWORD_PREFIX,
        perfil_solicitante__nome_solicitante="",  # com nome, foi o financeiro quem criou, por planilha
    )
    if not autorizado and sem_senha.count() >= settings.CADASTROS_POR_HORA:
        tentativas.anotar_teto()
        logger.warning("Primeiro acesso recusado: %s contas novas sem senha na última hora.", settings.CADASTROS_POR_HORA)
        return None, False
    try:
        with transaction.atomic():
            gestores.travar(email, pedidos=True)
            if user := busca.first():  # o e-mail passou a ser de outra conta enquanto esta esperava
                return user, False
            user = User.objects.create_user(username=email[:150], email=email)
            PerfilSolicitante.objects.get_or_create(user=user)
            gestores.conceder_se_autorizado(user)
            gestores.ligar_pedidos(user)
    except IntegrityError:  # clique duplo: o outro pedido criou a conta neste instante
        return busca.first(), False
    return user, True


def _mandar_acesso(request, email, gravadas):
    user, primeiro_acesso = _conta_do_primeiro_acesso(email)
    if not user or not user.is_active:
        return
    try:
        _enviar_email_acesso(request, user, primeiro_acesso or not user.has_usable_password())
    except SMTPRecipientsRefused:  # endereço digitado errado não é defeito do sistema
        tentativas.desfazer(gravadas)
        logger.warning("O servidor recusou o endereço do e-mail de acesso (usuário #%s)", user.pk)
    except Exception:
        tentativas.desfazer(gravadas)  # nada saiu: tentar de novo não pode esbarrar no limite
        logger.exception("Falha ao enviar e-mail de acesso (usuário #%s)", user.pk)


def esqueceu_acesso_view(request):
    """Primeiro acesso ou senha esquecida: manda um link, com a mesma resposta para todos.

    Tudo o que depende da conta roda depois da resposta. O texto não afirma que o e-mail saiu.
    """
    if settings.DEMO:
        messages.info(request, "Na demonstração, use uma das contas de exemplo.")
        return redirect("intra:login")
    form = EsqueceuAcessoForm(request.POST or None)
    email = form.cleaned_data["email"].strip().lower() if form.is_valid() else ""
    if email and (gravadas := tentativas.registrar(tentativas.LINK, email)):
        segundo_plano.depois(_mandar_acesso, request, email, gravadas)
    return render(request, "intra/esqueceu_acesso.html", {"form": form, "pedido": bool(email)})


class DefinirSenhaForm(SetPasswordForm):
    """Grava só a senha: a conta pode ter sido desativada enquanto a página estava aberta."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for campo in self.fields.values():
            campo.strip = True  # como nas outras telas: o teclado do celular põe espaço no fim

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
    pronto = "Senha redefinida. Faça login com sua nova senha."

    def form_valid(self, form):
        result = super().form_valid(form)
        tentativas.limpar(self.user)
        if self.request.user.is_authenticated:  # num computador dividido, a conta aberta pode ser de um colega
            logout(self.request)
        messages.success(self.request, self.pronto)
        return result


@login_required
def completar_cadastro_view(request):
    """Primeiro acesso: obriga preenchimento de nome e dados de pagamento."""
    with transaction.atomic():
        if request.method == "POST":
            gestores.travar(request.user.email, pedidos=True)
        conta, perfil = cadastro.travar(request.user.pk)
        if not conta:
            return _conta_excluida(request)
        form = CompletarCadastroForm(request.POST or None, instance=perfil)
        gravou = form.is_valid()
        if gravou:
            form.save()
            # Papéis antigos saem. Quem está na lista do financeiro entra como gestor; os demais, como solicitante.
            conta.regras_usuario.exclude(role__in=dict(RegraUsuario.ROLE_CHOICES)).delete()
            gestores.conceder_se_autorizado(conta)
            gestores.ligar_pedidos(conta)
    if gravou:
        messages.success(request, "Cadastro concluído. Você já pode usar a plataforma.")
        next_url = request.POST.get("next") or request.GET.get("next")
        return redirect(_safe_next_url(next_url, default_name="intra:home"))
    return render(request, "intra/completar_cadastro.html", {
        "form": form, "gestor": _is_gestor_simples(request.user),
    })


@login_required
def home(request):
    """Página inicial com sidebar."""
    lembretes.conferir(request)
    financeiro = _is_gestor(request.user)
    return render(
        request,
        "intra/home.html",
        {
            "para_decidir": decisoes.quantos_esperam(request.user, _is_gestor_simples(request.user), financeiro),
            "para_pagar": decisoes.fila_de_pagamento(request.user).count() if financeiro else 0,
            "para_assinar": assinaturas.pendentes_de(request.user),
            "teto_em": tentativas.teto_cheio_em() if financeiro else None,
            "politica": empresa.endereco_da_politica(),
        },
    )


def _conta_excluida(request):
    """A exclusão terminou enquanto a tela estava aberta."""
    logout(request)
    messages.error(request, "Esta conta foi excluída.")
    return redirect("intra:login")


def _primeiro_erro(form):
    return next((str(e) for erros in form.errors.values() for e in erros), "")


@login_required
@medir_tempo
def meu_perfil(request):
    """Dados de acesso, de pagamento e senha da própria pessoa."""
    senha_form, acesso_form, form, gravou = TrocarSenhaForm(user=request.user), None, None, False
    if "trocar_senha" in request.POST and settings.DEMO:
        messages.info(request, "Na demonstração, a senha não muda: as contas são de todos.")
        return redirect("intra:meu_perfil")
    if "trocar_senha" in request.POST:
        senha_form = TrocarSenhaForm(user=request.user, data=request.POST)
        if senha_form.is_valid():
            request.user.set_password(senha_form.cleaned_data["nova_senha"])
            request.user.save(update_fields=["password"])
            messages.success(request, "Senha alterada com sucesso!")
            return redirect("intra:meu_perfil")
        messages.error(request, _primeiro_erro(senha_form))

    if "editar_acesso" in request.POST or "editar_pagamento" in request.POST:
        with transaction.atomic():
            conta, perfil = cadastro.travar(request.user.pk)
            if not conta:
                return _conta_excluida(request)
            if "editar_acesso" in request.POST:
                acesso_form = EditarDadosAcessoForm(request.POST, instance=perfil)
                gravou = acesso_form.is_valid()
                if gravou:
                    acesso_form.save()
                    messages.success(request, "Dados de acesso atualizados com sucesso!")
            else:
                form, mudou = cadastro.salvar_pagamento(perfil, request.POST)
                gravou = form.is_valid()
                if gravou and mudou:
                    messages.success(request, "Dados de pagamento atualizados com sucesso!")
                elif gravou:
                    messages.info(request, "Nenhuma alteração foi detectada nos dados de pagamento.")
        if gravou:
            return redirect("intra:meu_perfil")

    # Fora do formulário recusado, a tela mostra o que está gravado.
    perfil, _ = PerfilSolicitante.objects.get_or_create(user=request.user)
    return render(request, "intra/meu_perfil.html", {
        "perfil": perfil,
        "form": form or EditarPagamentoForm(instance=perfil),
        "acesso_form": acesso_form or EditarDadosAcessoForm(instance=perfil),
        "senha_form": senha_form,
        "celular": segundo_fator.do_usuario(request.user),
    })
