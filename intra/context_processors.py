"""
Context processor para expor is_gestor nas templates.
Gestor = usuário com regra "Gestor" ou "Gestor Administrativo" (Regras de usuários no Admin).
"""
from django.conf import settings
from django.urls import reverse

from . import empresa
from .models import GestorAutorizado, PedidoExclusao, RegraUsuario, PerfilSolicitante


def demonstracao(request):
    return {
        "DEMO": settings.DEMO,
        "SITE_ATIVO": settings.SITE_ATIVO,
        "PERSONALIZACAO_ATIVA": settings.PERSONALIZACAO_ATIVA,
        "marca": marca(),
    }


def marca():
    """Nome, cor e endereço do logo para as telas e os e-mails."""
    config = empresa.atual()
    versao = f"{config.atualizado_em:%Y%m%d%H%M%S}" if config.logo else ""
    return {
        "nome": config.nome,
        "cor": config.cor,
        "logo": f"{reverse('intra:marca_logo')}?v={versao}" if config.logo else "",
        "propria": not empresa.sem_marca_propria(),
    }


def intra_context(request):
    # Proteção contra request sem user (caso raro, mas pode acontecer)
    if not hasattr(request, 'user') or not request.user.is_authenticated:
        return {"is_gestor": False, "is_gestor_simples": False, "is_gestor_admin": False, "user_display_name": ""}
    
    try:
        is_gestor_simples = request.user.regras_usuario.filter(
            role=RegraUsuario.ROLE_GESTOR
        ).exists()
        is_gestor_admin = request.user.regras_usuario.filter(
            role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        ).exists()
        is_gestor = is_gestor_simples or is_gestor_admin
        
        # Buscar nome do usuário para exibição
        user_display_name = ""
        try:
            perfil = PerfilSolicitante.objects.get(user=request.user)
            if perfil.nome_solicitante:
                user_display_name = perfil.nome_solicitante
        except PerfilSolicitante.DoesNotExist:
            pass
        
        if not user_display_name:
            user_display_name = request.user.get_full_name() or request.user.email
        
        return {
            "is_gestor": is_gestor,
            "is_gestor_simples": is_gestor_simples,
            "is_gestor_admin": is_gestor_admin,
            "user_display_name": user_display_name,
            "gestores_pendentes": (
                GestorAutorizado.objects.filter(situacao=GestorAutorizado.PENDENTE).count()
                if is_gestor_admin
                else 0
            ),
            "exclusoes_pendentes": (
                PedidoExclusao.objects.filter(situacao=PedidoExclusao.ABERTO).count()
                if is_gestor_admin
                else 0
            ),
        }
    except Exception:
        # Em caso de qualquer erro, retornar valores padrão seguros
        return {"is_gestor": False, "is_gestor_simples": False, "is_gestor_admin": False, "user_display_name": ""}
