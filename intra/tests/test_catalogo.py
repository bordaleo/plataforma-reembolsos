"""Ativar, inativar e excluir na tela de despesas."""
from intra.models import CentroCusto, Programa, TipoDespesa

from .base import BaseReembolso

URL = "/gestao-despesas/"


class CatalogoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.programa = Programa.objects.create(nome="Projeto Z", ordem=99)
        self.tipo = TipoDespesa.objects.create(codigo="TIPO_Z", nome="Tipo Z", ordem=99)
        self.codigo = CentroCusto.objects.create(PROGRAMA="Projeto Z", CODIGO="9.9", DESCRICAO="Z")
        self.alvos = {"tipo": self.tipo, "codigo": self.codigo, "programa": self.programa}

    def pedir(self, acao, alvo, user=None):
        self.entrar(user or self.financeiro)
        dados = {"acao": f"{acao}_{alvo}", f"{alvo}_id": self.alvos[alvo].pk} if alvo else {"acao": acao}
        resposta = self.client.post(URL, dados, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def existe(self, alvo):
        return type(self.alvos[alvo]).objects.filter(pk=self.alvos[alvo].pk).exists()

    def test_inativa_e_ativa(self):
        for alvo, registro in self.alvos.items():
            for ativo, texto in ((False, "inativado."), (True, " ativado.")):
                self.assertIn(texto, self.pedir("toggle", alvo))
                registro.refresh_from_db()
                self.assertEqual(registro.ativo, ativo)

    def test_exclui_o_que_nunca_foi_usado(self):
        self.assertIn("já possui códigos", self.pedir("excluir", "programa"))
        self.assertTrue(self.existe("programa"))
        for alvo in ("codigo", "tipo", "programa"):
            self.assertIn("excluído.", self.pedir("excluir", alvo))
            self.assertFalse(self.existe(alvo))

    def test_nao_exclui_o_que_ja_foi_usado(self):
        sol = self.solicitacao(centro_custo="Projeto Z")
        sol.itens.update(tipo_despesa="TIPO_Z", cod_despesa="9.9")
        for alvo in self.alvos:
            self.assertIn("não pode ser excluído", self.pedir("excluir", alvo))
            self.assertTrue(self.existe(alvo))

    def test_so_o_financeiro_e_so_acoes_conhecidas(self):
        self.pedir("excluir", "tipo", self.chefe)
        self.assertTrue(self.existe("tipo"))
        self.assertIn("Ação inválida", self.pedir("apagar_tudo", None))
