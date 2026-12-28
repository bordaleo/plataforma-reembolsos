"""As telas do código do celular: ao entrar e em Meu perfil."""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

from .. import segundo_fator, tentativas
from ..comum import _safe_next_url


def _seguir(request):
    return redirect(_safe_next_url(request.GET.get("next"), default_name="intra:home"))


@never_cache
@login_required
def login_codigo(request):
    """O segundo passo da entrada. O middleware manda para cá, e só daqui a sessão presa sai."""
    if segundo_fator.falta(request) != segundo_fator.CODIGO:
        return _seguir(request)
    erro = ""
    if request.method == "POST":
        reserva = request.POST.get("reserva", "").strip()
        erro = segundo_fator.conferir(request.user, request.POST.get("codigo", ""), reserva)
        if not erro:
            segundo_fator.liberar(request)
            if reserva:
                sobram = len(segundo_fator.do_usuario(request.user).reservas.split())
                messages.warning(
                    request,
                    f"Você entrou com um código de reserva, que não vale mais. Restam {sobram}. "
                    "Se trocou de celular, cadastre o novo em Meu perfil.",
                )
            return _seguir(request)
    return render(request, "intra/login_codigo.html", {
        "erro": erro, "next": request.GET.get("next", ""), "com_reserva": bool(request.POST.get("reserva")),
    })


@never_cache
@login_required
def codigo_do_celular(request):
    """Liga, troca de celular, desliga e gera códigos de reserva. Tudo pede a senha."""
    if settings.DEMO:
        messages.info(request, "Na demonstração, o código do celular fica desligado, porque as contas são de todos.")
        return redirect("intra:meu_perfil")
    user, erro, reservas = request.user, "", []
    presa = bool(segundo_fator.falta(request))
    acao = request.POST.get("acao", "")
    if request.method == "POST":
        texto, atual, reserva = (request.POST.get(campo, "").strip() for campo in ("codigo", "codigo_atual", "reserva"))
        erro = tentativas.erro_na_senha(user, request.POST.get("senha", ""))
        if not erro and acao == "ligar":
            segredo = segundo_fator.segredo_em_aberto(request)
            erro, reservas = segundo_fator.ligar(user, segredo, texto, atual, reserva)
            if not erro:
                request.session.pop(segundo_fator.SEGREDO_NOVO, None)
                segundo_fator.liberar(request)
        elif not erro and acao == "reservas":
            erro, reservas = segundo_fator.novas_reservas(user, atual)
        elif not erro and acao == "desligar":
            erro = segundo_fator.desligar(user, atual, reserva)
            if not erro:
                messages.success(request, "Código do celular desligado.")
                return redirect("intra:meu_perfil")
    if reservas:
        return render(request, "intra/codigos_de_reserva.html", {
            "reservas": reservas, "next": _seguir(request).url if presa else "",
        })
    segredo = segundo_fator.segredo_em_aberto(request)
    endereco = segundo_fator.endereco(user, segredo)
    return render(request, "intra/codigo_do_celular.html", {
        "fator": segundo_fator.do_usuario(user),
        "presa": presa,
        "exigido": segundo_fator.exigido(user),
        "erro": erro,
        "acao": acao,
        "next": request.GET.get("next", ""),
        "segredo": " ".join(segredo[i:i + 4] for i in range(0, len(segredo), 4)),
        "endereco": endereco,
        "qr_code": segundo_fator.qr_code(endereco),
    })
