from django.urls import path
from django.views.generic import TemplateView
from . import views, views_anexos, views_gestores

app_name = "intra"

urlpatterns = [
    path("", views.home, name="home"),
    path("reembolso/", views.reembolso, name="reembolso"),
    path("meus-reembolsos/", views.meus_reembolsos, name="meus_reembolsos"),
    path("aprovar-reembolsos/", views.aprovar_reembolsos, name="aprovar_reembolsos"),
    path("ultimos-reembolsos/", views.ultimos_reembolsos, name="ultimos_reembolsos"),
    path("ultimos-reembolsos-gestor/", views.ultimos_reembolsos_gestor, name="ultimos_reembolsos_gestor"),
    path("dashboard/", views.dashboard_gestor, name="dashboard_gestor"),
    path("dashboard/export-pptx/", views.dashboard_export_pptx, name="dashboard_export_pptx"),
    path("dashboard/export-excel/", views.dashboard_export_excel, name="dashboard_export_excel"),
    path("dashboard/solicitacoes/", views.dashboard_solicitacoes_json, name="dashboard_solicitacoes_json"),
    path("reembolso/decidir-lote/", views.reembolso_decidir_lote, name="reembolso_decidir_lote"),
    path("reembolso/<int:pk>/decidir/", views.reembolso_decidir, name="reembolso_decidir"),
    path("reembolso/<int:pk>/marcar-pago/", views.reembolso_marcar_pago, name="reembolso_marcar_pago"),
    path(
        "reembolso/<int:pk>/enviar-docusign/",
        views.reembolso_enviar_docusign,
        name="reembolso_enviar_docusign",
    ),
    path(
        "reembolso/<int:pk>/assinar/",
        views.reembolso_assinar,
        name="reembolso_assinar",
    ),
    path(
        "reembolso/<int:pk>/reenviar-docusign/",
        views.reembolso_reenviar_docusign,
        name="reembolso_reenviar_docusign",
    ),
    path("reembolso/<int:pk>/programar-pagamento/", views.reembolso_programar_pagamento, name="reembolso_programar_pagamento"),
    path("reembolso/<int:pk>/concluir/", views.reembolso_concluir, name="reembolso_concluir"),
    path("reembolso/<int:pk>/pdf/", views.reembolso_pdf, name="reembolso_pdf"),
    path("reembolso/<int:pk>/detalhe/", views.reembolso_detalhe_json, name="reembolso_detalhe_json"),
    path("reembolso/<int:pk>/detalhe-gestor/", views.reembolso_detalhe_gestor_json, name="reembolso_detalhe_gestor_json"),
    path("reembolso/<int:pk>/anexos/", views.reembolso_anexos_json, name="reembolso_anexos_json"),
    path(
        "reembolso/<int:pk>/editar-admin/",
        views.reembolso_admin_editar,
        name="reembolso_admin_editar",
    ),
    path(
        "reembolso/<int:pk>/excluir-admin/",
        views.reembolso_admin_excluir,
        name="reembolso_admin_excluir",
    ),
    path("anexo/<int:pk>/", views_anexos.item_anexo, name="item_anexo"),
    path("meu-perfil/", views.meu_perfil, name="meu_perfil"),
    path("gestao-cadastros/", views.gestao_cadastros, name="gestao_cadastros"),
    path(
        "gestao-cadastros/<int:user_id>/editar/",
        views.gestao_cadastro_editar,
        name="gestao_cadastro_editar",
    ),
    path("gestores/", views_gestores.gestores_view, name="gestores"),
    path("gestores/adicionar/", views_gestores.gestores_adicionar, name="gestores_adicionar"),
    path("gestores/decidir/", views_gestores.gestores_decidir, name="gestores_decidir"),
    path("gestao-despesas/", views.gestao_despesas, name="gestao_despesas"),
    path(
        "gestao-despesas/tipo/novo/",
        views.gestao_tipo_despesa_form,
        name="gestao_tipo_despesa_novo",
    ),
    path(
        "gestao-despesas/tipo/<int:tipo_id>/editar/",
        views.gestao_tipo_despesa_form,
        name="gestao_tipo_despesa_editar",
    ),
    path(
        "gestao-despesas/codigo/novo/",
        views.gestao_codigo_orcamento_form,
        name="gestao_codigo_orcamento_novo",
    ),
    path(
        "gestao-despesas/codigo/<int:codigo_id>/editar/",
        views.gestao_codigo_orcamento_form,
        name="gestao_codigo_orcamento_editar",
    ),
    path(
        "gestao-despesas/programa/novo/",
        views.gestao_programa_form,
        name="gestao_programa_novo",
    ),
    path(
        "gestao-despesas/programa/<int:programa_id>/editar/",
        views.gestao_programa_form,
        name="gestao_programa_editar",
    ),
    path("completar-cadastro/", views.completar_cadastro_view, name="completar_cadastro"),
    path("buscar-gestores/", views.buscar_gestores_json, name="buscar_gestores"),
    path("manual/", TemplateView.as_view(template_name="intra/manual.html"), name="manual"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("esqueceu-acesso/", views.esqueceu_acesso_view, name="esqueceu_acesso"),
    path(
        "redefinir-senha/<uidb64>/<token>/",
        views.RedefinirSenhaConfirmView.as_view(),
        name="redefinir_senha",
    ),
]
