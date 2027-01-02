"""Trocar o nome de um programa, excluir um programa e enviar pedido para um centro de custo do cadastro."""
import threading
import time
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError, connection, connections, transaction
from django.test import TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from intra import carga, catalogo, situacao
from intra.catalogo import OCUPADO, travar_catalogo
from intra.models import CentroCusto, Programa, TipoDespesa
from intra.views import catalogo as telas_do_catalogo, reembolso as telas_do_pedido

from .base import PDF, S
from .test_carga import planilha
from .test_edicao_do_financeiro import ComFinanceiro
from .test_filas_e_travas import DuasConexoes

FORA = "Este centro de custo não está mais no cadastro. Escolha outro."


def avisos(resposta):
    return " ".join(str(m) for m in resposta.context["messages"])


def renomear(cliente, programa, nome):
    return cliente.post(
        reverse("intra:gestao_programa_editar", args=[programa.pk]), {"nome": nome, "ordem": "7", "ativo": "on"}, follow=True
    )


class CatalogoComPedidos(ComFinanceiro):
    def montar(self, programas, centros):
        for modelo in (S, Programa, CentroCusto):
            modelo.objects.all().delete()
        self.programas = [Programa.objects.create(nome=nome) for nome in programas]
        for nome in programas:
            CentroCusto.objects.create(PROGRAMA=nome, CODIGO="1", DESCRICAO=f"De {nome}")
        # Uma troca de nome alcança também o que já foi concluído.
        self.pedidos = [self.aprovada(centro_custo=centro, pago=True, concluido=True).pk for centro in centros]

    def estado(self):
        """Os nomes dos programas, os programas dos códigos e os centros de custo dos pedidos, na ordem da criação."""
        return (
            list(Programa.objects.order_by("pk").values_list("nome", flat=True)),
            list(CentroCusto.objects.order_by("pk").values_list("PROGRAMA", flat=True)),
            list(S.objects.order_by("pk").values_list("centro_custo", flat=True)),
        )


class RenomearTest(CatalogoComPedidos):
    def test_cada_pedido_segue_o_seu_programa(self):
        casos = (
            # programas, pedidos, qual programa muda, nome novo, pedidos depois
            (["Obras", "Obras - Norte"], ["Obras", "Obras - Norte", "Obras - Norte - x", "Obras - antigo", "Obrasil"],
             0, "Reformas", ["Reformas", "Obras - Norte", "Obras - Norte - x", "Reformas - antigo", "Obrasil"]),
            (["Obras"], ["Obras", "Obras - antigo"], 0, "Obras - Sul", ["Obras - Sul", "Obras - Sul - antigo"]),
            (["Obras - Sul"], ["Obras - Sul", "Obras - Sul - Sul"], 0, "Obras", ["Obras", "Obras - Sul"]),
            (["obras"], ["obras", "obras - x"], 0, "Obras", ["Obras", "Obras - x"]),
            (["Gestao"], ["Gestao - x"], 0, "Gestão", ["Gestão - x"]),
            (["A", "A - B", "A - B - C"], ["A", "A - z", "A - B", "A - B - z", "A - B - C", "A - B - C - z"],
             1, "M", ["A", "A - z", "M", "M - z", "A - B - C", "A - B - C - z"]),
            (["A", "A - B", "A - B - C"], ["A", "A - z", "A - B", "A - B - z", "A - B - C", "A - B - C - z"],
             0, "M", ["M", "M - z", "A - B", "A - B - z", "A - B - C", "A - B - C - z"]),
            # 50 letras exatas cabem, e o nome comprido de outro programa não conta.
            (["TI"], ["TI", "TI - " + "y" * 9], 0, "N" * 38, ["N" * 38, "N" * 38 + " - " + "y" * 9]),
            (["TI", "TI - " + "y" * 30], ["TI", "TI - " + "y" * 30], 0, "N" * 48, ["N" * 48, "TI - " + "y" * 30]),
            # Pedido que ficou sem programa: dar o nome dele a um programa o traz de volta.
            (["Comercial"], ["Comercial", "Vendas"], 0, "Vendas", ["Vendas", "Vendas"]),
        )
        for programas, centros, qual, nome, depois in casos:
            with self.subTest(programas=programas, nome=nome):
                self.montar(programas, centros)
                self.assertIn(f'Programa "{nome}" atualizado.', avisos(renomear(self.client, self.programas[qual], nome)))
                nomes = [nome if n == qual else antes for n, antes in enumerate(programas)]
                self.assertEqual(self.estado(), (nomes, nomes, depois))

    def test_voltar_o_nome_desfaz(self):
        self.montar(["Obras", "Obras - Norte"], ["Obras", "Obras - Norte", "Obras - antigo"])
        antes = self.estado()
        for nome in ("Obras - Sul", "Obras"):
            renomear(self.client, self.programas[0], nome)
        self.assertEqual(self.estado(), antes)

    def test_recusa_sem_mudar_nada(self):
        misturam = "se misturariam aos de outro programa"
        casos = (
            (["TI"], ["TI", "TI - " + "y" * 10], 0, "N" * 38, "passaria de 50 letras"),
            (["Obra", "Reforma - Norte"], ["Obra", "Obra - Norte", "Reforma - Norte"], 0, "Reforma", misturam),
            (["Obras", "Escola"], ["Obras", "Obras - Sul", "Escola"], 1, "Obras - Sul", misturam),
            (["Obras", "Escola"], ["Obras", "Escola"], 0, "escola", "Já existe o programa"),
            (["TI"], ["TI"], 0, "N" * 51, "até 50 letras"),
            (["TI"], ["TI"], 0, "", "Informe o nome"),
        )
        for programas, centros, qual, nome, motivo in casos:
            with self.subTest(programas=programas, nome=nome):
                self.montar(programas, centros)
                antes = self.estado()
                resposta = renomear(self.client, self.programas[qual], nome)
                self.assertIn(motivo, avisos(resposta))
                self.assertContains(resposta, f'value="{nome}"')  # o que a pessoa digitou continua na tela
                self.assertEqual(self.estado(), antes)

    def test_nome_que_so_esta_nos_codigos_conta_como_cadastrado(self):
        for nos_codigos, ativo, nome in (("Vendas", True, "Vendas"), ("Vendas", False, "vendas"), ("Vendas ", True, "Vendas")):
            with self.subTest(nos_codigos=nos_codigos, ativo=ativo, nome=nome):
                self.montar(["Comercial"], ["Comercial"])
                CentroCusto.objects.create(PROGRAMA=nos_codigos, CODIGO="2", DESCRICAO="d", ativo=ativo)
                antes = self.estado()
                self.assertIn("já está em uso em outro programa ou nos códigos do orçamento", avisos(renomear(self.client, self.programas[0], nome)))
                self.assertEqual(self.estado(), antes)

    def test_programa_que_so_esta_nos_codigos_fica_com_os_pedidos_dele(self):
        self.montar(["Obras"], ["Obras", "Obras - Norte", "Obras - Norte - x"])
        CentroCusto.objects.create(PROGRAMA="Obras - Norte", CODIGO="2", DESCRICAO="d")
        renomear(self.client, self.programas[0], "Reformas")
        self.assertEqual(self.estado(), (["Reformas"], ["Reformas", "Obras - Norte"], ["Reformas", "Obras - Norte", "Obras - Norte - x"]))

    def test_nome_de_outro_programa_gravado_com_espaco_e_recusado(self):
        self.montar(["Comercial", "Vendas "], [])
        antes = self.estado()
        self.assertIn("já está em uso em outro programa", avisos(renomear(self.client, self.programas[0], "Vendas")))
        self.assertEqual(self.estado(), antes)

    def test_codigo_do_proprio_programa_nao_impede_de_tirar_o_espaco_do_nome(self):
        self.montar(["Campo "], [])
        CentroCusto.objects.create(PROGRAMA="Campo", CODIGO="2", DESCRICAO="d")
        self.assertIn("atualizado", avisos(renomear(self.client, self.programas[0], "Campo")))
        self.assertEqual(self.estado()[:2], (["Campo"], ["Campo", "Campo"]))

    def test_os_pedidos_mudam_num_comando_so(self):
        self.montar(["Obras"], ["Obras", "Obras - a", "Obras - b"])
        with CaptureQueriesContext(connection) as comandos:
            renomear(self.client, self.programas[0], "Reformas")
        tabela = f'UPDATE "{S._meta.db_table}"'
        self.assertEqual(sum(c["sql"].startswith(tabela) for c in comandos), 1)

    def test_falha_ao_gravar_o_programa_desfaz_tudo(self):
        self.montar(["Obras"], ["Obras"])
        antes = self.estado()
        self.client.raise_request_exception = False
        with patch.object(Programa, "save", side_effect=RuntimeError("caiu")):
            self.assertEqual(renomear(self.client, self.programas[0], "Reformas").status_code, 500)
        self.assertEqual(self.estado(), antes)

    def test_outra_falha_do_banco_nao_vira_aviso_de_pedidos_sendo_enviados(self):
        self.montar(["Obras"], ["Obras"])
        with patch.object(telas_do_catalogo, "_renomear_programa", side_effect=OperationalError("fora do ar")):
            with self.assertRaises(OperationalError):
                renomear(self.client, self.programas[0], "Reformas")

    def test_troca_de_nome_e_so_do_financeiro(self):
        programa = Programa.objects.create(nome="Vendas")
        sol = self.solicitacao(centro_custo="Vendas")
        for quem in (self.dono, self.chefe):
            renomear(self.entrar(quem), programa, "Comercial")
            programa.refresh_from_db()
            sol.refresh_from_db()
            self.assertEqual((programa.nome, sol.centro_custo), ("Vendas", "Vendas"))


class ProgramaNovoTest(CatalogoComPedidos):
    def criar(self, nome):
        dados = {"nome": nome, "ordem": "7", "ativo": "on"}
        return [str(m) for m in self.client.post(reverse("intra:gestao_programa_novo"), dados, follow=True).context["messages"]]

    def test_diz_quantos_pedidos_passam_a_contar_para_ele(self):
        casos = (
            # programas, pedidos, programa novo, avisos
            (["Obras"], ["Obras", "Obras - Sul", "Obras - Sul", "Obras - Sul - x", "Obras - Norte"], "Obras - Sul",
             ['3 pedidos de "Obras" passam a contar para "Obras - Sul".']),
            (["Obras"], ["Obras - Sul"], "Obras - Sul", ['1 pedido de "Obras" passa a contar para "Obras - Sul".']),
            (["Obras"], ["Vendas"], "Vendas",
             ['1 pedido que não era de nenhum programa cadastrado passa a contar para "Vendas".']),
            (["Obras"], ["Vendas", "Vendas - x"], "Vendas",
             ['2 pedidos que não eram de nenhum programa cadastrado passam a contar para "Vendas".']),
            (["Obras", "Obras - Sul"], ["Obras", "Obras - Sul", "Obras - Sul - x"], "Obras - Norte", []),
        )
        for programas, centros, nome, esperados in casos:
            with self.subTest(centros=centros, nome=nome):
                self.montar(programas, centros)
                self.assertEqual(self.criar(nome), [f'Programa "{nome}" adicionado.', *esperados])
                self.assertEqual(self.estado()[2], centros)

    def test_rascunho_nao_entra_na_conta_e_quem_ja_existe_nao_avisa(self):
        self.montar(["Obras"], ["Obras - Sul"])
        self.solicitacao(centro_custo="Obras - Sul", status=S.STATUS_RASCUNHO)
        self.assertIn("1 pedido de", self.criar("Obras - Sul")[1])
        sul = Programa.objects.get(nome="Obras - Sul")
        self.assertNotIn("contar para", avisos(renomear(self.client, sul, "Obras - Sul")))

    def test_programa_que_ja_estava_nos_codigos_ja_tinha_os_pedidos(self):
        self.montar(["Obras"], ["Obras - Sul"])
        CentroCusto.objects.create(PROGRAMA="Obras - Sul", CODIGO="2", DESCRICAO="d")
        self.assertEqual(self.criar("Obras - Sul"), ['Programa "Obras - Sul" adicionado.'])

    def test_planilha_diz_antes_e_depois_de_gravar(self):
        self.montar(["Obras"], ["Obras - Sul", "Obras - Sul - x", "Vendas"])
        conferencia = self.client.post("/carga/", {"planilha": planilha(programas=[("Obras - Sul",), ("Obras - Sul - x",), ("Vendas",)])})
        frases = [
            '1 pedido de "Obras" passa a contar para "Obras - Sul".',
            '1 pedido de "Obras" passa a contar para "Obras - Sul - x".',
            '1 pedido que não era de nenhum programa cadastrado passa a contar para "Vendas".',
        ]
        self.assertEqual(conferencia.context["plano"].avisos, frases)
        for frase in frases:
            self.assertContains(conferencia, f"<li>{escape(frase)}</li>")
        self.assertEqual(Programa.objects.count(), 1)
        self.solicitacao(centro_custo="Vendas")  # entrou depois da conferência
        resposta = self.client.post("/carga/", {"conferida": conferencia.context["conferida"]}, follow=True)
        frases[2] = '2 pedidos que não eram de nenhum programa cadastrado passam a contar para "Vendas".'
        self.assertEqual(
            [str(m) for m in resposta.context["messages"]], ["Cadastrados: 0 pessoas, 3 programas, 0 códigos.", " ".join(frases)]
        )


class ExcluirTest(CatalogoComPedidos):
    def test_so_conta_o_pedido_do_proprio_programa(self):
        for programas, centro, sai in (
            (["Obras", "Obras - Norte"], "Obras - Norte", True),
            (["Obras", "Obras - Norte"], "Obras - Norte - x", True),
            (["Obras", "Obras - Norte"], "Obras - x", False),
            (["Obras"], "Obras", False),
            (["Obras"], "Obras - Norte", False),
        ):
            with self.subTest(programas=programas, centro=centro):
                self.montar(programas, [centro])
                CentroCusto.objects.filter(PROGRAMA="Obras").delete()
                resposta = self.client.post(
                    reverse("intra:gestao_despesas"),
                    {"acao": "excluir_programa", "programa_id": self.programas[0].pk}, follow=True,
                )
                self.assertIn("excluído." if sai else "já possui códigos ou solicitações", avisos(resposta))
                self.assertEqual(Programa.objects.filter(nome="Obras").exists(), not sai)


class CentroForaDoCadastroTest(ComFinanceiro):
    def setUp(self):
        super().setUp()
        self.vendas = Programa.objects.create(nome="Vendas")
        Programa.objects.create(nome="Outro")

    def enviar(self, centro, **campos):
        """Pelo formulário de quem gastou."""
        modelo = self.solicitacao()
        dados = {
            **self.tela(modelo), "versao": "", "tipo_despesa_0": "REFEICAO", "centro_custo": centro,
            "anexo_0": SimpleUploadedFile("r.pdf", PDF), **campos,
        }
        modelo.delete()
        return avisos(self.entrar(self.dono).post("/reembolso/", dados, follow=True))

    def centros(self):
        return list(S.objects.values_list("centro_custo", flat=True))

    def test_tela_aberta_antes_da_troca_do_nome(self):
        renomear(self.client, self.vendas, "Comercial")
        self.assertIn(FORA, self.enviar("Vendas"))
        self.assertEqual(self.centros(), [])
        self.assertNotIn(FORA, self.enviar("Comercial"))
        self.assertEqual(self.centros(), ["Comercial"])

    def test_programa_inativado_com_a_tela_aberta_ainda_serve(self):
        Programa.objects.filter(pk=self.vendas.pk).update(ativo=False)
        self.enviar("Vendas")
        self.assertEqual(self.centros(), ["Vendas"])

    def test_sem_programas_vale_qualquer_nome(self):
        Programa.objects.all().delete()
        CentroCusto.objects.all().delete()
        self.enviar("Livre")
        self.assertEqual(self.centros(), ["Livre"])

    def test_espaco_sobrando_no_cadastro_nao_impede_o_envio(self):
        Programa.objects.create(nome="Campo ")
        self.enviar("Campo ")
        self.assertEqual(self.centros(), ["Campo"])

    def test_rascunho_guarda_o_nome_mas_nao_envia(self):
        self.assertIn("salvo", self.enviar("Inventado", acao="rascunho"))
        rascunho = S.objects.get()
        self.assertEqual((rascunho.centro_custo, rascunho.status), ("Inventado", S.STATUS_RASCUNHO))
        continua = {"editar_id": rascunho.pk, "versao": situacao.versao(rascunho.pk)}
        self.assertIn(FORA, self.enviar("Inventado", **continua))
        rascunho.refresh_from_db()
        self.assertEqual(rascunho.status, S.STATUS_RASCUNHO)
        self.enviar("Outro", **continua)
        rascunho.refresh_from_db()
        self.assertEqual((rascunho.centro_custo, rascunho.status), ("Outro", S.STATUS_PENDENTE))

    def test_pedido_rejeitado_com_nome_antigo_pode_ser_reenviado(self):
        sol = self.solicitacao(centro_custo="Antigo", status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        for centro, recusa in (("Inventado", True), ("Antigo", False)):
            aviso = self.enviar(centro, editar_id=sol.pk, versao=situacao.versao(sol.pk))
            self.assertEqual(FORA in aviso, recusa)
        sol.refresh_from_db()
        self.assertEqual((sol.centro_custo, sol.status_gestor), ("Antigo", S.STATUS_PENDENTE))

    def test_financeiro_edita_pedido_com_nome_antigo(self):
        sol = self.solicitacao(centro_custo="Antigo")
        self.assertContains(self.client.get(self.url(sol)), '<option value="Antigo" selected>')
        self.assertIn("modificada com sucesso", self.salvar(sol, centro_custo="Antigo", valor_0="9,00"))
        self.assertEqual((sol.centro_custo, sol.valor_total), ("Antigo", 9))
        self.assertIn(FORA, self.salvar(sol, centro_custo="Inventado"))
        self.assertEqual(sol.centro_custo, "Antigo")

    def test_codigo_novo_pede_programa_do_cadastro(self):
        for programa, aviso in (("Inventado", "não está mais no cadastro"), ("Vendas", "adicionado ao programa")):
            resposta = self.client.post(
                reverse("intra:gestao_codigo_orcamento_novo"),
                {"programa": programa, "codigo": "8.8", "descricao": "d", "ativo": "on"}, follow=True,
            )
            self.assertIn(aviso, avisos(resposta))
        self.assertEqual(list(CentroCusto.objects.filter(CODIGO="8.8").values_list("PROGRAMA", flat=True)), ["Vendas"])


@skipUnlessDBFeature("has_select_for_update")
class CatalogoAoMesmoTempoTest(DuasConexoes, TransactionTestCase):
    def setUp(self):
        super().setUp()
        folga = patch.object(catalogo, "MAIOR_ESPERA", 15000)  # aqui importa a ordem, mesmo com o computador ocupado
        folga.start()
        self.addCleanup(folga.stop)
        self.vendas = Programa.objects.create(nome="Vendas")
        self.codigo = CentroCusto.objects.create(PROGRAMA="Vendas", CODIGO="1", DESCRICAO="d")
        self.modelo = self.solicitacao(centro_custo="Vendas")
        self.um, self.dois = self.cliente(self.financeiro), self.cliente(self.outra)

    def nomes(self):
        return (
            set(Programa.objects.values_list("nome", flat=True)), set(CentroCusto.objects.values_list("PROGRAMA", flat=True)),
            set(S.objects.values_list("centro_custo", flat=True)),
        )

    def enviar(self, **campos):
        return self.pedir(self.chefe.email, centro_custo="Vendas", **campos)

    def rascunho(self):
        S.objects.filter(pk=self.modelo.pk).update(
            status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO, status_gestor_admin=S.STATUS_RASCUNHO
        )
        return {"editar_id": self.modelo.pk, "versao": situacao.versao(self.modelo.pk)}

    def test_troca_do_nome_espera_o_envio_e_alcanca_o_pedido(self):
        erros = self.durante(
            self.enviar, lambda: renomear(self.um, self.vendas, "Comercial"), (telas_do_pedido, "_gravar")
        )
        self.assertEqual((erros, S.objects.count()), ([], 2))
        self.assertEqual(self.nomes(), ({"Comercial"}, {"Comercial"}, {"Comercial"}))

    def test_troca_do_nome_espera_a_edicao_e_alcanca_o_pedido(self):
        Programa.objects.create(nome="Outro")
        S.objects.filter(pk=self.modelo.pk).update(centro_custo="Outro")
        cliente, tela = self.cliente(self.outra), self.tela(self.modelo, centro_custo="Vendas")
        erros = self.durante(
            lambda: cliente.post(self.url(self.modelo), tela), lambda: renomear(self.um, self.vendas, "Comercial"),
            (telas_do_pedido, "_gravar"), antes=True,
        )
        self.assertEqual((erros, self.nomes()[2]), ([], {"Comercial"}))

    def test_envio_espera_a_troca_do_nome_e_e_recusado(self):
        respostas = []
        erros = self.durante(
            lambda: renomear(self.um, self.vendas, "Comercial"), lambda: respostas.append(self.enviar()),
            (telas_do_catalogo, "_renomear_programa"),
        )
        self.assertEqual((erros, S.objects.count()), ([], 1))
        self.assertContains(respostas[0], FORA)
        self.assertEqual(self.nomes(), ({"Comercial"}, {"Comercial"}, {"Comercial"}))

    def test_pedido_ja_travado_no_envio_ou_na_edicao_nao_prende_a_troca(self):
        cliente, tela = self.cliente(self.outra), self.tela(self.modelo, centro_custo="Vendas", valor_0="9,00")
        editar = lambda: cliente.post(self.url(self.modelo), tela)  # noqa: E731
        erros = self.durante(
            editar, lambda: renomear(self.um, self.vendas, "Comercial"), (telas_do_pedido, "segurar"), antes=True
        )
        self.assertEqual((erros, self.nomes()), ([], ({"Comercial"}, {"Comercial"}, {"Comercial"})))
        self.modelo.refresh_from_db()
        self.assertEqual(self.modelo.valor_total, 9)
        renomear(self.um, self.vendas, "Vendas")
        rascunho = self.rascunho()
        erros = self.durante(
            lambda: self.enviar(**rascunho), lambda: renomear(self.um, self.vendas, "Comercial"),
            (telas_do_pedido, "_travar_para_editar"),
        )
        self.assertEqual((erros, self.nomes()), ([], ({"Comercial"}, {"Comercial"}, {"Comercial"})))
        self.assertEqual(self.situacao_de(self.modelo), "aguardando_gestor")

    def test_o_catalogo_e_travado_antes_de_tudo(self):
        """Quem troca o nome trava o catálogo e depois os pedidos: na ordem contrária, um prenderia o outro."""
        cliente, tela = self.cliente(self.outra), self.tela(self.modelo, centro_custo="Vendas", valor_0="9,00")
        for agir in (lambda: cliente.post(self.url(self.modelo), tela), lambda: self.enviar(**self.rascunho())):
            with CaptureQueriesContext(connection) as comandos:
                agir()
            travas = [c["sql"] for c in comandos if "advisory" in c["sql"] or "FOR UPDATE" in c["sql"]]
            self.assertIn("intra.catalogo", travas[0])
            self.assertTrue(any(f'FROM "{S._meta.db_table}"' in trava for trava in travas))

    def test_um_envio_nao_espera_o_outro(self):
        def enviar():
            self.enviar()
            connections.close_all()

        linha = threading.Thread(target=enviar)
        with transaction.atomic():
            travar_catalogo(so_ler=True)
            linha.start()
            linha.join(20)
            self.assertFalse(linha.is_alive())
        self.assertEqual(S.objects.count(), 2)

    def test_troca_segura_os_pedidos_na_ordem_dos_numeros(self):
        """Quem trava vários pedidos vai do menor ao maior. A troca também, mesmo que no banco estejam noutra ordem."""
        outro = self.solicitacao(centro_custo="Vendas")
        S.objects.filter(pk=self.modelo.pk).update(valor_total=11)  # passa para depois do outro na tabela
        respostas = []

        def trocar():
            respostas.append(renomear(self.um, self.vendas, "Comercial").status_code)
            connections.close_all()

        linha = threading.Thread(target=trocar)
        with transaction.atomic():
            S.objects.select_for_update().get(pk=self.modelo.pk)
            linha.start()
            linha.join(1)
            self.assertTrue(linha.is_alive())
            S.objects.select_for_update(nowait=True).get(pk=outro.pk)
        linha.join(20)
        self.assertEqual((respostas, self.nomes()[2]), ([200], {"Comercial"}))

    def test_exclusao_espera_o_envio_e_ve_o_pedido_dele(self):
        novo, respostas = Programa.objects.create(nome="Novo"), []
        excluir = {"acao": "excluir_programa", "programa_id": novo.pk}
        erros = self.durante(
            lambda: self.pedir(self.chefe.email, centro_custo="Novo"),
            lambda: respostas.append(self.um.post(reverse("intra:gestao_despesas"), excluir, follow=True)),
            (telas_do_pedido, "_gravar"),
        )
        self.assertEqual((erros, S.objects.filter(centro_custo="Novo").count()), ([], 1))
        self.assertIn("já possui códigos ou solicitações", avisos(respostas[0]))
        self.assertTrue(Programa.objects.filter(nome="Novo").exists())

    def enquanto(self, segurar, agir):
        """Faz `agir` com esta conexão segurando o que `segurar` travou."""
        respostas = []

        def rodar():
            respostas.append(agir())
            connections.close_all()

        linha = threading.Thread(target=rodar)
        with patch.object(catalogo, "MAIOR_ESPERA", 300), transaction.atomic():
            segurar()
            linha.start()
            linha.join(10)
            self.assertFalse(linha.is_alive())
        return respostas[0]

    def test_com_um_envio_demorado_as_telas_desistem_e_devolvem_o_que_foi_digitado(self):
        novo = Programa.objects.create(nome="Novo")
        ativar, tipo = {"acao": "toggle_programa", "programa_id": novo.pk}, TipoDespesa.objects.create(codigo="X", nome="X")
        for tela, args, dados, volta in (
            ("gestao_programa_editar", [self.vendas.pk], {"nome": "Digitado", "ordem": "7"}, 'value="Digitado"'),
            ("gestao_codigo_orcamento_novo", [], {"programa": "Vendas", "codigo": "9", "descricao": "Digitado"}, "Digitado"),
            # O limite que a tela mostrava também volta: é ele que diz se alguém o trocou enquanto isso.
            ("gestao_tipo_despesa_editar", [tipo.pk], {"nome": "Digitado", "limite": "12,34", "limite_visto": "5,00"},
             'name="limite_visto" value="5,00"'),
            ("gestao_despesas", [], ativar, "Novo"),
        ):
            with self.subTest(tela):
                antes = [list(modelo.objects.order_by("pk").values()) for modelo in (Programa, CentroCusto, TipoDespesa, S)]
                resposta = self.enquanto(
                    lambda: travar_catalogo(so_ler=True),
                    lambda: self.um.post(reverse(f"intra:{tela}", args=args), dados, follow=True),  # noqa: B023
                )
                self.assertEqual([str(m) for m in resposta.context["messages"]], [OCUPADO])
                self.assertContains(resposta, volta)
                self.assertEqual([list(modelo.objects.order_by("pk").values()) for modelo in (Programa, CentroCusto, TipoDespesa, S)], antes)

    def test_desistir_no_fim_desfaz_o_que_ja_tinha_mudado(self):
        antes = self.nomes()
        resposta = self.enquanto(
            lambda: Programa.objects.select_for_update().get(pk=self.vendas.pk), lambda: renomear(self.um, self.vendas, "Comercial")
        )
        self.assertIn(OCUPADO, avisos(resposta))
        self.assertEqual(self.nomes(), antes)

    def test_varios_pedidos_ou_codigos_presos_nao_somam_as_esperas(self):
        """Cada um é solto antes do limite, mas esperar por todos passaria dele."""
        for numero in "23":
            self.solicitacao(centro_custo="Vendas")
            CentroCusto.objects.create(PROGRAMA="Vendas", CODIGO=numero, DESCRICAO="d")
        antes = self.nomes()
        for modelo in (S, CentroCusto):
            with self.subTest(modelo.__name__):
                prontos = threading.Barrier(4)

                def prender(vez, pk):
                    with transaction.atomic():
                        modelo.objects.select_for_update().get(pk=pk)  # noqa: B023
                        prontos.wait(10)  # noqa: B023
                        time.sleep(0.7 * vez)
                    connections.close_all()

                pks = modelo.objects.order_by("pk").values_list("pk", flat=True)
                linhas = [threading.Thread(target=prender, args=presa) for presa in enumerate(pks, 1)]
                for linha in linhas:
                    linha.start()
                prontos.wait(10)
                with patch.object(catalogo, "MAIOR_ESPERA", 1000):
                    resposta = renomear(self.um, self.vendas, "Comercial")
                for linha in linhas:
                    linha.join(10)
                self.assertIn(OCUPADO, avisos(resposta))
                self.assertEqual(self.nomes(), antes)

    def test_depois_de_segurar_os_pedidos_gravar_nao_tem_limite(self):
        original, limites = Programa.save, []

        def gravar(programa, *args, **kwargs):
            with connection.cursor() as cursor:
                cursor.execute("SHOW statement_timeout")
                limites.append(cursor.fetchone()[0])
            return original(programa, *args, **kwargs)

        with patch.object(Programa, "save", gravar):
            renomear(self.um, self.vendas, "Comercial")
        self.assertEqual((limites, self.nomes()[2]), (["0"], {"Comercial"}))

    def test_o_limite_da_espera_acaba_junto_com_a_tela(self):
        renomear(self.um, self.vendas, "Comercial")
        self.assertEqual(self.nomes()[2], {"Comercial"})
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('lock_timeout'), current_setting('statement_timeout')")
            self.assertEqual(cursor.fetchone(), ("0", "0"))

    def test_duas_trocas_do_mesmo_programa(self):
        erros = self.durante(
            lambda: renomear(self.um, self.vendas, "Alfa"), lambda: renomear(self.dois, self.vendas, "Beta"),
            (telas_do_catalogo, "_renomear_programa"),
        )
        self.assertEqual((erros, self.nomes()), ([], ({"Beta"}, {"Beta"}, {"Beta"})))

    def test_o_mesmo_cadastro_feito_por_duas_pessoas(self):
        for modelo, tela, dados, aviso in (
            (Programa, "gestao_programa_novo", {"nome": "Novo"}, "Já existe o programa"),
            (CentroCusto, "gestao_codigo_orcamento_novo", {"programa": "Vendas", "codigo": "9", "descricao": "d"}, "Já existe o código"),
            (TipoDespesa, "gestao_tipo_despesa_novo", {"nome": "Novo"}, "Já existe um tipo"),
        ):
            with self.subTest(tela):
                antes, respostas, url = modelo.objects.count(), [], reverse(f"intra:{tela}")
                erros = self.durante(
                    lambda: self.um.post(url, dados), lambda: respostas.append(self.dois.post(url, dados)),  # noqa: B023
                    (modelo, "save"),
                )
                self.assertEqual((erros, modelo.objects.count()), ([], antes + 1))
                self.assertContains(respostas[0], aviso)

    def test_planilha_e_tela_com_o_mesmo_programa(self):
        dados, *_ = carga.ler(planilha(programas=[("Novo",)]))
        respostas, url = [], reverse("intra:gestao_programa_novo")
        erros = self.durante(
            lambda: carga.gravar(dados, [[], []], self.financeiro),
            lambda: respostas.append(self.dois.post(url, {"nome": "Novo"})), (carga, "travar_contas"),
        )
        self.assertEqual((erros, Programa.objects.filter(nome="Novo").count()), ([], 1))
        self.assertContains(respostas[0], "Já existe o programa")
