from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from pypdf import PdfWriter

from intra import situacao
from intra.models import (
    ItemReembolso,
    PerfilSolicitante,
    RegraUsuario,
    SolicitacaoReembolso,
)

User = get_user_model()
S = SolicitacaoReembolso
SENHA = "senha-de-teste-9"


def pdf(paginas=1, senha=""):
    """Um PDF que abre, para servir de comprovante."""
    escritor, saida = PdfWriter(), BytesIO()
    for _ in range(paginas):
        escritor.add_blank_page(100, 100)
    if senha:
        escritor.encrypt(senha)
    escritor.write(saida)
    return saida.getvalue()


PDF = pdf()


def fechar(resposta):
    """Fecha a resposta no meio, sem fechar com ela a conexão do teste com o banco, como no fim de uma página."""
    with patch.object(connection, "close_if_unusable_or_obsolete"):
        resposta.close()


class BaseReembolso(TestCase):
    """Uma pessoa de cada papel e uma solicitação do Dono indicada à Chefe."""

    def setUp(self):
        cache.clear()
        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", RegraUsuario.ROLE_GESTOR)
        self.outro_gestor = self.pessoa("outro", RegraUsuario.ROLE_GESTOR)
        self.colega = self.pessoa("colega")
        self.financeiro = self.pessoa(
            "financeiro", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        )

    def pessoa(self, nome, papel=None):
        user = User.objects.create_user(nome, f"{nome}@example.test", SENHA)
        PerfilSolicitante.objects.create(
            user=user,
            nome_solicitante=nome.title(),
            forma_pagamento="PIX",
            chave_pix="chave",
            banco_pix="Banco",
            cpf_pix="000",
        )
        if papel:
            RegraUsuario.objects.create(user=user, role=papel)
        return user

    def solicitacao(self, **campos):
        dados = {
            "user": self.dono,
            "cod_despesa": "1",
            "valor_total": 10,
            "forma_pagamento": "PIX",
            "pix_chave": "PIX-SECRETA",
            "nome_gestor": self.chefe.email,
        }
        dados.update(campos)
        sol = S.objects.create(**dados)
        ItemReembolso.objects.create(
            solicitacao=sol, tipo_despesa="X", descricao="recibo", valor=10
        )
        return sol

    def aprovada(self, **campos):
        dados = {
            "status_gestor": S.STATUS_APROVADO,
            "status_gestor_admin": S.STATUS_APROVADO,
            "status": S.STATUS_AGUARDANDO_PAGAMENTO,
        }
        dados.update(campos)
        return self.solicitacao(**dados)

    def versoes(self, *pedidos):
        """O que a lista aberta agora manda ao decidir."""
        return ",".join(f"{p.pk}:{situacao.versao(p.pk)}" for p in pedidos)

    def entrar(self, user):
        self.client.force_login(user)
        return self.client
