"""Toda tela abre, ou recusa, do jeito esperado para cada papel."""
from datetime import timedelta

from django.core.files.base import ContentFile
from django.urls import get_resolver, reverse
from django.utils import timezone

from intra.models import CentroCusto, Programa, TipoDespesa

from .base import S, BaseReembolso

# Respostas para: visitante, colega sem relação, dono, gestor indicado, financeiro.
SO_LOGIN = (302, 200, 200, 200, 200)
SO_FINANCEIRO = (302, 403, 403, 403, 200)
CADASTROS = (302, 302, 302, 302, 200)
PUBLICA = (200, 200, 200, 200, 200)
DESLIGADA = (404, 404, 404, 404, 404)
ROTAS = {
    "home": SO_LOGIN,
    "reembolso": SO_LOGIN,
    "meus_reembolsos": SO_LOGIN,
    "meu_perfil": SO_LOGIN,
    "completar_cadastro": SO_LOGIN,
    "manual": PUBLICA,
    "privacidade": PUBLICA,
    "meus_dados": SO_LOGIN,
    "login_codigo": (302, 302, 302, 302, 302),
    "codigo_do_celular": SO_LOGIN,
    "configuracao": DESLIGADA,
    "marca_logo": DESLIGADA,
    "trocar_politica": DESLIGADA,
    "politica": DESLIGADA,
    "site_planos": DESLIGADA,
    "site_assinar": DESLIGADA,
    "site_demonstracao": DESLIGADA,
    "site_recebido": DESLIGADA,
    "site_privacidade": DESLIGADA,
    "sessao": PUBLICA,
    "saude": PUBLICA,
    "esqueceu_acesso": PUBLICA,
    "login": (200, 302, 302, 302, 302),
    "aprovar_reembolsos": (302, 403, 403, 200, 200),
    "ultimos_reembolsos_gestor": (302, 403, 403, 200, 403),
    "ultimos_reembolsos": SO_FINANCEIRO,
    "dashboard_gestor": SO_FINANCEIRO,
    "dashboard_solicitacoes_json": SO_FINANCEIRO,
    "gestao_cadastros": CADASTROS,
    "gestores": SO_FINANCEIRO,
    "carga": SO_FINANCEIRO,
    "carga_modelo": SO_FINANCEIRO,
    "gestao_despesas": CADASTROS,
    "gestao_tipo_despesa_novo": CADASTROS,
    "gestao_codigo_orcamento_novo": CADASTROS,
    "gestao_programa_novo": CADASTROS,
    "gestao_cadastro_editar": CADASTROS,
    "gestao_tipo_despesa_editar": CADASTROS,
    "gestao_codigo_orcamento_editar": CADASTROS,
    "gestao_programa_editar": CADASTROS,
    "reembolso_admin_editar": SO_FINANCEIRO,
    "reembolso_pdf": (302, 403, 200, 200, 200),
    "item_anexo": (302, 403, 200, 200, 200),
    "reembolso_anexos_json": (302, 403, 200, 200, 200),
    "reembolso_enviado": (302, 404, 200, 404, 404),
    "reembolso_detalhe_json": (302, 403, 200, 403, 403),
    "reembolso_detalhe_gestor_json": (302, 403, 200, 200, 200),
}
# Só recebem envio de formulário, ou têm teste próprio.
FORA = {
    "logout",
    "ler_nota",
    "meus_dados_baixar",
    "pedir_exclusao",
    "cancelar_exclusao",
    "cadastro_dados",
    "redefinir_senha",
    "dashboard_export_pptx",
    "dashboard_export_excel",
    "dashboard_contador",
    "dashboard_relatorio",
    "reembolso_decidir_lote",
    "reembolso_decidir",
    "reembolso_marcar_pago",
    "reembolso_enviar_docusign",
    "reembolso_reenviar_docusign",
    "reembolso_assinar",
    "reembolso_programar_pagamento",
    "reembolso_concluir",
    "reembolso_admin_excluir",
    "gestores_adicionar",
    "gestores_decidir",
    "convidar",
    "convite",
}


class RotasPorPapelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.sol = self.solicitacao()
        self.item = self.sol.itens.get()
        self.item.anexo.save("r.pdf", ContentFile(b"%PDF-1.4"))
        # Um pedido em cada etapa, para as listas percorrerem todos os caminhos.
        agora = timezone.now()
        self.aprovada()
        self.aprovada(
            status=S.STATUS_PAGAMENTO_AGENDADO,
            data_pagamento_programada=(agora + timedelta(days=9)).date(),
        )
        self.aprovada(pago=True, aprovado_por_gestor=self.chefe)
        self.aprovada(pago=True, concluido=True, status=S.STATUS_CONCLUIDO, concluido_em=agora)
        self.solicitacao(status=S.STATUS_RASCUNHO)
        self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        programa = Programa.objects.create(nome="Área")
        codigo = CentroCusto.objects.create(PROGRAMA="Área", CODIGO="1", DESCRICAO="Teste")
        self.ids = {
            "gestao_cadastro_editar": self.dono.pk,
            "gestao_tipo_despesa_editar": TipoDespesa.objects.first().pk,
            "gestao_codigo_orcamento_editar": codigo.pk,
            "gestao_programa_editar": programa.pk,
            "item_anexo": self.item.pk,
        }

    def url(self, nome):
        parametros = next(
            p for p in get_resolver("intra.urls").reverse_dict.getlist(nome)
        )[0][0][1]
        return reverse(
            f"intra:{nome}", args=[self.ids.get(nome, self.sol.pk)] if parametros else []
        )

    def test_nenhuma_rota_ficou_de_fora(self):
        nomes = {n for n in get_resolver("intra.urls").reverse_dict if isinstance(n, str)}
        self.assertEqual(nomes, set(ROTAS) | FORA)

    def test_respostas(self):
        obtido = {}
        for i, user in enumerate(
            (None, self.colega, self.dono, self.chefe, self.financeiro)
        ):
            self.client.logout()
            if user:
                self.entrar(user)
            for nome in ROTAS:
                obtido.setdefault(nome, []).append(
                    self.client.get(self.url(nome)).status_code
                )
        self.assertEqual({n: tuple(r) for n, r in obtido.items()}, ROTAS)
