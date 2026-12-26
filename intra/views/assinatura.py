from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render

from .. import assinaturas
from ..tentativas import erro_na_senha


def assinar_no_sistema(request, sol, voltar):
    """Tela de leitura e assinatura. Chamada por `reembolso_assinar`."""
    papel = assinaturas.papel_de(request.user, sol)
    if not papel:
        raise PermissionDenied("Você não é parte deste documento.")
    if not assinaturas.aguarda(sol) or sol.concluido:
        messages.error(request, assinaturas.NAO_AGUARDA)
        return redirect(voltar)

    erro = ""
    if request.method == "POST":
        if request.POST.get("aceite") != "on":
            erro = "Marque que leu e concorda com o documento."
        elif erro := erro_na_senha(request.user, request.POST.get("senha")):
            erro += " Nada foi assinado."
        else:
            try:
                sol = assinaturas.assinar(
                    sol,
                    request.user,
                    request.POST.get("documento", ""),
                    # Atrás de um proxy, o endereço da pessoa vem neste cabeçalho.
                    ip=request.META.get("HTTP_X_FORWARDED_FOR")
                    or request.META.get("REMOTE_ADDR", ""),
                    navegador=request.META.get("HTTP_USER_AGENT", ""),
                )
            except assinaturas.ErroAssinatura as e:
                erro = str(e)
            else:
                fim = " Todos assinaram e o pedido foi concluído." if sol.concluido else ""
                messages.success(request, f"Você assinou o pedido #{sol.pk}.{fim}")
                return redirect(voltar)

    try:
        documento = assinaturas.preparar(sol)
    except assinaturas.ErroAssinatura as e:  # o pagamento foi desfeito enquanto a tela abria
        messages.error(request, str(e))
        return redirect(voltar)
    partes = assinaturas.signatarios(sol)
    return render(
        request,
        "intra/assinar.html",
        {
            "sol": sol,
            "documento": documento,
            "partes": partes,
            "ja_assinou": any(p["papel"] == papel and p["assinatura"] for p in partes),
            "termo": assinaturas.TERMO,
            "erro": erro,
            "voltar": voltar,
        },
    )
