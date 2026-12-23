"""E-mails enviados em cada etapa do pedido."""
import html
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse
from django.utils.timezone import localtime

from .models import PerfilSolicitante, RegraUsuario
from .pedido_assinatura import _obter_dados_gestor_para_assinatura

logger = logging.getLogger(__name__)
User = get_user_model()


def _enviar_email_aprovacao_gestor(solicitacao, aprovado=True):
    """Envia e-mail ao solicitante quando o gestor aprova ou rejeita."""
    try:
        solicitante_email = solicitacao.user.email
        if not solicitante_email:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Formatar data
        data_aprovacao = localtime(solicitacao.aprovado_em_gestor).strftime("%d/%m/%Y %H:%M") if solicitacao.aprovado_em_gestor else ""
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if aprovado:
            subject = "Solicitação de Reembolso Aprovada pelo Gestor - Plataforma de Reembolsos"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA PELO GESTOR\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da aprovação pelo gestor: {data_aprovacao}\n"
                f"{'-'*60}\n\n"
                f"A solicitação agora aguarda aprovação do gestor administrativo.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #27ae60; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #27ae60; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA PELO GESTOR
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px;"><strong>Data da aprovação pelo gestor:</strong></td><td style="padding: 8px;">{data_aprovacao}</td></tr>
                    </table>
                </div>
                <p>A solicitação agora aguarda aprovação do gestor administrativo.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        else:
            subject = "Solicitação de Reembolso Rejeitada pelo Gestor - Plataforma de Reembolsos"
            motivo = solicitacao.motivo_rejeicao_gestor or "Não informado"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da rejeição: {data_aprovacao}\n"
                f"Motivo da rejeição: {motivo}\n"
                f"{'-'*60}\n\n"
                f"Se tiver dúvidas sobre a rejeição, entre em contato com o gestor.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            motivo_escaped = html.escape(motivo)
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #e74c3c; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #e74c3c; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da rejeição:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{data_aprovacao}</td></tr>
                        <tr><td style="padding: 8px; vertical-align: top;"><strong>Motivo da rejeição:</strong></td><td style="padding: 8px; white-space: pre-wrap; word-wrap: break-word;">{motivo_escaped}</td></tr>
                    </table>
                </div>
                <p>Se tiver dúvidas sobre a rejeição, entre em contato com o gestor.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[solicitante_email],
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de aprovação/rejeição do gestor: {e}")


def _enviar_email_nova_solicitacao_gestor_admin(solicitacao, request=None):
    """Envia e-mail aos gestores administrativos quando uma solicitação é aprovada pelo gestor."""
    try:
        # Buscar todos os gestores administrativos
        gestores = User.objects.filter(
            regras_usuario__role=RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        ).distinct()
        
        if not gestores.exists():
            return
        
        emails_gestores = []
        for gestor in gestores:
            if gestor.email:
                emails_gestores.append(gestor.email)
        
        if not emails_gestores:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        nome_solicitante_escaped = html.escape(nome_solicitante)
        email_solicitante_escaped = html.escape(solicitacao.user.email)
        centro_custo_escaped = html.escape(solicitacao.centro_custo)
        
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if request:
            aprovar_url = request.build_absolute_uri(reverse("intra:aprovar_reembolsos"))
        else:
            aprovar_url = "http://127.0.0.1:8000/aprovar-reembolsos/"
        
        subject = "Nova Solicitação de Reembolso Aprovada pelo Gestor - Aguardando Aprovação Administrativa"
        
        message = (
            f"Olá,\n\n"
            f"{'='*60}\n"
            f"SOLICITAÇÃO DE REEMBOLSO APROVADA PELO GESTOR - AGUARDANDO SUA APROVAÇÃO\n"
            f"{'='*60}\n\n"
            f"DETALHES DA SOLICITAÇÃO:\n"
            f"{'-'*60}\n"
            f"ID: {solicitacao.pk}\n"
            f"Solicitante: {nome_solicitante} ({solicitacao.user.email})\n"
            f"Valor total: {valor_formatado}\n"
            f"Centro de custo: {solicitacao.centro_custo}\n"
            f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
            f"Status: Aprovada pelo Gestor - Aguardando Aprovação Administrativa\n"
            f"{'-'*60}\n\n"
            f"Para visualizar e processar a solicitação, acesse:\n"
            f"{aprovar_url}\n\n"
            f"Atenciosamente,\n"
            f"Financeiro"
        )
        
        html_message = f"""
        <html>
        <head>
            <meta charset="UTF-8">
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50; margin: 0; padding: 0; background-color: #f5f7fa;">
            <div style="max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border: 1px solid #e1e8ed;">
                <div style="background-color: #1a252f; padding: 30px 20px; text-align: center;">
                    <h1 style="color: #ecf0f1; margin: 0; font-size: 24px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;">
                        Solicitação Aprovada pelo Gestor
                    </h1>
                    <p style="color: #bdc3c7; margin: 10px 0 0 0; font-size: 16px; font-weight: 500;">
                        Aguardando sua aprovação administrativa
                    </p>
                </div>
                
                <div style="background-color: #fff3cd; border-left: 5px solid #34495e; padding: 15px 20px; margin: 20px;">
                    <p style="margin: 0; color: #856404; font-weight: bold; font-size: 14px;">
                        Ação necessária: Esta solicitação foi aprovada pelo gestor e requer sua aprovação administrativa
                    </p>
                </div>
                
                <div style="padding: 0 20px 20px 20px;">
                    <h2 style="color: #34495e; border-bottom: 3px solid #34495e; padding-bottom: 10px; margin: 20px 0 15px 0; font-size: 18px; font-weight: 600;">
                        Detalhes da Solicitação
                    </h2>
                    <table style="width: 100%; border-collapse: collapse; background-color: #f5f7fa; border-radius: 4px; overflow: hidden; border: 1px solid #e1e8ed;">
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; width: 35%; border-bottom: 1px solid #e1e8ed;">ID da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 16px;">#{solicitacao.pk}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Solicitante:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{nome_solicitante_escaped}<br><span style="color: #7f8c8d; font-size: 13px;">{email_solicitante_escaped}</span></td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Valor Total:</td>
                            <td style="padding: 12px 15px; color: #27ae60; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 18px;">{valor_formatado}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Centro de Custo:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Data da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y às %H:%M')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e;">Status:</td>
                            <td style="padding: 12px 15px;">
                                <span style="background-color: #f39c12; color: #ffffff; padding: 5px 12px; border-radius: 4px; font-weight: 600; font-size: 13px; text-transform: uppercase;">
                                    Aprovada pelo Gestor
                                </span>
                            </td>
                        </tr>
                    </table>
                    
                    <div style="text-align: center; margin: 30px 0;">
                        <!--[if mso]>
                        <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{aprovar_url}" style="height:48px;v-text-anchor:middle;width:520px;" arcsize="8%" strokecolor="#1a252f" fillcolor="#1a252f">
                            <w:anchorlock/>
                            <center style="color:#ffffff; font-family:Segoe UI, Arial, sans-serif; font-size:16px; font-weight:600;">
                                Clique aqui para Visualizar e Processar Solicitação
                            </center>
                        </v:roundrect>
                        <![endif]-->
                        <!--[if !mso]><!-- -->
                        <a href="{aprovar_url}" style="display:inline-block; background-color:#1a252f; color:#ffffff; text-decoration:none; padding:15px 40px; border-radius:6px; font-weight:600; font-size:16px;">
                            Clique aqui para Visualizar e Processar Solicitação
                        </a>
                        <!--<![endif]-->
                    </div>
                </div>
                
                <div style="background-color: #f5f7fa; padding: 20px; text-align: center; border-top: 1px solid #e1e8ed;">
                    <p style="margin: 0; color: #7f8c8d; font-size: 13px;">
                        Este é um e-mail automático. Por favor, não responda.<br>
                        <strong style="color: #34495e;">Financeiro</strong>
                    </p>
                </div>
            </div>
        </body>
        </html>
        """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=emails_gestores,
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de nova solicitação aprovada pelo gestor: {e}")


def _enviar_email_aprovacao_final(solicitacao, aprovado=True):
    """Envia e-mail ao solicitante e ao gestor quando o gestor administrativo aprova ou rejeita."""
    try:
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        # Formatar data
        data_aprovacao = localtime(solicitacao.aprovado_em_gestor_admin).strftime("%d/%m/%Y %H:%M") if solicitacao.aprovado_em_gestor_admin else ""
        
        # Formatar valor
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        # Lista de destinatários: solicitante e gestor (se houver)
        destinatarios = []
        if solicitacao.user.email:
            destinatarios.append(solicitacao.user.email)
        
        # Incluir aprovador informado na solicitação, quando houver.
        email_aprovador, _ = _obter_dados_gestor_para_assinatura(solicitacao)
        if email_aprovador and email_aprovador not in destinatarios:
            destinatarios.append(email_aprovador)
        
        if not destinatarios:
            return
        
        if aprovado:
            subject = "Solicitação de Reembolso Aprovada - Plataforma de Reembolsos"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da aprovação final: {data_aprovacao}\n"
                f"{'-'*60}\n\n"
                f"O reembolso será processado conforme os procedimentos internos.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #27ae60; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #27ae60; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI APROVADA
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px;"><strong>Data da aprovação final:</strong></td><td style="padding: 8px;">{data_aprovacao}</td></tr>
                    </table>
                </div>
                <p>O reembolso será processado conforme os procedimentos internos.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        else:
            subject = "Solicitação de Reembolso Rejeitada pelo Gestor Administrativo - Plataforma de Reembolsos"
            motivo = solicitacao.motivo_rejeicao_gestor_admin or "Não informado"
            message = (
                f"Olá {nome_solicitante},\n\n"
                f"{'='*60}\n"
                f"SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR ADMINISTRATIVO\n"
                f"{'='*60}\n\n"
                f"DETALHES DA SOLICITAÇÃO:\n"
                f"{'-'*60}\n"
                f"ID: {solicitacao.pk}\n"
                f"Valor total: {valor_formatado}\n"
                f"Centro de custo: {solicitacao.centro_custo}\n"
                f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
                f"Data da rejeição: {data_aprovacao}\n"
                f"Motivo da rejeição: {motivo}\n"
                f"{'-'*60}\n\n"
                f"Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.\n\n"
                f"Atenciosamente,\n"
                f"Financeiro"
            )
            motivo_escaped = html.escape(motivo)
            nome_solicitante_escaped = html.escape(nome_solicitante)
            centro_custo_escaped = html.escape(solicitacao.centro_custo)
            
            html_message = f"""
            <html>
            <head>
                <meta charset="UTF-8">
            </head>
            <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50;">
                <p>Olá {nome_solicitante_escaped},</p>
                <div style="border: 2px solid #e74c3c; padding: 15px; margin: 20px 0; background-color: #f5f7fa;">
                    <h2 style="color: #e74c3c; margin: 0; text-align: center;">
                        SUA SOLICITAÇÃO DE REEMBOLSO FOI REJEITADA PELO GESTOR ADMINISTRATIVO
                    </h2>
                </div>
                <div style="margin: 20px 0;">
                    <h3 style="color: #34495e; border-bottom: 2px solid #e1e8ed; padding-bottom: 10px;">
                        DETALHES DA SOLICITAÇÃO:
                    </h3>
                    <table style="width: 100%; border-collapse: collapse;">
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>ID:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{solicitacao.pk}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Valor total:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{valor_formatado}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Centro de custo:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da solicitação:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}</td></tr>
                        <tr><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;"><strong>Data da rejeição:</strong></td><td style="padding: 8px; border-bottom: 1px solid #e1e8ed;">{data_aprovacao}</td></tr>
                        <tr><td style="padding: 8px; vertical-align: top;"><strong>Motivo da rejeição:</strong></td><td style="padding: 8px; white-space: pre-wrap; word-wrap: break-word;">{motivo_escaped}</td></tr>
                    </table>
                </div>
                <p>Se tiver dúvidas sobre a rejeição, entre em contato com o gestor administrativo.</p>
                <p>Atenciosamente,<br>Financeiro</p>
            </body>
            </html>
            """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=destinatarios,
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de aprovação/rejeição final: {e}")


def _enviar_email_nova_solicitacao_gestor(solicitacao, request=None, email_gestor=None):
    """Envia e-mail ao gestor quando uma nova solicitação é criada pelo seu solicitante."""
    try:
        if not email_gestor:
            return
        
        # Buscar nome do solicitante
        try:
            perfil = PerfilSolicitante.objects.get(user=solicitacao.user)
            nome_solicitante = perfil.nome_solicitante or solicitacao.user.get_full_name() or solicitacao.user.email
        except PerfilSolicitante.DoesNotExist:
            nome_solicitante = solicitacao.user.get_full_name() or solicitacao.user.email
        
        nome_solicitante_escaped = html.escape(nome_solicitante)
        email_solicitante_escaped = html.escape(solicitacao.user.email)
        centro_custo_escaped = html.escape(solicitacao.centro_custo)
        
        valor_formatado = f"R$ {solicitacao.valor_total:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        
        if request:
            aprovar_url = request.build_absolute_uri(reverse("intra:aprovar_reembolsos"))
        else:
            aprovar_url = "http://127.0.0.1:8000/aprovar-reembolsos/"
        
        subject = "Nova Solicitação de Reembolso Aguardando sua Aprovação - Plataforma de Reembolsos"
        
        message = (
            f"Olá,\n\n"
            f"{'='*60}\n"
            f"NOVA SOLICITAÇÃO DE REEMBOLSO AGUARDANDO SUA APROVAÇÃO\n"
            f"{'='*60}\n\n"
            f"DETALHES DA SOLICITAÇÃO:\n"
            f"{'-'*60}\n"
            f"ID: {solicitacao.pk}\n"
            f"Solicitante: {nome_solicitante} ({solicitacao.user.email})\n"
            f"Valor total: {valor_formatado}\n"
            f"Centro de custo: {solicitacao.centro_custo}\n"
            f"Data da solicitação: {localtime(solicitacao.criado_em).strftime('%d/%m/%Y %H:%M')}\n"
            f"Status: Pendente - Aguardando sua aprovação\n"
            f"{'-'*60}\n\n"
            f"Para visualizar e processar a solicitação, acesse:\n"
            f"{aprovar_url}\n\n"
            f"Atenciosamente,\n"
            f"Financeiro"
        )
        
        html_message = f"""
        <html>
        <head>
            <meta charset="UTF-8">
        </head>
        <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif; line-height: 1.6; color: #2c3e50; margin: 0; padding: 0; background-color: #f5f7fa;">
            <div style="max-width: 600px; margin: 20px auto; background-color: #ffffff; border-radius: 6px; overflow: hidden; box-shadow: 0 2px 4px rgba(0,0,0,0.1); border: 1px solid #e1e8ed;">
                <div style="background-color: #1a252f; padding: 30px 20px; text-align: center;">
                    <h1 style="color: #ecf0f1; margin: 0; font-size: 24px; font-weight: 600; text-transform: uppercase; letter-spacing: 1px;">
                        Nova Solicitação de Reembolso
                    </h1>
                    <p style="color: #bdc3c7; margin: 10px 0 0 0; font-size: 16px; font-weight: 500;">
                        Aguardando sua aprovação
                    </p>
                </div>
                
                <div style="background-color: #fff3cd; border-left: 5px solid #34495e; padding: 15px 20px; margin: 20px;">
                    <p style="margin: 0; color: #856404; font-weight: bold; font-size: 14px;">
                        Ação necessária: Esta solicitação requer sua atenção
                    </p>
                </div>
                
                <div style="padding: 0 20px 20px 20px;">
                    <h2 style="color: #34495e; border-bottom: 3px solid #34495e; padding-bottom: 10px; margin: 20px 0 15px 0; font-size: 18px; font-weight: 600;">
                        Detalhes da Solicitação
                    </h2>
                    <table style="width: 100%; border-collapse: collapse; background-color: #f5f7fa; border-radius: 4px; overflow: hidden; border: 1px solid #e1e8ed;">
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; width: 35%; border-bottom: 1px solid #e1e8ed;">ID da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 16px;">#{solicitacao.pk}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Solicitante:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{nome_solicitante_escaped}<br><span style="color: #7f8c8d; font-size: 13px;">{email_solicitante_escaped}</span></td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Valor Total:</td>
                            <td style="padding: 12px 15px; color: #27ae60; border-bottom: 1px solid #e1e8ed; font-weight: 600; font-size: 18px;">{valor_formatado}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Centro de Custo:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{centro_custo_escaped}</td>
                        </tr>
                        <tr style="background-color: #ecf0f1;">
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e; border-bottom: 1px solid #e1e8ed;">Data da Solicitação:</td>
                            <td style="padding: 12px 15px; color: #2c3e50; border-bottom: 1px solid #e1e8ed;">{localtime(solicitacao.criado_em).strftime('%d/%m/%Y às %H:%M')}</td>
                        </tr>
                        <tr>
                            <td style="padding: 12px 15px; font-weight: 600; color: #34495e;">Status:</td>
                            <td style="padding: 12px 15px;">
                                <span style="background-color: #f39c12; color: #ffffff; padding: 5px 12px; border-radius: 4px; font-weight: 600; font-size: 13px; text-transform: uppercase;">
                                    Pendente
                                </span>
                            </td>
                        </tr>
                    </table>
                    
                    <div style="text-align: center; margin: 30px 0;">
                        <!--[if mso]>
                        <v:roundrect xmlns:v="urn:schemas-microsoft-com:vml" href="{aprovar_url}" style="height:48px;v-text-anchor:middle;width:520px;" arcsize="8%" strokecolor="#1a252f" fillcolor="#1a252f">
                            <w:anchorlock/>
                            <center style="color:#ffffff; font-family:Segoe UI, Arial, sans-serif; font-size:16px; font-weight:600;">
                                Clique aqui para Visualizar e Processar Solicitação
                            </center>
                        </v:roundrect>
                        <![endif]-->
                        <!--[if !mso]><!-- -->
                        <a href="{aprovar_url}" style="display:inline-block; background-color:#1a252f; color:#ffffff; text-decoration:none; padding:15px 40px; border-radius:6px; font-weight:600; font-size:16px;">
                            Clique aqui para Visualizar e Processar Solicitação
                        </a>
                        <!--<![endif]-->
                    </div>
                </div>
                
                <div style="background-color: #f5f7fa; padding: 20px; text-align: center; border-top: 1px solid #e1e8ed;">
                    <p style="margin: 0; color: #7f8c8d; font-size: 13px;">
                        Este é um e-mail automático. Por favor, não responda.<br>
                        <strong style="color: #34495e;">Financeiro</strong>
                    </p>
                </div>
            </div>
        </body>
        </html>
        """
        
        email = EmailMultiAlternatives(
            subject=subject,
            body=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email_gestor],
        )
        email.attach_alternative(html_message, "text/html")
        email.send(fail_silently=True)
    except Exception as e:
        logger.error(f"Erro ao enviar e-mail de nova solicitação ao gestor: {e}")

