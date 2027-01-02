"""Nota no CNPJ da empresa ou no CPF da pessoa: a empresa escolhe, a tela avisa e nada é bloqueado."""
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from openpyxl import load_workbook

from intra import detalhe, empresa, privacidade, situacao
from intra.models import Configuracao, ItemReembolso, MudancaRegra, PerfilSolicitante

from . import test_valores
from .base import PDF, S
from .test_nota import NFSE_NACIONAL, nfe

CNPJ, FILIAL, OUTRO = "11.444.777/0001-61", "11444777000242", "99888777000100"
CPF, OUTRO_CPF = "52998224725", "11144477735"
LIGADA = override_settings(PERSONALIZACAO_ATIVA=True)


def para(documento):
    campo = "CPF" if len(documento) == 11 else "CNPJ"
    return nfe(dest=f"<dest><{campo}>{documento}</{campo}><xNome>X</xNome></dest>" if documento else "<dest/>")


class ComRegra(test_valores.ValoresTest):
    def setUp(self):
        super().setUp()
        PerfilSolicitante.objects.filter(user=self.dono).update(cpf_pix=CPF)
        PerfilSolicitante.objects.filter(user=self.colega).update(cpf_pix="000")  # cadastro antigo, sem CPF de verdade
        self.config = Configuracao.objects.create(nome="Acme", nota_aceita="EMPRESA", cnpj=CNPJ)

    def regra(self, nota_aceita):
        Configuracao.objects.update(nota_aceita=nota_aceita)

    def pedir(self, conteudo, nome="n.xml", user=None, **campos):
        antes = set(S.objects.values_list("pk", flat=True))
        if user == self.colega:
            campos = {"pix_cpf": CNPJ, **campos}  # recebe pela firma: nenhum CPF para comparar
        self.enviar(self.item(0, anexo=SimpleUploadedFile(nome, conteudo)), user=user, **campos)
        return S.objects.exclude(pk__in=antes).get()

    def gravado(self, *args, **campos):
        return self.pedir(*args, **campos).itens.get().nota_de

    def para_quem_decide(self, sol):
        dados = self.entrar(self.chefe).get(reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])).json()
        return dados["itens"][0]["nota_de"]

    def na_tela(self, conteudo, user=None, **campos):
        dados = {"anexo": SimpleUploadedFile("n.xml", conteudo), **campos}
        return self.entrar(user or self.dono).post(reverse("intra:ler_nota"), dados).json()["nota_de"]


for _nome in [n for n in dir(test_valores.ValoresTest) if n.startswith("test_")]:
    setattr(ComRegra, _nome, None)


@LIGADA
class DeQuemTest(ComRegra):
    def test_xml(self):
        for documento, esperado in (
            (CNPJ, "EMPRESA"), (FILIAL, "EMPRESA"), (CPF, "PESSOA"), (OUTRO, "OUTRO"), (OUTRO_CPF, "OUTRO"), ("", "SEM"),
        ):
            with self.subTest(documento):
                self.assertEqual(self.gravado(para(documento.translate({46: None, 47: None, 45: None}))), esperado)

    def test_cnpj_que_so_comeca_igual_nao_e_da_empresa(self):
        self.assertEqual(self.gravado(para("11444777000199")), "OUTRO")  # os dígitos não conferem

    def test_nfse_para_uma_pessoa(self):
        self.assertEqual(self.gravado(NFSE_NACIONAL), "PESSOA")

    def test_cnpj_corrigido_cala_o_que_foi_conferido_com_o_outro(self):
        Configuracao.objects.update(cnpj="11.222.333/0001-81")
        sol = self.pedir(para("11444777000161"))
        self.assertEqual(sol.itens.get().nota_de, "OUTRO")
        self.assertTrue(self.para_quem_decide(sol))
        ConfiguracoesTest.salvar(self, nota_aceita="EMPRESA", cnpj="11.222.333/0001-81", nome="So o nome")
        self.assertTrue(self.para_quem_decide(sol))
        ConfiguracoesTest.salvar(self, nota_aceita="EMPRESA", cnpj=CNPJ)
        self.assertEqual(self.para_quem_decide(sol), "")

    def test_a_regra_muda_enquanto_a_pessoa_envia(self):
        """O envio já tinha lido a regra antiga: o que ele conclui não vale para a nova."""
        antiga = empresa.atual()
        ConfiguracoesTest.salvar(self, nota_aceita="PESSOA", cnpj=CNPJ)
        with patch.object(empresa, "atual", return_value=antiga):
            sol = self.pedir(para(CPF))
            self.assertTrue(self.para_quem_decide(sol))
        self.assertEqual(self.para_quem_decide(sol), "")

    def test_cpf_do_pedido_corrigido(self):
        pix = {"forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B"}
        for regra, fica in (("PESSOA", ""), ("AMBOS", ""), ("EMPRESA", "OUTRO")):
            self.regra(regra)
            sol = self.pedir(para(OUTRO_CPF), acao="rascunho", pix_cpf=CPF, **pix)
            self.assertEqual(sol.itens.get().nota_de, "OUTRO")
            self.enviar(self.item(0, anexo=None), editar_id=sol.pk, acao="rascunho", pix_cpf=CPF, **pix)
            self.assertEqual(sol.itens.get().nota_de, "OUTRO", regra)
            self.enviar(self.item(0, anexo=None), editar_id=sol.pk, pix_cpf=OUTRO_CPF, **pix)
            self.assertEqual(sol.itens.get().nota_de, fica, regra)
        self.regra("AMBOS")
        sol = self.pedir(para("11444777000161"), acao="rascunho", pix_cpf=CPF, **pix)
        self.enviar(self.item(0, anexo=None), editar_id=sol.pk, pix_cpf=OUTRO_CPF, **pix)
        self.assertEqual(sol.itens.get().nota_de, "EMPRESA")
        self.regra("PESSOA")
        sol = self.pedir(para("11444777000161"), acao="rascunho", pix_cpf=OUTRO_CPF, **pix)
        self.enviar(self.item(0, anexo=None), editar_id=sol.pk, acao="rascunho", pix_cpf=OUTRO_CPF, **pix)
        self.assertEqual(sol.itens.get().nota_de, "EMPRESA")
        self.enviar(self.item(0, anexo=None), editar_id=sol.pk, pix_cpf=CPF, **pix)
        self.assertEqual(sol.itens.get().nota_de, "")

    def test_em_modificar_conta_o_cadastro_do_dono_e_nao_o_do_financeiro(self):
        self.regra("PESSOA")
        PerfilSolicitante.objects.update_or_create(user=self.financeiro, defaults={"cpf_pix": OUTRO_CPF})

        def antigo(documento):
            sol = self.pedir(para(documento))
            S.objects.filter(pk=sol.pk).update(pix_cpf=None)
            return sol

        def modificar(sol, **campos):
            dados = {
                **self.item(0, **campos.pop("item")), "versao": situacao.versao(sol.pk), "centro_custo": sol.centro_custo,
                "nome_gestor": sol.nome_gestor, "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B", **campos,
            }
            self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_editar", args=[sol.pk]), dados)
            sol.refresh_from_db()
            self.assertEqual((sol.pix_chave, sol.pix_cpf), ("x", campos.get("pix_cpf")))  # foi mesmo gravado
            return sol.itens.get().nota_de

        for documento, esperado in ((CPF, "PESSOA"), (OUTRO_CPF, "OUTRO")):
            for campos in ({}, {"pix_cpf": "529.982.247-25"}):
                with self.subTest(documento=documento, **campos):
                    sol = antigo(documento)
                    self.assertEqual(sol.itens.get().nota_de, esperado)
                    self.assertEqual(modificar(sol, item={"anexo": None}, **campos), esperado)
            trocado = SimpleUploadedFile("t.xml", para(documento))
            with self.subTest(documento=documento, trocado=True):
                self.assertEqual(modificar(antigo(OUTRO), item={"anexo": trocado}), esperado)

    def test_o_mesmo_cpf_em_outro_campo_mantem_o_aviso(self):
        self.regra("PESSOA")
        pix = {"forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B"}
        transferencia = {
            "forma_pagamento": "TRANSFERENCIA", "transf_banco": "Banco do Brasil", "transf_agencia": "1", "transf_conta": "2",
        }
        so_numeros = "".join(c for c in CPF if c.isdigit())
        for depois in ({**pix, "pix_cpf": so_numeros}, {**transferencia, "transf_cpf": CPF}):
            with self.subTest(depois):
                sol = self.pedir(para(OUTRO), acao="rascunho", pix_cpf=CPF, **pix)
                self.enviar(self.item(0, anexo=None), editar_id=sol.pk, acao="rascunho", **depois)
                self.assertEqual(sol.itens.get().nota_de, "OUTRO")

    def test_trocar_a_regra_cala_o_que_foi_conferido(self):
        sol = self.pedir(para(OUTRO))
        self.assertTrue(self.para_quem_decide(sol))
        ConfiguracoesTest.salvar(self, nota_aceita="AMBOS", cnpj=CNPJ)
        self.assertEqual(self.para_quem_decide(sol), "")

    def test_sem_o_cpf_de_quem_pede_nao_se_acusa(self):
        for regra in ("PESSOA", "AMBOS"):
            self.regra(regra)
            for documento, esperado in ((OUTRO_CPF, ""), ("", ""), (OUTRO, "OUTRO"), ("11444777000161", "EMPRESA")):
                with self.subTest((regra, documento)):
                    self.assertEqual(self.gravado(para(documento), user=self.colega), esperado)

    def test_onde_so_vale_o_cnpj_o_cpf_de_quem_pede_nao_faz_falta(self):
        for documento, esperado in ((OUTRO_CPF, "OUTRO"), ("", "SEM"), (OUTRO, "OUTRO"), ("11444777000161", "EMPRESA")):
            with self.subTest(documento):
                self.assertEqual(self.gravado(para(documento), user=self.colega), esperado)
        self.assertEqual(self.na_tela(para(OUTRO_CPF), user=self.colega), "A nota não está no CNPJ da empresa.")

    def test_o_cpf_muda_com_a_conferencia_desligada(self):
        pix = {"forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B"}
        self.regra("PESSOA")
        sol = self.pedir(para(OUTRO_CPF), acao="rascunho", pix_cpf=CPF, **pix)
        with override_settings(PERSONALIZACAO_ATIVA=False):
            self.enviar(self.item(0, anexo=None), editar_id=sol.pk, pix_cpf=OUTRO_CPF, **pix)
        self.assertEqual(sol.itens.get().nota_de, "")

    def test_sai_em_meus_dados(self):
        self.pedir(para(OUTRO))
        livro = load_workbook(BytesIO(ZipFile(privacidade.copia(self.dono)).read("meus-dados.xlsx")))
        linha = dict(zip(*([celula.value for celula in linha] for linha in livro["Despesas"].iter_rows())))
        self.assertEqual(linha["Nota em nome de"], "Não está no CNPJ da empresa")
        self.assertContains(self.entrar(self.dono).get(reverse("intra:privacidade")), "não segue a regra da empresa")

    def test_o_cpf_do_pedido_tambem_vale(self):
        campos = {"forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B", "pix_cpf": OUTRO_CPF}
        self.assertEqual(self.gravado(para(OUTRO_CPF), user=self.colega, **campos), "PESSOA")

    def test_foto_e_regra_desligada_nao_dizem_nada(self):
        self.assertEqual(self.gravado(PDF, "n.pdf"), "")
        self.regra("")
        self.assertEqual(self.gravado(para(OUTRO)), "")

    def test_salvar_de_novo_mantem_a_conclusao(self):
        sol = self.pedir(para(OUTRO), acao="rascunho")
        self.enviar(self.item(0, anexo=None), editar_id=sol.pk, acao="rascunho")
        self.assertEqual(sol.itens.get().nota_de, "OUTRO")

    def test_o_cpf_da_nota_nao_e_guardado(self):
        item = self.pedir(para(OUTRO_CPF)).itens.get()
        self.assertNotIn(OUTRO_CPF, str({c.name: getattr(item, c.name) for c in ItemReembolso._meta.fields}))


@LIGADA
class AvisoTest(ComRegra):
    def test_cada_regra(self):
        avisa = {
            "": set(), "EMPRESA": {"PESSOA", "OUTRO", "SEM"}, "PESSOA": {"EMPRESA", "OUTRO", "SEM"}, "AMBOS": {"OUTRO", "SEM"},
        }
        for regra, quais in avisa.items():
            self.regra(regra)
            achados = {de for de in ("", "EMPRESA", "PESSOA", "OUTRO", "SEM") if empresa.aviso_da_nota(de, empresa.regra_da_nota(empresa.atual()), empresa.atual())}
            self.assertEqual(achados, quais, regra)

    def test_o_que_ficou_guardado_em_palavras(self):
        """Na regra do CNPJ, o CPF do pedido pode mudar sem nova conferência: não se fala dele."""
        esperado = {
            "EMPRESA:1": ["", "CNPJ da empresa", "Não está no CNPJ da empresa", "Não está no CNPJ da empresa"],
            "PESSOA:": ["", "Não está no CPF do pedido ou do cadastro", "CPF do pedido ou do cadastro",
                        "Não está no CPF do pedido ou do cadastro"],
            "AMBOS:1": ["", "CNPJ da empresa", "CPF do pedido ou do cadastro",
                        "Não está no CNPJ da empresa nem no CPF do pedido ou do cadastro"],
            "": [""] * 4,
        }
        for regra, textos in esperado.items():
            with self.subTest(regra):
                self.assertEqual([empresa.conclusao(de, regra) for de in ("", "EMPRESA", "PESSOA", "OUTRO")], textos)
                self.assertEqual(empresa.conclusao("SEM", regra), "Não achado na nota" if regra else "")

    def test_a_configuracao_e_lida_uma_vez_so(self):
        self.enviar(*(self.item(n, anexo=SimpleUploadedFile("n.xml", para(OUTRO))) for n in range(5)))
        with patch.object(empresa, "atual", wraps=empresa.atual) as atual:
            itens = detalhe.para_quem_decide(S.objects.get(), self.chefe, False)["itens"]
        self.assertEqual({item["nota_de"] for item in itens}, {"A nota não está no CNPJ da empresa."})
        self.assertEqual(atual.call_count, 1)

    def test_quem_decide_ve_e_o_pedido_segue(self):
        sol = self.pedir(para(CPF))
        dados = self.entrar(self.chefe).get(reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])).json()
        self.assertEqual(dados["itens"][0]["nota_de"], "A nota não está no CNPJ da empresa.")
        self.assertEqual(sol.status, S.STATUS_PENDENTE)

    def test_quem_pede_ve_antes_de_enviar(self):
        self.assertEqual(self.na_tela(para("11444777000161")), "")
        self.assertEqual(self.na_tela(para(OUTRO)), "A nota não está no CNPJ da empresa.")
        self.assertEqual(self.na_tela(para("")), "O sistema não achou na nota o CNPJ da empresa.")

    def test_nao_diz_que_a_nota_e_de_outra_pessoa(self):
        """O CPF informado é o de quem recebe, que pode ser o do cônjuge."""
        self.regra("PESSOA")
        self.assertEqual(self.na_tela(para(OUTRO_CPF)), "A nota não está no CPF informado por quem pede.")
        self.regra("AMBOS")
        self.assertEqual(self.na_tela(para(OUTRO)), "A nota não está no CNPJ da empresa nem no CPF informado por quem pede.")
        self.assertEqual(
            self.na_tela(para("")), "O sistema não achou na nota o CNPJ da empresa nem o CPF informado por quem pede.")

    def test_a_tela_usa_o_cpf_do_pedido(self):
        self.regra("PESSOA")
        self.assertEqual(self.na_tela(para(OUTRO_CPF), cpf=["", "111.444.777-35"]), "")
        self.assertTrue(self.na_tela(para(CPF), cpf=OUTRO_CPF))  # é o do pedido que vale, e não o do cadastro
        self.assertEqual(self.na_tela(para(CPF), cpf=""), "")
        self.assertTrue(self.na_tela(para(OUTRO_CPF), cpf=["9" * 5000, "x"]))

    def test_o_numero_do_pedido_de_outro_nao_muda_a_resposta(self):
        sol = self.pedir(para(CPF))
        PerfilSolicitante.objects.filter(user=self.colega).update(cpf_pix=OUTRO_CPF)
        self.assertEqual(
            {self.na_tela(para(OUTRO), user=self.colega, pedido=pedido) for pedido in (sol.pk, 999999)},
            {"A nota não está no CNPJ da empresa."})

    def test_em_modificar_a_nota_nao_e_do_financeiro(self):
        sol = self.pedir(para(CPF))
        self.assertEqual(self.na_tela(para(OUTRO), user=self.financeiro, pedido=sol.pk), "")

    def test_a_tela_diz_como_pedir_a_nota(self):
        def tela():
            return self.entrar(self.dono).get(reverse("intra:reembolso"))
        self.assertContains(tela(), f"Peça a nota no CNPJ da empresa: {CNPJ}.")
        self.regra("PESSOA")
        self.assertContains(tela(), "Peça a nota no seu CPF.")
        self.regra("AMBOS")
        self.assertContains(tela(), f"Peça a nota no CNPJ da empresa ({CNPJ}) ou no seu CPF.")
        self.regra("")
        self.assertNotContains(tela(), "Peça a nota")
        self.regra("EMPRESA")
        sol = self.pedir(para(CPF))
        edicao = self.entrar(self.financeiro).get(reverse("intra:reembolso_admin_editar", args=[sol.pk]))
        self.assertNotContains(edicao, "Peça a nota")


class DesligadaTest(ComRegra):
    def test_sem_a_personalizacao_nada_aparece(self):
        sol = self.pedir(para(OUTRO))
        self.assertEqual(sol.itens.get().nota_de, "")
        ItemReembolso.objects.update(nota_de="OUTRO", nota_regra=empresa.regra_da_nota(self.config))
        dados = self.entrar(self.chefe).get(reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])).json()
        self.assertEqual(dados["itens"][0]["nota_de"], "")
        self.assertNotContains(self.entrar(self.dono).get(reverse("intra:reembolso")), "Peça a nota")


@LIGADA
class ConfiguracoesTest(ComRegra):
    def salvar(self, **campos):
        dados = {
            "versao": empresa.versao(empresa.atual()), "nome": "Acme", "cor": "#2c3e50", "cidade": "Recife",
            "financeiro_aprova_proprio": "on", "valor_km": "1.10", **campos,
        }
        return self.entrar(self.financeiro).post(reverse("intra:configuracao"), dados)

    def atual(self):
        return Configuracao.objects.values_list("nota_aceita", "cnpj").get()

    def test_troca_e_registra(self):
        self.salvar(nota_aceita="AMBOS", cnpj="11222333000181")
        self.assertEqual(self.atual(), ("AMBOS", "11.222.333/0001-81"))
        registros = set(MudancaRegra.objects.values_list("descricao", flat=True))
        self.assertLessEqual({
            "Nota em nome de: Só no CNPJ da empresa → No CNPJ da empresa ou no CPF de quem pede",
            f"CNPJ da empresa: {CNPJ} → 11.222.333/0001-81",
        }, registros)

    def test_recusa(self):
        for campos in (
            {"nota_aceita": "EMPRESA", "cnpj": ""}, {"nota_aceita": "AMBOS", "cnpj": " "}, {"nota_aceita": "X", "cnpj": CNPJ},
            {"nota_aceita": "EMPRESA", "cnpj": "11.444.777/0001-62"}, {"nota_aceita": "PESSOA", "cnpj": CPF},
            {"nota_aceita": "EMPRESA", "cnpj": "9" * 5000},
        ):
            with self.subTest(str(campos)[:60]):
                self.assertEqual(self.salvar(**campos).status_code, 200)
                self.assertEqual(self.atual(), ("EMPRESA", CNPJ))

    def test_no_cpf_o_cnpj_e_opcional(self):
        self.salvar(nota_aceita="PESSOA", cnpj="")
        self.assertEqual(self.atual(), ("PESSOA", ""))
        self.assertEqual(self.gravado(para(OUTRO)), "OUTRO")

    def test_a_tela_aberta_antes_da_atualizacao_nao_apaga_a_regra(self):
        self.salvar(valor_km="2.00")
        self.assertEqual(self.atual(), ("EMPRESA", CNPJ))
