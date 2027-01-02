"""Limite por tipo de despesa: o financeiro escolhe, a tela avisa e o servidor recusa."""
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from intra import situacao
from intra.models import ItemReembolso, MudancaRegra, TipoDespesa
from intra.pessoas import CONTA_PARADA

from . import test_valores
from .base import S


class ComLimite(test_valores.ValoresTest):
    def setUp(self):
        super().setUp()
        self.tipo = TipoDespesa.objects.update_or_create(
            codigo="REFEICAO", defaults={"nome": "Refeição", "limite": Decimal("80.00")}
        )[0]

    def limitar(self, codigo, limite):
        TipoDespesa.objects.filter(codigo=codigo).update(limite=limite)

    def recusados(self, resposta):
        return [str(m) for m in resposta.context["messages"] if "por despesa" in str(m)]


# Só as ferramentas de ValoresTest: os testes dela já rodam no arquivo dela.
for _nome in [n for n in dir(test_valores.ValoresTest) if n.startswith("test_")]:
    setattr(ComLimite, _nome, None)


class NoEnvioTest(ComLimite):
    def test_o_limite_exato_passa_e_um_centavo_a_mais_nao(self):
        self.assertRecusa("Item 1: Refeição aceita até R$ 80,00 por despesa.", self.item(0, valor="80,01"))
        self.enviar(self.item(0, valor="80,00"))
        self.assertEqual(S.objects.get().valor_total, 80)

    def test_vale_para_cada_despesa_e_nao_para_a_soma(self):
        self.enviar(self.item(0, valor="80,00"), self.item(1, valor="80,00"))
        self.assertEqual(S.objects.get().valor_total, 160)

    def test_diz_cada_uma_na_ordem_da_tela(self):
        resposta = self.enviar(self.item(0, valor="81,00"), self.item(1), self.item(2, valor="90,00"))
        self.assertEqual([texto[:7] for texto in self.recusados(resposta)], ["Item 1:", "Item 3:"])

    def test_no_km_vale_o_valor_calculado(self):
        self.limitar("DESLOCAMENTO", "100.00")
        self.assertRecusa("Item 1: Carro aceita até R$ 100,00 por despesa.", self.carro(km="100", valor="1,00"))
        self.enviar(self.carro(km="90", valor="999,00"))
        self.assertEqual(S.objects.get().valor_total, 99)

    def test_sem_limite_nada_muda(self):
        self.limitar("REFEICAO", None)
        self.enviar(self.item(0, valor="5.000,00"))
        self.assertEqual(S.objects.get().valor_total, 5000)

    def test_tipo_inativo_e_letra_minuscula_tambem_tem_limite(self):
        TipoDespesa.objects.filter(pk=self.tipo.pk).update(ativo=False)
        for codigo in ("REFEICAO", "refeicao"):
            with self.subTest(codigo):
                self.assertEqual(len(self.recusados(self.enviar(self.item(0, tipo_despesa=codigo, valor="81,00")))), 1)
        self.assertFalse(S.objects.exists())

    def test_so_tipo_do_catalogo(self):
        for codigo in ("Refeição", "INVENTADO", "9" * 30):
            with self.subTest(codigo):
                self.assertRecusa(
                    "Item 2: este tipo de despesa não está no catálogo. Escolha outro.", self.item(0), self.item(1, tipo_despesa=codigo)
                )
        self.enviar(self.item(0, tipo_despesa="INVENTADO"), acao="rascunho")
        sol = S.objects.get()
        resposta = self.enviar(self.item(0, tipo_despesa="INVENTADO"), editar_id=sol.pk)
        self.assertContains(resposta, "não está no catálogo")
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_RASCUNHO)

    def test_pedido_ja_enviado_mantem_o_tipo_que_saiu_do_catalogo(self):
        sol = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO, valor_total=10)
        sol.itens.update(tipo_despesa="ANTIGO")
        self.assertContains(self.enviar(self.item(0, tipo_despesa="OUTRO"), editar_id=sol.pk), "não está no catálogo")
        self.assertEqual(self.enviar(self.item(0, tipo_despesa="ANTIGO"), editar_id=sol.pk).status_code, 302)
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_PENDENTE)

    def test_rascunho_guarda_e_o_envio_dele_confere(self):
        self.enviar(self.item(0, valor="120,00"), acao="rascunho")
        sol = S.objects.get()
        self.assertEqual(sol.valor_total, 120)
        self.assertEqual(len(self.recusados(self.enviar(self.item(0, valor="120,00"), editar_id=sol.pk))), 1)
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_RASCUNHO)

    def test_reenvio_segue_o_limite_de_hoje(self):
        sol = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO, valor_total=120)
        sol.itens.update(tipo_despesa="REFEICAO", valor=120)
        self.assertEqual(len(self.recusados(self.enviar(self.item(0, valor="120,00"), editar_id=sol.pk))), 1)

    def test_a_tela_recebe_o_limite_em_centavos(self):
        tela = self.entrar(self.dono).get(reverse("intra:reembolso")).context["tela"]
        self.assertEqual(tela["tiposDespesaFlags"]["REFEICAO"]["limite"], 8000)
        self.assertIsNone(tela["tiposDespesaFlags"]["DESLOCAMENTO"]["limite"])


class NaEdicaoTest(ComLimite):
    """O pedido foi enviado antes do limite, com uma despesa acima dele."""

    def setUp(self):
        super().setUp()
        self.sol = self.aprovada(valor_total=120)
        self.sol.itens.update(tipo_despesa="REFEICAO", descricao="item 0", valor=120)

    def editar(self, *itens):
        dados = {
            "versao": situacao.versao(self.sol.pk), "centro_custo": "Comercial", "nome_gestor": self.chefe.email,
            "forma_pagamento": "PIX", "pix_chave": "PIX-SECRETA",
        }
        for item in itens:
            dados.update(item)
        resposta = self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_editar", args=[self.sol.pk]), dados)
        return self.recusados(resposta) if resposta.context else []

    def valores(self):
        return sorted(ItemReembolso.objects.filter(solicitacao=self.sol).values_list("valor", flat=True))

    def test_a_que_ja_estava_acima_fica_ou_diminui(self):
        for valor in ("120,00", "100,00"):
            with self.subTest(valor):
                self.assertEqual(self.editar(self.item(0, valor=valor)), [])
                self.assertEqual(self.valores(), [Decimal(valor.replace(",", "."))])

    def test_modificar_mantem_o_tipo_que_saiu_do_catalogo(self):
        self.sol.itens.update(tipo_despesa="ANTIGO")
        self.assertEqual(self.editar(self.item(0, tipo_despesa="ANTIGO", valor="110,00")), [])
        self.assertEqual(self.valores(), [110])
        self.editar(self.item(0, tipo_despesa="INVENTADO", valor="100,00"))
        self.assertEqual(self.valores(), [110])

    def test_nao_aumenta_nem_ganha_outra_acima(self):
        self.assertEqual(len(self.editar(self.item(0, valor="121,00"))), 1)
        self.assertEqual(
            self.editar(self.item(0, valor="120,00"), self.item(1, valor="90,00")),
            ["Item 2: Refeição aceita até R$ 80,00 por despesa."],
        )
        self.assertEqual(self.valores(), [120])

    def test_a_de_outro_tipo_nao_abre_vaga(self):
        self.sol.itens.update(tipo_despesa="PEDAGIO")
        self.assertEqual(len(self.editar(self.item(0, valor="120,00"))), 1)


class TiposQueSoDiferemNasMaiusculasTest(ComLimite):
    """Cada despesa segue o limite do tipo com o código exato dela."""

    def limites(self, maiusculo, minusculo):
        self.limitar("REFEICAO", maiusculo)
        TipoDespesa.objects.update_or_create(codigo="refeicao", defaults={"nome": "Lanche", "limite": minusculo})

    def test_no_envio(self):
        for acima, abaixo in ((100, None), (100, 500)):
            for codigo, outro, nome in (("REFEICAO", "refeicao", "Refeição"), ("refeicao", "REFEICAO", "Lanche")):
                with self.subTest(codigo, abaixo=abaixo):
                    self.limites(*((acima, abaixo) if codigo == "REFEICAO" else (abaixo, acima)))
                    self.assertRecusa(
                        f"Item 2: {nome} aceita até R$ 100,00 por despesa.",
                        self.item(0, tipo_despesa=outro, valor="300,00"), self.item(1, tipo_despesa=codigo, valor="300,00"),
                    )

    def test_na_edicao_a_antiga_de_um_nao_abre_vaga_no_outro(self):
        for maiusculo, minusculo, antigo, novo in ((100, None, "refeicao", "REFEICAO"), (500, 100, "REFEICAO", "refeicao")):
            with self.subTest(maiusculo):
                self.limites(maiusculo, minusculo)
                sol = self.aprovada(valor_total=300)
                sol.itens.update(tipo_despesa=antigo, descricao="item 0", valor=300)
                url = reverse("intra:reembolso_admin_editar", args=[sol.pk])
                resposta = self.enviar(self.item(0, tipo_despesa=novo, valor="300,00"), user=self.financeiro, url=url, editar_id=sol.pk)
                self.assertEqual(len(self.recusados(resposta)), 1)
                self.assertEqual(sol.itens.get().tipo_despesa, antigo)


class NoCatalogoTest(ComLimite):
    def salvar(self, user=None, tipo=None, **campos):
        self.entrar(user or self.financeiro)
        url = reverse("intra:gestao_tipo_despesa_editar", args=[tipo or self.tipo.pk]) if tipo != 0 else reverse(
            "intra:gestao_tipo_despesa_novo")
        dados = {"nome": "Refeição", "ordem": "1", "ativo": "on", **campos}
        return self.client.post(url, dados)

    def limite(self):
        return TipoDespesa.objects.get(codigo="REFEICAO").limite

    def test_dois_tipos_nao_ficam_com_o_mesmo_nome(self):
        self.assertRedirects(self.salvar(tipo=0, nome="Pedágio novo"), reverse("intra:gestao_despesas"))
        antes = list(TipoDespesa.objects.order_by("pk").values())
        for nome in ("Pedágio novo", " PEDÁGIO NOVO "):
            for tipo in (0, self.tipo.pk):
                with self.subTest(nome, tipo=tipo):
                    self.assertContains(self.salvar(tipo=tipo, nome=nome), "Já existe um tipo de despesa com o nome")
        self.assertEqual(list(TipoDespesa.objects.order_by("pk").values()), antes)

    def test_dois_iguais_de_antes_continuam_editaveis(self):
        igual = TipoDespesa.objects.create(nome="Refeição", codigo="REFEICAO_2")
        self.assertRedirects(self.salvar(tipo=igual.pk, nome="refeição", limite="70"), reverse("intra:gestao_despesas"))
        self.assertRedirects(self.salvar(tipo=igual.pk, nome="Jantar"), reverse("intra:gestao_despesas"))

    def test_grava_tira_e_registra_quem_trocou(self):
        for texto, valor in (("1.234,56", Decimal("1234.56")), ("90", 90), (" ", None), ("0,01", Decimal("0.01"))):
            with self.subTest(texto):
                self.assertRedirects(self.salvar(limite=texto), reverse("intra:gestao_despesas"))
                self.assertEqual(self.limite(), valor)
        self.assertEqual(list(MudancaRegra.objects.order_by("pk").values_list("quem_nome", "descricao")), [
            ("Financeiro", "Limite de Refeição: R$ 80,00 → R$ 1.234,56"),
            ("Financeiro", "Limite de Refeição: R$ 1.234,56 → R$ 90,00"),
            ("Financeiro", "Limite de Refeição: R$ 90,00 → sem limite"),
            ("Financeiro", "Limite de Refeição: sem limite → R$ 0,01"),
        ])

    def test_salvar_o_que_a_tela_mostra_nao_muda_nada(self):
        self.limitar("REFEICAO", "1234.50")
        tela = self.entrar(self.financeiro).get(reverse("intra:gestao_tipo_despesa_editar", args=[self.tipo.pk]))
        self.salvar(limite=tela.context["limite"])
        self.assertEqual(self.limite(), Decimal("1234.50"))
        self.assertFalse(MudancaRegra.objects.exists())

    def test_recusa_o_que_nao_e_limite_e_guarda_o_digitado(self):
        for texto in ("0", "0,00", "-5", "abc", "1.234", "100000000", "9" * 5000, "NaN", "1e3"):
            with self.subTest(texto[:12]):
                resposta = self.salvar(limite=texto, nome="Outro nome")
                self.assertContains(resposta, 'value="Outro nome"')
                self.assertContains(resposta, f'value="{texto}"')
                self.assertEqual(self.limite(), 80)
        self.assertFalse(MudancaRegra.objects.exists())

    def test_duas_telas_abertas(self):
        """A primeira só troca o nome, e a segunda pôs o limite enquanto isso."""
        self.limitar("REFEICAO", None)
        self.salvar(limite="80,00", limite_visto="")
        self.salvar(nome="Almoço", limite="", limite_visto="")
        self.assertEqual((self.limite(), TipoDespesa.objects.get(pk=self.tipo.pk).nome), (80, "Almoço"))
        # Quem mexeu no limite a partir de um valor velho é avisado, e nada é gravado.
        resposta = self.salvar(nome="Outro", limite="50,00", limite_visto="")
        self.assertContains(resposta, "Agora é: R$ 80,00. Nada foi gravado")
        self.assertEqual((self.limite(), TipoDespesa.objects.get(pk=self.tipo.pk).nome), (80, "Almoço"))
        self.assertEqual((resposta.context["limite"], resposta.context["limite_visto"]), ("50,00", "80,00"))
        self.salvar(limite="50,00", limite_visto=resposta.context["limite_visto"])
        self.assertEqual(self.limite(), 50)

    def test_erro_na_tela_nao_esquece_o_limite_que_ela_mostrava(self):
        resposta = self.salvar(limite="abc", limite_visto="70,00")
        self.assertEqual((resposta.context["limite"], resposta.context["limite_visto"]), ("abc", "70,00"))
        tela = self.client.get(reverse("intra:gestao_tipo_despesa_editar", args=[self.tipo.pk]))
        self.assertEqual((tela.context["limite"], tela.context["limite_visto"]), ("80,00", "80,00"))

    def test_o_registro_da_troca_esta_no_aviso_de_privacidade(self):
        self.assertContains(self.client.get(reverse("intra:privacidade")), "como o limite de um tipo de despesa")

    def test_a_tela_aberta_antes_da_atualizacao_nao_apaga_o_limite(self):
        self.salvar(nome="Almoço")
        self.assertEqual((self.limite(), TipoDespesa.objects.get(pk=self.tipo.pk).nome), (80, "Almoço"))

    def test_tipo_novo_ja_com_limite(self):
        self.salvar(tipo=0, nome="Hotel do evento", limite="350,00")
        novo = TipoDespesa.objects.get(nome="Hotel do evento")
        self.assertEqual((novo.codigo, novo.limite), ("HOTEL_DO_EVENTO", 350))
        self.assertEqual(MudancaRegra.objects.get().descricao, "Limite de Hotel do evento: sem limite → R$ 350,00")

    def test_so_o_financeiro_troca(self):
        chefao = get_user_model().objects.create_superuser("raiz", "raiz@example.test", "x")
        for user in (self.dono, self.chefe, chefao):
            with self.subTest(user.username):
                self.salvar(user=user, limite="1,00")
                self.assertEqual(self.limite(), 80)
        self.client.logout()
        self.client.post(reverse("intra:gestao_tipo_despesa_editar", args=[self.tipo.pk]), {"nome": "x", "limite": "1"})
        self.assertEqual(self.limite(), 80)

    def test_a_conta_que_parou_no_meio_nao_grava(self):
        with patch("intra.views.catalogo.segurar", return_value=False):
            self.assertContains(self.salvar(limite="1,00"), CONTA_PARADA)
        self.assertEqual(self.limite(), 80)

    def test_aparece_na_lista(self):
        self.assertContains(self.entrar(self.financeiro).get(reverse("intra:gestao_despesas")), "R$&nbsp;80,00")
        self.assertContains(self.client.get(reverse("intra:gestao_despesas")), 'data-label="Limite">—')

    def test_no_painel_so_se_le(self):
        raiz = get_user_model().objects.create_superuser("raiz", "raiz@example.test", "x")
        url = reverse("admin:intra_tipodespesa_change", args=[self.tipo.pk])
        self.entrar(raiz).post(url, {
            "codigo": "REFEICAO", "nome": "Pelo painel", "ordem": "1", "ativo": "on", "limite": "5",
        })
        self.tipo.refresh_from_db()
        self.assertEqual((self.tipo.nome, self.tipo.limite), ("Pelo painel", 80))
