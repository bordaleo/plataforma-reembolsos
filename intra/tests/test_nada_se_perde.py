"""O que a pessoa digitou e anexou não se perde, e cada comprovante continua na despesa dele."""
import re
from datetime import timedelta
from unittest.mock import patch

from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.client import BOUNDARY, MULTIPART_CONTENT, encode_multipart
from django.urls import reverse
from django.utils import timezone

from intra import situacao
from intra.catalogo import _programas_centro_custo, _tipos_despesa_choices
from intra.models import CentroCusto, ItemReembolso, Programa, TipoDespesa, anexo_reembolso_upload_to

from .base import BaseReembolso, PDF, S
from .test_edicao_do_financeiro import ComFinanceiro
from .test_retorno_ao_gestor import Itens


def arquivo(nome="novo.pdf"):
    return SimpleUploadedFile(nome, PDF)


class ComRascunho(Itens, BaseReembolso):
    def setUp(self):
        super().setUp()
        self.entrar(self.dono)
        self.sol = self.rascunho()

    def rascunho(self):
        sol = self.solicitacao(status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO, status_gestor_admin=S.STATUS_RASCUNHO)
        ItemReembolso.objects.create(
            solicitacao=sol, tipo_despesa="REFEICAO", cod_despesa="2", data_despesa="2026-01-11",
            descricao="almoço", valor=20, anexo=arquivo("almoco.pdf"),
        )
        return sol

    def enviar(self, acao="rascunho", tirar=(), **campos):
        dados = {
            **self.tela(self.sol, editar_id=self.sol.pk, acao=acao), "tipo_despesa_1": "REFEICAO", "cod_despesa_1": "2",
            "data_despesa_1": "2026-01-11", "descricao_1": "almoço", "valor_1": "20,00", **campos,
        }
        resposta = self.client.post(
            "/reembolso/", {c: v for c, v in dados.items() if not c.endswith(tuple(tirar) or ("?",))}, follow=True
        )
        self.sol.refresh_from_db()
        return resposta

    def avisos(self, resposta):
        return " ".join(str(m) for m in resposta.context["messages"])

    def itens(self):
        return [(i.descricao, "almoco" in (i.anexo.name or "")) for i in self.sol.itens.all()]


class TelaVelhaTest(ComRascunho):
    def test_tela_aberta_antes_da_mudanca_nao_troca_comprovantes(self):
        velha = situacao.versao(self.sol.pk)
        self.enviar(tirar=["_0"])
        self.assertEqual(self.itens(), [("almoço", True)])
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao):
                resposta = self.enviar(acao, versao=velha, descricao_0="outra")
                self.assertIn("mudou enquanto esta tela estava aberta", self.avisos(resposta))
                self.assertIn("outra", self.avisos(resposta))
                self.assertEqual(self.itens(), [("almoço", True)])
                self.assertEqual(self.sol.status, S.STATUS_RASCUNHO)

    def test_a_tela_leva_a_versao_e_a_devolve_na_recusa(self):
        versao = situacao.versao(self.sol.pk)
        self.assertContains(self.client.get(f"/reembolso/?editar={self.sol.pk}"), f'name="versao" value="{versao}"')
        self.assertContains(self.enviar("enviar", descricao_0=""), f'name="versao" value="{versao}"')

    def test_pedido_que_nao_existe_volta_para_a_lista(self):
        for pk in ("999999", "x"):
            self.assertRedirects(self.client.get(f"/reembolso/?editar={pk}"), "/meus-reembolsos/")

    def test_a_versao_da_tela_e_lida_antes_dos_dados(self):
        ler, antes = situacao.versoes, situacao.versao(self.sol.pk)

        def mudar_logo_depois(pks):
            lidas = ler(pks)
            S.objects.filter(pk=self.sol.pk).update(centro_custo="Outro")
            return lidas

        with patch.object(situacao, "versoes", side_effect=mudar_logo_depois):
            tela = self.client.get(f"/reembolso/?editar={self.sol.pk}").context
        self.assertEqual((tela["versao"], tela["tela"]["solicitacao"]["centro_custo"]), (antes, "Outro"))

    def test_tela_sem_versao_mostra_o_que_refazer_e_nao_grava_por_cima(self):
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao):
                aviso = self.avisos(self.enviar(acao, tirar=["versao"], descricao_0="nova"))
                self.assertIn("nada foi salvo", aviso)
                self.assertIn("nova", aviso)
                self.assertEqual((self.itens()[0][0], self.sol.status), ("recibo", S.STATUS_RASCUNHO))


class EnvioInterrompidoTest(ComRascunho):
    """A internet cai, ou a pessoa para o envio, e o servidor recebe só o começo do formulário."""

    def mandar(self, url, inteiro, **campos):
        dados = self.tela(self.sol, inicio="1", editar_id=self.sol.pk, **campos)
        dados.update({
            "anexo_0": arquivo("primeiro.pdf"), "tipo_despesa_1": "REFEICAO", "cod_despesa_1": "2",
            "data_despesa_1": "2026-01-11", "descricao_1": "almoço", "valor_1": "20,00", "fim": "1",
        })
        corpo = encode_multipart(BOUNDARY, dados)
        corte = len(corpo) if inteiro else corpo.index(b"%PDF") + 50
        return self.client.get(self.client.generic("POST", url, corpo[:corte], MULTIPART_CONTENT)["Location"])

    def test_o_que_chegou_pela_metade_nao_e_gravado(self):
        for nome in ("rascunho", "financeiro"):
            with self.subTest(nome):
                url, campos = "/reembolso/", {"acao": "rascunho"}
                if nome == "financeiro":
                    S.objects.filter(pk=self.sol.pk).update(
                        status=S.STATUS_PENDENTE, status_gestor=S.STATUS_PENDENTE, status_gestor_admin=S.STATUS_PENDENTE
                    )
                    self.sol.refresh_from_db()
                    self.entrar(self.financeiro)
                    url, campos = self.url(self.sol), {}
                antes = situacao.versao(self.sol.pk)
                resposta = self.mandar(url, inteiro=False, **campos)
                self.assertIn("nada foi gravado", self.avisos(resposta))
                self.assertEqual((situacao.versao(self.sol.pk), len(self.itens())), (antes, 2))
                self.mandar(url, inteiro=True, **campos)
                self.assertNotEqual(situacao.versao(self.sol.pk), antes)
                self.assertEqual(len(self.itens()), 2)

    def test_pedido_novo_nao_manda_abrir_o_que_nao_existe(self):
        resposta = self.client.post("/reembolso/", {"inicio": "1", "acao": "enviar"}, follow=True)
        self.assertIn("nada foi gravado. Preencha e envie de novo.", self.avisos(resposta))

    def test_a_marca_do_fim_e_o_ultimo_campo_da_tela(self):
        telas = [self.client.get("/reembolso/"), self.client.get("/reembolso/", {"editar": self.sol.pk})]
        telas.append(self.entrar(self.financeiro).get(self.url(self.solicitacao())))
        for tela in telas:
            formulario = tela.content.decode().split('id="form-reembolso"')[1].split("</form>")[0]
            campos = re.findall(r'<(?:input|select|textarea)[^>]*? name="([^"]+)"', formulario)
            self.assertEqual((campos[1], campos[-1]), ("inicio", "fim"))


class ComprovanteRetiradoTest(ComRascunho):
    def test_retirar_e_salvar_deixa_a_despesa_sem_comprovante(self):
        self.enviar(remover_anexo_1="1")
        self.assertFalse(self.sol.itens.last().anexo)
        self.assertIn("precisa de um comprovante", self.avisos(self.enviar("enviar")))

    def test_enviar_sem_o_comprovante_retirado_e_recusado_e_a_tela_lembra(self):
        resposta = self.enviar("enviar", remover_anexo_1="1")
        self.assertIn("precisa de um comprovante", self.avisos(resposta))
        item = resposta.context["tela"]["solicitacao"]["itens"][1]
        self.assertEqual((item["anexo_url"], item["anexo_removido"]), (None, True))
        self.assertTrue(self.sol.itens.last().anexo)

    def test_trocado_e_recusado_tambem_nao_volta_ao_antigo(self):
        item = self.enviar("enviar", descricao_0="", anexo_1=arquivo()).context["tela"]["solicitacao"]["itens"][1]
        self.assertEqual((item["anexo_url"], item["anexo_removido"]), (None, True))

    def test_campo_de_arquivo_vazio_nao_retira_o_comprovante(self):
        """O navegador manda o campo mesmo quando ninguém escolheu arquivo."""
        dados = self.enviar("enviar", descricao_0="", anexo_1="").context["tela"]["solicitacao"]
        self.assertTrue(dados["itens"][1]["anexo_url"])
        self.assertFalse(dados["itens"][1]["anexo_removido"])
        self.enviar(anexo_1="")
        self.assertEqual(self.itens(), [("recibo", False), ("almoço", True)])

    def test_item_novo_nao_recebe_o_numero_de_um_guardado(self):
        recusado = self.enviar("enviar", tirar=["_1"], descricao_0="").context["tela"]["solicitacao"]
        self.assertEqual((len(recusado["itens"]), recusado["proximo_item"]), (1, 2))
        aberto = self.client.get(f"/reembolso/?editar={self.sol.pk}").context["tela"]["solicitacao"]
        self.assertEqual(aberto["proximo_item"], 2)

    def test_despesa_so_com_o_comprovante_continua_no_rascunho(self):
        so_arquivo = {f"{campo}_1": "" for campo in ("tipo_despesa", "cod_despesa", "data_despesa", "descricao", "valor")}
        for _ in range(2):
            self.enviar(**so_arquivo)
            self.assertEqual(self.itens(), [("recibo", False), ("", True)])
        self.assertIn("escolha o tipo", self.avisos(self.enviar("enviar", **so_arquivo)))
        self.enviar(**so_arquivo, remover_anexo_1="1")
        self.assertEqual(self.itens(), [("recibo", False)])

    def test_escolher_outro_depois_de_retirar_guarda_o_novo(self):
        self.enviar(remover_anexo_1="1", anexo_1=arquivo())
        self.assertIn("novo", self.sol.itens.last().anexo.name)

    def test_o_historico_conta_a_retirada(self):
        self.sol.aprovado_em_gestor = timezone.now()
        self.sol.save()
        self.enviar(remover_anexo_1="1")
        self.assertIn("Comprovante do item 2 retirado", self.sol.historico.latest("pk").descricao)


class ArmazenamentoForaTest(ComRascunho):
    def test_avisa_guarda_o_digitado_e_nao_grava_nada(self):
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao), patch.object(FileSystemStorage, "_save", side_effect=OSError("fora")):
                with self.assertLogs("intra.formulario", "ERROR"):
                    resposta = self.enviar(acao, descricao_0="digitado agora", anexo_1=arquivo())
                self.assertIn("Não foi possível guardar os comprovantes", self.avisos(resposta))
                self.assertEqual(resposta.context["tela"]["solicitacao"]["itens"][0]["descricao"], "digitado agora")
                self.assertEqual(resposta.context["versao"], situacao.versao(self.sol.pk))  # e dá para tentar de novo
                self.assertEqual(self.itens(), [("recibo", False), ("almoço", True)])

    def test_pedido_novo_tambem(self):
        antes = S.objects.count()
        with patch.object(FileSystemStorage, "_save", side_effect=OSError), self.assertLogs("intra.formulario", "ERROR"):
            resposta = self.enviar("enviar", tirar=["editar_id"], anexo_1=arquivo())
        self.assertContains(resposta, "Não foi possível guardar os comprovantes")
        self.assertEqual(S.objects.count(), antes)

    def test_o_que_ja_tinha_subido_e_apagado(self):
        original, subiu = FileSystemStorage._save, []

        def salvar(storage, nome, conteudo):
            if subiu:
                raise OSError
            subiu.append(original(storage, nome, conteudo))
            return subiu[0]

        with patch.object(FileSystemStorage, "_save", salvar), self.assertLogs("intra.formulario", "ERROR"):
            self.enviar(anexo_0=arquivo("um.pdf"), anexo_1=arquivo("dois.pdf"))
        self.assertFalse(self.sol.itens.last().anexo.storage.exists(subiu[0]))

    def test_comprovante_indisponivel_nao_diz_que_nao_existe(self):
        url = reverse("intra:item_anexo", args=[self.sol.itens.last().pk])
        for erro, status in ((OSError, 503), (FileNotFoundError, 404)):
            with self.subTest(status), patch.object(FileSystemStorage, "_open", side_effect=erro):
                with self.assertLogs("intra.views.anexos", "ERROR"):
                    self.assertEqual(self.client.get(url).status_code, status)

    def test_financeiro_corrige_pedido_com_data_antiga(self):
        self.entrar(self.financeiro)
        sol = self.solicitacao()
        sol.itens.update(data_despesa="1998-01-10")
        enviar = lambda data: self.avisos(self.client.post(self.url(sol), self.tela(sol, data_despesa_0=data), follow=True))  # noqa: E731
        self.assertIn("modificada com sucesso", enviar("1998-01-10"))
        self.assertIn("data da despesa", enviar("1998-01-11"))

    def test_financeiro_tambem(self):
        sol = self.solicitacao()
        self.entrar(self.financeiro)
        with patch.object(FileSystemStorage, "_save", side_effect=OSError), self.assertLogs("intra.formulario", "ERROR"):
            resposta = self.client.post(self.url(sol), self.tela(sol, descricao_0="mudei", anexo_0=arquivo()))
        self.assertContains(resposta, "Não foi possível guardar os comprovantes")
        self.assertEqual(resposta.context["tela"]["solicitacao"]["itens"][0]["descricao"], "mudei")
        self.assertEqual(resposta.context["versao"], situacao.versao(sol.pk))


class ItemConferidoTest(ComRascunho):
    def test_textos_longos_e_nulos(self):
        self.enviar(descricao_0="a\x00b" + "x" * 400, cod_despesa_0="9" * 60, centro_custo="C\x00" + "c" * 60)
        item = self.sol.itens.first()
        self.assertEqual((item.descricao[:2], len(item.descricao), len(item.cod_despesa)), ("ab", 300, 50))
        self.assertEqual(self.sol.centro_custo, "")
        for campos, aviso in (
            ({"descricao_0": "x" * 301}, "descrição: use até 300"), ({"cod_despesa_0": "9" * 51}, "use até 50"),
            ({"centro_custo": "c" * 51}, "passa de 50 letras"),
            ({"cod_despesa_0": "Outro", "cod_despesa_outro_0": "9" * 51}, "use até 50"),
        ):
            with self.subTest(aviso):
                self.assertIn(aviso, self.avisos(self.enviar("enviar", **campos)))

    def test_data_da_despesa(self):
        hoje = timezone.localdate()
        for data in ("0026-01-10", "1999-12-31", (hoje + timedelta(days=2)).isoformat(), "2026-02-31"):
            with self.subTest(data):
                self.assertIn("data da despesa", self.avisos(self.enviar("enviar", data_despesa_0=data)))
        amanha = hoje + timedelta(days=1)  # o computador da pessoa pode estar um dia à frente
        self.assertIn("enviado.", self.avisos(self.enviar("enviar", data_despesa_0=amanha.isoformat())))

    def test_data_estranha_do_rascunho_e_conferida_no_envio(self):
        self.enviar(data_despesa_0="1998-01-10")
        self.assertIn("data da despesa", self.avisos(self.enviar("enviar", data_despesa_0="1998-01-10")))

    def test_data_estranha_ja_guardada_nao_trava_a_correcao(self):
        S.objects.filter(pk=self.sol.pk).update(status=S.STATUS_PENDENTE, status_gestor=S.STATUS_REJEITADO)
        self.sol.itens.filter(descricao="recibo").update(data_despesa="1998-01-10")
        self.assertIn("com sucesso", self.avisos(self.enviar("enviar", data_despesa_0="1998-01-10")))

    def test_nulo_no_codigo_digitado_e_na_busca(self):
        self.enviar(cod_despesa_0="Outro", cod_despesa_outro_0="9\x00.9")
        self.assertEqual(self.sol.itens.first().cod_despesa, "9.9")
        self.entrar(self.financeiro)
        for url in ("/ultimos-reembolsos/", "/aprovar-reembolsos/", "/gestao-cadastros/"):
            self.assertEqual(self.client.get(url, {"busca": "a\x00b"}).status_code, 200)

    def test_itens_na_ordem_em_que_entraram(self):
        """A posição diz de quem é cada comprovante, e o PostgreSQL põe no fim a linha alterada."""
        primeiro = self.sol.itens.first()
        type(primeiro).objects.filter(pk=primeiro.pk).update(valor=11)
        self.assertEqual([i.descricao for i in self.sol.itens.all()], ["recibo", "almoço"])

    def test_nome_do_arquivo(self):
        casos = {
            "()": "comprovante", "!.pdf": "comprovante.pdf", "..": "comprovante", "nota fiscal ção.pdf": "nota_fiscal_ção.pdf",
            "a" * 250 + ".pdf": "a" * 100 + ".pdf", "../../x.pdf": "x.pdf", ".pdf": "pdf",
        }
        for nome, esperado in casos.items():
            with self.subTest(nome[:20]):
                self.assertEqual(anexo_reembolso_upload_to(None, nome), f"reembolsos/anexos/{esperado}")


class FinanceiroGestorTest(ComFinanceiro):
    def test_a_tela_compara_o_gestor_com_quem_pediu(self):
        sol = self.solicitacao(nome_gestor=self.financeiro.email)
        self.assertEqual(self.client.get(self.url(sol)).context["tela"]["email"], self.dono.email)


class CatalogoTest(ComFinanceiro):
    def salvar_em(self, tela, *args, **campos):
        resposta = self.client.post(reverse(f"intra:gestao_{tela}", args=args), campos, follow=True)
        self.assertEqual(resposta.status_code, 200)
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_inativar_todos_nao_traz_a_lista_inicial(self):
        TipoDespesa.objects.all().update(ativo=False)
        Programa.objects.get_or_create(nome="Só este")
        Programa.objects.all().update(ativo=False)
        CentroCusto.objects.create(PROGRAMA="Antigo", CODIGO="1", DESCRICAO="x")
        self.assertEqual((_tipos_despesa_choices(), _programas_centro_custo(ativos_apenas=True)), ([], []))

    def test_limites(self):
        self.salvar_em("programa_novo", nome="Prog\x00rama", ordem="40000", ativo="on")
        self.assertEqual(Programa.objects.get(nome="Programa").ordem, 32767)
        self.assertIn("até 50 letras", self.salvar_em("programa_novo", nome="p" * 51, ordem="1"))
        self.assertIn("até 50 letras", self.salvar_em(
            "codigo_orcamento_novo", programa="Programa", codigo="9" * 51, descricao="d"))
        self.salvar_em("tipo_despesa_novo", nome="Hosp\x00edagem", ordem="-3", ativo="on")
        self.assertEqual(TipoDespesa.objects.get(nome="Hospedagem").ordem, 0)

    def test_registro_que_nao_existe(self):
        for pk in ("", "abc", "9" * 50):
            with self.subTest(pk[:5]):
                resposta = self.client.post(reverse("intra:gestao_despesas"), {"acao": "toggle_tipo", "tipo_id": pk})
                self.assertEqual(resposta.status_code, 404)

    def test_programa_antigo_de_nome_longo_continua_editavel(self):
        programa = Programa.objects.create(nome="p" * 80, ativo=True)
        self.salvar_em("programa_editar", programa.pk, nome="p" * 80, ordem="2")
        programa.refresh_from_db()
        self.assertEqual((programa.ordem, programa.ativo), (2, False))


class DocumentoAntigoTest(ComRascunho):
    """CPF gravado antes da conferência dos dígitos: a pessoa entende o que corrigir e não perde o resto."""

    def setUp(self):
        super().setUp()
        self.antigo = {"forma_pagamento": "PIX", "pix_chave": "chave", "pix_banco": "Banco", "pix_cpf": "12345678900"}

    def conferir(self, **campos):
        resposta = self.enviar("enviar", descricao_0="digitado agora", **{**self.antigo, **campos})
        self.assertIn("CPF ou CNPJ inválido. Confira os números.", self.avisos(resposta))
        tela = resposta.context["tela"]["solicitacao"]
        self.assertEqual((tela["itens"][0]["descricao"], tela["pix_cpf"], tela["pix_chave"]),
                         ("digitado agora", "12345678900", "chave"))
        self.enviar("enviar", descricao_0="digitado agora", **{**self.antigo, "pix_cpf": "52998224725", **campos})

    def test_pedido_novo_com_o_documento_do_cadastro(self):
        self.dono.perfil_solicitante.cpf_pix = "12345678900"
        self.dono.perfil_solicitante.save()
        antes = S.objects.count()
        novo = {"anexo_0": arquivo(), "anexo_1": arquivo("b.pdf")}
        resposta = self.enviar("enviar", tirar=["editar_id", "versao"], descricao_0="digitado agora", **self.antigo, **novo)
        self.assertIn("CPF ou CNPJ inválido", self.avisos(resposta))
        self.assertEqual(resposta.context["tela"]["solicitacao"]["itens"][0]["descricao"], "digitado agora")
        self.assertEqual(S.objects.count(), antes)

    def test_rascunho_guarda_e_o_envio_pede_a_correcao(self):
        self.enviar("rascunho", **self.antigo)
        self.assertEqual(self.sol.pix_cpf, "12345678900")
        self.conferir()
        self.assertEqual((self.sol.status, self.sol.pix_cpf), (S.STATUS_PENDENTE, "52998224725"))

    def test_rejeitado_pede_a_correcao_e_segue(self):
        self.sol.status = self.sol.status_gestor = S.STATUS_REJEITADO
        self.sol.pix_cpf = "12345678900"
        self.sol.save()
        self.conferir()
        self.assertEqual((self.sol.status, self.sol.pix_cpf), (S.STATUS_PENDENTE, "52998224725"))
