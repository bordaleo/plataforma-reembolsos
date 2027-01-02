from datetime import date
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlencode

from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext

from intra import documentos, situacao
from intra.formulario import MAIS_DESPESAS
from intra.models import HistoricoReembolso, ItemReembolso, TipoDespesa

from .base import BaseReembolso, PDF, S

URL = "/reembolso/"


class PedidoPelaTela(BaseReembolso):
    PELO_PIX = {"forma_pagamento": "PIX", "pix_chave": "eu@pix.example", "pix_cpf": "11144477735"}

    def dados(self, **campos):
        dados = {
            "centro_custo": "Comercial",
            "nome_gestor": self.chefe.email,
            "tipo_despesa_0": "REFEICAO",
            "cod_despesa_0": "1",
            "data_despesa_0": "2026-12-01",
            "descricao_0": "almoço",
            "valor_0": "1.234,56",
            "anexo_0": SimpleUploadedFile("nota.pdf", PDF),
            **self.PELO_PIX,
            "pix_banco": "Banco",
        }
        dados.update(campos)
        if "editar_id" in campos:
            dados["versao"] = situacao.versao(campos["editar_id"])
        return {campo: valor for campo, valor in dados.items() if valor is not None}

    def enviar(self, **campos):
        return self.entrar(self.dono).post(URL, self.dados(**campos))


class FormularioTest(PedidoPelaTela):
    def erros(self, resposta):
        return [str(m) for m in resposta.context["messages"] if m.level_tag == "error"]

    def rejeitada(self, **campos):
        return self.solicitacao(
            status=S.STATUS_REJEITADO,
            status_gestor=S.STATUS_REJEITADO,
            motivo_rejeicao_gestor="faltou a nota",
            **campos,
        )

    def test_carteira_digital_guarda_a_chave(self):
        self.enviar(
            forma_pagamento="TRANSFERENCIA", transf_banco="Carteira Digital",
            transf_carteira_digital="eu@carteira.example", transf_cpf="11144477735",
        )
        self.assertEqual(S.objects.latest("pk").transf_conta_numero, "eu@carteira.example")

    CARTEIRA = {"forma_pagamento": "TRANSFERENCIA", "transf_banco": "Carteira Digital", "transf_cpf": "11144477735"}

    def test_carteira_digital_so_e_enviada_com_a_chave(self):
        for chave, aviso in (("", "Informe a chave da carteira digital."), (" \u200b ", "Informe a chave da carteira digital."),
                             ("123456", "Isto parece o número de uma conta.")):
            for banco in ({}, {"transf_banco": "Outro", "transf_banco_outro": " carteira  digital "}):
                with self.subTest(chave=chave, banco=banco):
                    # A conta vai junto, escondida, quando a pessoa tinha escolhido outro banco antes.
                    resposta = self.enviar(**{**self.CARTEIRA, **banco}, transf_carteira_digital=chave, transf_conta_numero="98765")
                    self.assertContains(resposta, aviso)
                    self.assertFalse(S.objects.exists())

    def test_chave_comprida_e_recusada_pelo_nome_que_esta_na_tela(self):
        for campos, nome, maximo in (
            ({**self.CARTEIRA, "transf_carteira_digital": "a" * 101}, "Chave da carteira digital", 100),
            ({**self.CARTEIRA, "transf_banco": "Nubank", "transf_conta_numero": "a" * 31}, "Conta (Transferência)", 30),
        ):
            with self.subTest(nome):
                self.assertContains(self.enviar(**campos), f"{nome}: use até {maximo} caracteres.")
                self.assertFalse(S.objects.exists())
                self.enviar(**campos, acao="rascunho")
                self.assertContains(self.client.get("/meus-reembolsos/"), f"{nome}: use até {maximo} caracteres. No rascunho ficou vazio.")
                self.assertIsNone(S.objects.get().transf_conta_numero)
                S.objects.all().delete()

    def test_a_maior_chave_da_carteira_e_a_maior_conta_sao_gravadas(self):
        for banco, campo, texto in (("Carteira Digital", "transf_carteira_digital", "a" * 100), ("Nubank", "transf_conta_numero", "1" * 30)):
            with self.subTest(banco):
                campos = {**self.CONTA, "transf_banco": banco, campo: texto}
                self.enviar(**campos, acao="rascunho")
                rascunho = S.objects.get()
                self.assertEqual(rascunho.transf_conta_numero, texto)
                self.enviar(**campos, editar_id=rascunho.pk)
                rascunho.refresh_from_db()
                self.assertEqual((rascunho.status, rascunho.transf_conta_numero), (S.STATUS_PENDENTE, texto))
                url = f"/reembolso/{rascunho.pk}/editar-admin/"
                campos = self.dados(**campos, editar_id=rascunho.pk, descricao_0="jantar")
                self.entrar(self.financeiro).post(url, campos)
                rascunho.refresh_from_db()
                self.assertEqual((rascunho.itens.get().descricao, rascunho.transf_conta_numero), ("jantar", texto))
                S.objects.all().delete()

    def test_rascunho_de_carteira_digital_sem_chave_nao_guarda_a_conta_escondida(self):
        self.enviar(**self.CARTEIRA, acao="rascunho", transf_carteira_digital="", transf_conta_numero="98765")
        self.assertIsNone(S.objects.get().transf_conta_numero)

    def test_outro_banco_chamado_carteira_digital_guarda_a_chave(self):
        self.enviar(**{**self.CARTEIRA, "transf_banco": "Outro", "transf_banco_outro": "carteira digital"}, transf_carteira_digital="11988887777")
        sol = S.objects.get()
        self.assertEqual((sol.transf_banco, sol.transf_conta_numero), ("Carteira Digital", "11988887777"))

    def test_financeiro_modifica_pedido_antigo_com_a_chave_que_ja_estava_nele(self):
        for banco, chave, aceita in (("Carteira Digital", None, True), ("Carteira Digital", "123456", True), ("Nubank", "123456", False)):
            with self.subTest(banco, chave=chave):
                sol = self.solicitacao(centro_custo="Comercial", **{**self.CARTEIRA, "transf_banco": banco}, transf_conta_numero=chave)
                campos = {**self.CARTEIRA, "transf_carteira_digital": chave or "", "valor_0": "10,00", "versao": situacao.versao(sol.pk)}
                self.entrar(self.financeiro).post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(**campos))
                sol.refresh_from_db()
                self.assertEqual(sol.itens.get().descricao, "almoço" if aceita else "recibo")

    def test_dono_so_reenvia_com_uma_chave_mesmo_que_o_pedido_antigo_nao_tenha(self):
        for antiga, chave, aviso in (("123456", "123456", "Isto parece o número de uma conta."), (None, "", "Informe a chave"),
                                     ("eu@carteira.example", "", "Informe a chave")):
            with self.subTest(antiga=antiga, chave=chave):
                sol = self.rejeitada(centro_custo="Comercial", **self.CARTEIRA, transf_conta_numero=antiga)
                resposta = self.enviar(**self.CARTEIRA, transf_carteira_digital=chave, editar_id=sol.pk)
                self.assertContains(resposta, aviso)
                sol.refresh_from_db()
                self.assertEqual((sol.status, sol.transf_conta_numero, sol.itens.get().descricao), (S.STATUS_REJEITADO, antiga, "recibo"))

    def test_financeiro_nao_troca_a_chave_por_algo_que_nao_e_chave(self):
        for chave, aviso in (("", "Informe a chave"), ("123456", "Isto parece o número de uma conta.")):
            with self.subTest(chave=chave):
                sol = self.solicitacao(centro_custo="Comercial", **self.CARTEIRA, transf_conta_numero="eu@carteira.example")
                campos = {**self.CARTEIRA, "transf_carteira_digital": chave, "valor_0": "10,00", "versao": situacao.versao(sol.pk)}
                self.assertContains(self.entrar(self.financeiro).post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(**campos)), aviso)
                sol.refresh_from_db()
                self.assertEqual((sol.transf_conta_numero, sol.itens.get().descricao), ("eu@carteira.example", "recibo"))

    CONTA = {"forma_pagamento": "TRANSFERENCIA", "transf_agencia": "0001", "transf_conta_tipo": "CORRENTE",
             "transf_conta_numero": "123456", "transf_cpf": "11144477735"}
    AVISO_DO_BANCO = '<ul class="errorlist"><li>Digite o nome do banco.</li></ul>'

    def test_banco_outro_so_e_enviado_com_o_nome(self):
        """Nada digitado, espaços, o que não aparece na tela e a própria palavra são o mesmo que não dizer o nome."""
        for campo, campos in (("pix_banco", self.PELO_PIX), ("transf_banco", self.CONTA)):
            for nome in ("", "  ", "\u200b \u00a0", "Outro", " OUTRO\u200b"):
                with self.subTest(campo, nome=nome):
                    resposta = self.enviar(**campos, **{campo: "Outro", f"{campo}_outro": nome})
                    self.assertContains(resposta, self.AVISO_DO_BANCO, 2)  # um em cada forma, e só a escolhida aparece
                    self.assertFalse(S.objects.exists())
            with self.subTest(campo, nome="Banco da Vila"):
                self.enviar(**campos, **{campo: "Outro", f"{campo}_outro": "Banco da Vila"})
                self.assertEqual(getattr(S.objects.get(), campo), "Banco da Vila")
                S.objects.all().delete()

    def test_banco_outro_da_forma_que_nao_foi_escolhida_nao_impede(self):
        for campos in ({**self.PELO_PIX, "pix_banco": "Nubank", "transf_banco": "Outro"}, {**self.CONTA, "transf_banco": "Nubank", "pix_banco": "Outro"}):
            with self.subTest(campos["forma_pagamento"]):
                self.enviar(**campos)
                self.assertEqual(S.objects.latest("pk").forma_pagamento, campos["forma_pagamento"])
        self.assertEqual(S.objects.count(), 2)

    def test_sem_o_banco_o_pedido_novo_ou_rascunho_nao_e_enviado(self):
        for campo, campos in (("pix_banco", self.PELO_PIX), ("transf_banco", self.CONTA)):
            for vazio in ("", "  "):
                with self.subTest(campo, vazio=vazio):
                    campos = {"pix_banco": "", **campos, campo: vazio}
                    resposta = self.enviar(**campos)
                    self.assertEqual(self.erros(resposta), ["Selecione o banco."])
                    digitado = resposta.context["tela"]["solicitacao"]
                    self.assertEqual([digitado[c] for c in campos if c != campo], [campos[c] for c in campos if c != campo])
                    self.assertFalse(S.objects.exists())
                    self.enviar(**campos, acao="rascunho")
                    sol = S.objects.get()
                    self.assertEqual(self.erros(self.enviar(**campos, editar_id=sol.pk)), ["Selecione o banco."])
                    sol.refresh_from_db()
                    self.assertEqual(sol.status, S.STATUS_RASCUNHO)
                    self.enviar(**{**campos, campo: "Nubank"}, editar_id=sol.pk)
                    sol.refresh_from_db()
                    self.assertEqual((sol.status, getattr(sol, campo)), (S.STATUS_PENDENTE, "Nubank"))
                    S.objects.all().delete()

    def conferir_ao_lado(self, resposta, campo, aviso):
        """O aviso vem uma vez no alto e uma vez logo depois do campo, antes do campo seguinte."""
        self.assertEqual(self.erros(resposta), [aviso])
        depois = resposta.content.decode().split(f'id="{campo}"')[1].split("<label")[0]
        self.assertIn(f'<ul class="errorlist"><li>{aviso}</li></ul>', depois)

    def test_aviso_do_banco_e_da_chave_da_carteira_fica_ao_lado_do_campo(self):
        for campo, aviso, campos in (
            ("pix_banco", "Selecione o banco.", {"pix_banco": ""}),
            ("transf_banco", "Selecione o banco.", {**self.CONTA, "transf_banco": ""}),
            ("transf_carteira_digital", "Informe a chave da carteira digital.", self.CARTEIRA),
            ("transf_carteira_digital", "Informe a chave da carteira digital.", {**self.CARTEIRA, "transf_carteira_digital": "\u3164"}),
        ):
            with self.subTest(campo):
                self.conferir_ao_lado(self.enviar(**campos), campo, aviso)

    def modificar(self, sol, quem=None, **campos):
        """O que o financeiro manda ao salvar, e se foi gravado."""
        self.entrar(quem or self.financeiro)
        resposta = self.client.post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(**{
            "valor_0": "10,00", "versao": situacao.versao(sol.pk), **campos}))
        sol.refresh_from_db()
        gravou = sol.itens.get().descricao == "almoço"
        self.assertEqual(gravou, resposta.status_code == 302)
        return [] if gravou else self.erros(resposta)

    def podem_faltar(self, sol, quem=None):
        return self.entrar(quem or self.financeiro).get(f"/reembolso/{sol.pk}/editar-admin/").context["tela"]["podemFaltar"]

    def test_financeiro_modifica_sem_o_banco_so_o_pedido_que_ja_nao_tinha(self):
        for campo, campos in (("pix_banco", self.PELO_PIX), ("transf_banco", self.CONTA)):
            for antigo, erros in ((None, []), ("", []), ("Nubank", ["Selecione o banco."]), ("Outro", ["Selecione o banco."])):
                with self.subTest(campo, antigo=antigo):
                    sol = self.solicitacao(centro_custo="Comercial", **{"pix_chave": None, **campos, campo: antigo})
                    self.assertEqual(campo in self.podem_faltar(sol), not erros)
                    self.assertEqual(self.modificar(sol, **{**campos, campo: ""}), erros)
                    self.assertEqual(getattr(sol, campo) or None, antigo or None)

    def test_financeiro_diz_o_banco_ao_trocar_a_forma_e_no_proprio_pedido(self):
        sol = self.solicitacao(centro_custo="Comercial", **self.PELO_PIX)
        self.assertEqual(self.modificar(sol, **self.CONTA, transf_banco=""), ["Selecione o banco."])
        sol = self.solicitacao(centro_custo="Comercial", user=self.financeiro, **self.PELO_PIX)
        self.assertEqual(self.podem_faltar(sol), [])
        self.assertEqual(self.modificar(sol, pix_banco=""), ["Selecione o banco."])

    def test_dono_so_reenvia_pedido_antigo_com_o_banco(self):
        sol = self.rejeitada(centro_custo="Comercial", **self.PELO_PIX)
        self.assertEqual(self.entrar(self.dono).get(f"{URL}?editar={sol.pk}").context["tela"]["podemFaltar"], [])
        for banco, status in (("", S.STATUS_REJEITADO), ("Nubank", S.STATUS_PENDENTE)):
            self.enviar(pix_banco=banco, editar_id=sol.pk)
            sol.refresh_from_db()
            self.assertEqual(sol.status, status)

    AVISOS = {
        "pix_chave": "Informe a chave PIX.", "pix_cpf": "Informe o CPF/CNPJ.", "transf_agencia": "Informe a agência.",
        "transf_conta_tipo": "Selecione o tipo de conta.", "transf_conta_numero": "Informe o número da conta.",
        "transf_cpf": "Informe o CPF/CNPJ.",
    }

    def cada_campo(self):
        """(campo, dados completos da forma dele) de tudo o que a tela pede além do banco."""
        for forma in ({**self.PELO_PIX, "pix_banco": "Nubank"}, {**self.CONTA, "transf_banco": "Nubank"}):
            for campo in forma:
                if campo in self.AVISOS:
                    yield campo, forma
        yield "transf_cpf", {**self.CARTEIRA, "transf_carteira_digital": "eu@carteira.example"}

    def test_cada_dado_da_forma_escolhida_e_pedido_no_envio_e_nao_no_rascunho(self):
        for campo, campos in self.cada_campo():
            for vazio in ("", "  ", " \u200b\u00a0"):
                with self.subTest(campo, vazio=vazio, banco=campos.get("transf_banco")):
                    resposta = self.enviar(**{**campos, campo: vazio})
                    self.assertEqual(self.erros(resposta), [self.AVISOS[campo]])
                    digitado = resposta.context["tela"]["solicitacao"]
                    for outro in set(campos) - {campo, "transf_carteira_digital"}:
                        self.assertEqual(digitado[outro], campos[outro])
                    self.assertFalse(S.objects.exists())
                    self.enviar(**{**campos, campo: vazio}, acao="rascunho")
                    sol = S.objects.get()
                    self.assertEqual(self.erros(self.enviar(**{**campos, campo: vazio}, editar_id=sol.pk)), [self.AVISOS[campo]])
                    self.enviar(**campos, editar_id=sol.pk)
                    sol.refresh_from_db()
                    self.assertEqual(sol.status, S.STATUS_PENDENTE)
                    S.objects.all().delete()

    def test_cada_campo_vazio_em_cada_caminho_do_pedido(self):
        """Envio, rascunho, rascunho enviado, reenvio e Modificar; o completo passa em todos."""
        pix, conta = {**self.PELO_PIX, "pix_banco": "Nubank"}, {**self.CONTA, "transf_banco": "Nubank"}
        carteira = {**self.CARTEIRA, "transf_carteira_digital": "eu@carteira.example"}
        avisos = {
            **self.AVISOS, "pix_banco": "Selecione o banco.", "transf_banco": "Selecione o banco.",
            "transf_carteira_digital": "Informe a chave da carteira digital.",
        }
        casos = [(completo, campo) for completo in (pix, conta) for campo in completo if campo in avisos]
        casos += [(carteira, "transf_carteira_digital"), (carteira, "transf_cpf"), (pix, None), (conta, None), (carteira, None)]
        for completo, campo in casos:
            mandado = {**completo, campo: ""} if campo else completo
            antigo = {k: v for k, v in completo.items() if k != "transf_carteira_digital"}
            if completo is carteira:
                antigo["transf_conta_numero"] = carteira["transf_carteira_digital"]
            for caminho in ("envio", "rascunho", "reenvio", "modificar"):
                with self.subTest(caminho, campo=campo, forma=completo.get("transf_banco", "PIX")):
                    sol, url, mais = None, URL, {}
                    if caminho == "rascunho":
                        self.assertEqual(self.enviar(**mandado, acao="rascunho").status_code, 302)
                        sol = S.objects.latest("pk")
                        self.assertEqual(sol.status, S.STATUS_RASCUNHO)
                    elif caminho != "envio":
                        novo = self.rejeitada if caminho == "reenvio" else self.solicitacao
                        sol = novo(centro_custo="Comercial", **{"pix_chave": None, **antigo})
                    if sol:
                        anexo = sol.itens.get().anexo.name
                        mais = {"editar_id": sol.pk, **({"anexo_0": ""} if anexo else {})}
                    self.entrar(self.financeiro if caminho == "modificar" else self.dono)
                    if caminho == "modificar":
                        url = f"/reembolso/{sol.pk}/editar-admin/"
                    antes = S.objects.count()
                    resposta = self.client.post(url, self.dados(**mandado, **{"valor_0": "10,00", **mais}))
                    if not campo:
                        self.assertEqual(resposta.status_code, 302)
                        continue
                    self.conferir_ao_lado(resposta, campo, avisos[campo])
                    self.assertEqual(S.objects.count(), antes)
                    digitado = resposta.context["tela"]["solicitacao"]
                    for outro in set(completo) - {campo, "transf_carteira_digital"}:
                        self.assertEqual(digitado[outro], completo[outro])
                    if sol:
                        status = sol.status
                        sol.refresh_from_db()
                        self.assertEqual((sol.status, sol.itens.get().anexo.name), (status, anexo))

    def test_forma_sem_nenhum_dado_da_um_aviso_por_campo(self):
        nada = dict.fromkeys((*self.PELO_PIX, *self.CONTA, "pix_banco", "transf_banco"), "")
        for forma, banco, avisos in (
            ("PIX", "", ["Selecione o banco.", "Informe a chave PIX.", "Informe o CPF/CNPJ."]),
            ("TRANSFERENCIA", "", ["Selecione o banco.", "Informe a agência.", "Selecione o tipo de conta.",
                                   "Informe o número da conta.", "Informe o CPF/CNPJ."]),
            ("TRANSFERENCIA", "Carteira Digital", ["Informe a chave da carteira digital.", "Informe o CPF/CNPJ."]),
            ("", "", ["Escolha a forma de pagamento."]),
        ):
            with self.subTest(forma, banco=banco):
                self.assertEqual(self.erros(self.enviar(**{**nada, "forma_pagamento": forma, "transf_banco": banco})), avisos)

    def test_financeiro_modifica_sem_o_dado_so_o_pedido_que_ja_nao_tinha(self):
        for campo, campos in self.cada_campo():
            guardado = {**campos, "transf_conta_numero": campos.get("transf_carteira_digital") or campos.get("transf_conta_numero")}
            guardado.pop("transf_carteira_digital", None)
            for antigo in (None, "", campos[campo]):
                with self.subTest(campo, antigo=antigo, banco=campos.get("transf_banco")):
                    sol = self.solicitacao(centro_custo="Comercial", **{"pix_chave": None, **guardado, campo: antigo})
                    self.assertEqual(self.podem_faltar(sol), [] if antigo else [campo])
                    self.assertEqual(self.modificar(sol, **{**campos, campo: ""}), [self.AVISOS[campo]] if antigo else [])
                    self.assertEqual(getattr(sol, campo) or "", antigo or "")

    def test_financeiro_preenche_os_dados_ao_trocar_a_forma_ou_entre_conta_e_carteira(self):
        vazia = dict.fromkeys(self.CONTA, "") | {"forma_pagamento": "TRANSFERENCIA", "pix_chave": None}
        da_conta = [self.AVISOS[campo] for campo in ("transf_agencia", "transf_conta_tipo", "transf_conta_numero")]
        conta, carteira = {**vazia, "transf_banco": "Nubank"}, {**vazia, "transf_banco": "Carteira Digital"}
        for antigo, novo, avisos in (
            ({"forma_pagamento": "PIX", "pix_chave": None}, conta, [*da_conta, "Informe o CPF/CNPJ."]),
            (carteira, conta, da_conta), (conta, carteira, ["Informe a chave da carteira digital."]), (conta, conta, []),
            (carteira, carteira, []),
        ):
            with self.subTest(antigo.get("transf_banco"), novo=novo["transf_banco"]):
                self.assertEqual(self.modificar(self.solicitacao(centro_custo="Comercial", **antigo), **novo), avisos)

    def test_ao_trocar_a_forma_o_que_sobrou_da_outra_e_conferido_como_novo(self):
        resto_pix = {"pix_chave": "eu@pix.example", "pix_banco": "Outro", "pix_cpf": "000.000.000-00"}
        conta = {**self.CONTA, "transf_banco": "Outro", "transf_cpf": "000.000.000-00"}
        resto_conta = {k: v for k, v in conta.items() if k != "forma_pagamento"}
        carteira = {**dict.fromkeys(self.CONTA, ""), "transf_banco": "Carteira Digital", "transf_cpf": "000.000.000-00"}
        da_carteira = ["Informe a chave da carteira digital.", documentos.ERRO]
        do_banco = ["Digite o nome do banco.", documentos.ERRO]
        for forma, resto, nova, avisos in (
            ("TRANSFERENCIA", carteira, carteira, da_carteira), ("TRANSFERENCIA", resto_conta, conta, do_banco),
            ("PIX", resto_pix, resto_pix, do_banco),
        ):
            for antiga in ("", "PIX", "TRANSFERENCIA"):
                with self.subTest(antiga=antiga, nova=forma, banco=resto.get("transf_banco")):
                    guardado = {"pix_chave": None, **resto, "forma_pagamento": antiga}
                    sol = self.solicitacao(centro_custo="Comercial", **guardado)
                    erros = self.modificar(sol, **{**nova, "forma_pagamento": forma})
                    self.assertEqual(erros, [] if antiga == forma else avisos)

    def test_financeiro_mantem_a_chave_antiga_da_carteira_escrita_de_outro_jeito(self):
        """O que foi guardado antes pode ter espaço ou hífen diferente, que o envio arruma."""
        for antiga, mandada in ((" ", ""), ("\u200b", ""), ("12\u2011345", "12\u2011345"), ("12  345", "12 345")):
            with self.subTest(antiga=antiga):
                sol = self.solicitacao(centro_custo="Comercial", **self.CARTEIRA, transf_conta_numero=antiga)
                self.assertEqual(self.podem_faltar(sol), [] if mandada else ["transf_carteira_digital"])
                self.assertEqual(self.modificar(sol, **{**self.CARTEIRA, "transf_carteira_digital": mandada}), [])

    def test_dono_e_financeiro_no_proprio_pedido_preenchem_o_que_faltava(self):
        antigo = {"centro_custo": "Comercial", "pix_chave": "eu@pix.example", "pix_banco": "Banco"}
        sol = self.rejeitada(**antigo)
        self.assertEqual(self.erros(self.enviar(editar_id=sol.pk, pix_cpf="")), ["Informe o CPF/CNPJ."])
        sol = self.solicitacao(user=self.financeiro, **antigo)
        self.assertEqual(self.modificar(sol, pix_cpf=""), ["Informe o CPF/CNPJ."])

    def test_outro_erro_nao_pede_o_nome_do_banco(self):
        self.assertNotContains(self.enviar(descricao_0=""), "Digite o nome do banco.")

    def test_rascunho_com_banco_outro_guarda_o_que_foi_digitado_e_so_segue_com_o_nome(self):
        for campo, campos in (("pix_banco", self.PELO_PIX), ("transf_banco", self.CONTA)):
            for nome, gravado in (("", "Outro"), ("outro", "outro"), ("Banco da Vila", "Banco da Vila")):
                with self.subTest(campo, nome=nome):
                    campos = {**campos, campo: "Outro", f"{campo}_outro": nome}
                    self.enviar(**campos, acao="rascunho")
                    sol = S.objects.get()
                    self.assertEqual((getattr(sol, campo), sol.status), (gravado, S.STATUS_RASCUNHO))
                    self.enviar(**campos, editar_id=sol.pk)
                    sol.refresh_from_db()
                    self.assertEqual(sol.status, S.STATUS_PENDENTE if nome == "Banco da Vila" else S.STATUS_RASCUNHO)
                    S.objects.all().delete()

    def test_financeiro_modifica_pedido_antigo_sem_dizer_o_nome_do_banco_que_ja_era_outro(self):
        for campo, campos in (("pix_banco", self.PELO_PIX), ("transf_banco", self.CONTA)):
            for antigo, aceita in (("Outro", True), ("outro", True), ("Nubank", False)):
                with self.subTest(campo, antigo=antigo):
                    sol = self.solicitacao(centro_custo="Comercial", **{"pix_chave": None, **campos, campo: antigo})
                    url = f"/reembolso/{sol.pk}/editar-admin/"
                    self.entrar(self.financeiro)
                    self.assertEqual(self.client.get(url).context["tela"]["podemFaltar"], [f"{campo}_outro"] if aceita else [])
                    resposta = self.client.post(url, self.dados(**{
                        **campos, campo: "Outro", f"{campo}_outro": antigo if antigo == "outro" else "", "valor_0": "10,00",
                        "versao": situacao.versao(sol.pk)}))
                    sol.refresh_from_db()
                    self.assertEqual((sol.itens.get().descricao, getattr(sol, campo)), ("almoço" if aceita else "recibo", antigo))
                    if not aceita:
                        self.assertContains(resposta, self.AVISO_DO_BANCO)

    def test_tela_so_dispensa_a_chave_da_carteira_para_o_financeiro_e_se_o_pedido_ja_nao_tinha(self):
        for chave, dispensa in ((None, ["transf_carteira_digital"]), ("ana@example.test", [])):
            with self.subTest(chave=chave):
                sol = self.rejeitada(centro_custo="Comercial", **{"pix_chave": None, **self.CARTEIRA}, transf_conta_numero=chave)
                for quem, url, certo in (
                    (self.financeiro, f"/reembolso/{sol.pk}/editar-admin/", dispensa), (self.dono, f"{URL}?editar={sol.pk}", []),
                ):
                    self.assertEqual(self.entrar(quem).get(url).context["tela"]["podemFaltar"], certo)

    def test_dono_so_reenvia_pedido_antigo_com_o_nome_do_banco(self):
        sol = self.rejeitada(centro_custo="Comercial", **{"pix_chave": None, **self.CONTA}, transf_banco="Outro")
        tela = self.entrar(self.dono).get(f"{URL}?editar={sol.pk}").context["tela"]
        self.assertEqual(tela["podemFaltar"], [])
        for nome, status in (("", S.STATUS_REJEITADO), ("Banco da Vila", S.STATUS_PENDENTE)):
            self.enviar(**self.CONTA, transf_banco="Outro", transf_banco_outro=nome, editar_id=sol.pk)
            sol.refresh_from_db()
            self.assertEqual(sol.status, status)

    def test_so_a_escolha_da_forma_torna_os_bancos_obrigatorios(self):
        resposta = self.entrar(self.dono).get(URL)
        for campo in ("pix_banco", "transf_banco"):
            self.assertContains(resposta, f'id="{campo}" class="form-control">')

    def test_envia_pedido(self):
        resposta = self.enviar()
        sol = S.objects.get()
        self.assertRedirects(resposta, f"/reembolso/{sol.pk}/enviado/")
        self.assertEqual(str(sol.valor_total), "1234.56")
        self.assertEqual(sol.itens.count(), 1)
        self.assertEqual(mail.outbox[0].to, [self.chefe.email])

    def test_rascunho_enviado_pela_primeira_vez_tambem_mostra_o_recibo(self):
        self.enviar(acao="rascunho")
        sol = S.objects.get()
        self.assertRedirects(self.enviar(acao="enviar", editar_id=sol.pk), f"/reembolso/{sol.pk}/enviado/")
        self.assertEqual(S.objects.count(), 1)

    def test_reenvio_volta_para_meus_reembolsos(self):
        sol = self.rejeitada()
        self.assertRedirects(self.enviar(editar_id=sol.pk), "/meus-reembolsos/")

    def test_erro_nao_grava_nada(self):
        casos = {
            "sem centro de custo": {"centro_custo": ""},
            "sem item": {"valor_0": ""},
            "sem descrição": {"descricao_0": ""},
            "sem comprovante": {"anexo_0": None},
            "cpf incompleto": {"forma_pagamento": "PIX", "pix_cpf": "123"},
            "gestor inválido": {"nome_gestor": "abc"},
            "gestor é quem pediu": {"nome_gestor": self.dono.email},
            "sem gestor": {"nome_gestor": ""},
            "sem banco": {"pix_banco": ""},
            "sem chave": {"pix_chave": ""},
            "sem cpf": {"pix_cpf": ""},
            "sem forma de pagamento": {"forma_pagamento": ""},
            "forma de pagamento fora da lista": {"forma_pagamento": "CHEQUE"},
        }
        for nome, campos in casos.items():
            with self.subTest(nome):
                resposta = self.enviar(**campos)
                self.assertEqual(resposta.status_code, 200)
                self.assertEqual(len([m for m in resposta.context["messages"] if m.level_tag == "error"]), 1)
                self.assertFalse(S.objects.exists())
                self.assertEqual(mail.outbox, [])

    def test_erro_no_reenvio_preserva_o_pedido_rejeitado(self):
        sol = self.rejeitada()
        self.enviar(editar_id=sol.pk, descricao_0="")
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_REJEITADO)
        self.assertEqual(sol.itens.get().descricao, "recibo")

    def test_reenvio_guarda_o_motivo_da_rejeicao_no_historico(self):
        sol = self.rejeitada()
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.motivo_rejeicao_gestor), (S.STATUS_PENDENTE, ""))
        historico = HistoricoReembolso.objects.get(solicitacao=sol).descricao
        self.assertIn("Motivo da rejeição pelo gestor: faltou a nota. Alterações", historico)

    def test_erro_do_financeiro_preserva_os_itens(self):
        sol = self.aprovada()
        self.entrar(self.financeiro).post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(anexo_0=None))
        self.assertEqual(sol.itens.get().descricao, "recibo")
        sol.refresh_from_db()
        self.assertEqual(sol.valor_total, 10)

    def test_guarda_os_quilometros(self):
        TipoDespesa.objects.update_or_create(codigo="DESLOCAMENTO", defaults={"nome": "Carro", "exige_km": True})
        self.enviar(tipo_despesa_0="DESLOCAMENTO", km_0="12,5")
        self.assertEqual(S.objects.get().itens.get().km, Decimal("12.50"))

    def test_tipo_com_comprovante_opcional(self):
        TipoDespesa.objects.create(codigo="GORJETA", nome="Gorjeta", anexo_opcional=True)
        self.enviar(tipo_despesa_0="GORJETA", anexo_0=None)
        self.assertEqual(S.objects.get().itens.count(), 1)

    def test_nao_edita_pedido_de_outra_pessoa(self):
        sol = self.rejeitada(user=self.colega)
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual(sol.status, S.STATUS_REJEITADO)
        self.assertEqual(S.objects.count(), 1)

    def test_rascunho_sem_gestor_nem_forma_de_pagamento_so_e_enviado_com_os_dois(self):
        self.enviar(acao="rascunho", nome_gestor="", forma_pagamento="")
        sol = S.objects.get()
        resposta = self.enviar(editar_id=sol.pk, nome_gestor="", forma_pagamento="")
        self.assertContains(resposta, "Informe o e-mail do gestor que vai aprovar.")
        self.assertContains(resposta, "Escolha a forma de pagamento.")
        self.enviar(editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.gestor), (S.STATUS_PENDENTE, self.chefe))

    def test_financeiro_modifica_pedido_antigo_sem_forma_de_pagamento(self):
        for antiga in (None, "CHEQUE"):
            with self.subTest(antiga):
                sol = self.solicitacao(centro_custo="Comercial", forma_pagamento=antiga)
                campos = {"valor_0": "10,00", "versao": situacao.versao(sol.pk), "forma_pagamento": "OUTRA"}
                url = f"/reembolso/{sol.pk}/editar-admin/"
                resposta = self.entrar(self.financeiro).post(url, self.dados(**campos))
                self.assertContains(resposta, "Escolha a forma de pagamento.")
                self.assertRedirects(
                    self.client.post(url, self.dados(**campos | {"forma_pagamento": antiga or ""})),
                    "/ultimos-reembolsos/", fetch_redirect_response=False,
                )
                self.assertEqual(sol.itens.get().descricao, "almoço")

    def test_so_numero_curto_diz_a_linha(self):
        for sufixo in ("9" * 7, "9" * 5000, "\u0663"):
            with self.subTest(sufixo[:8]):
                corpo = urlencode({**self.dados(anexo_0=None, acao="rascunho"), f"valor_{sufixo}": "5,00"})
                self.entrar(self.dono).post(URL, corpo, content_type="application/x-www-form-urlencoded")
                self.assertEqual(S.objects.latest("pk").itens.get().valor, Decimal("1234.56"))
        self.enviar(acao="rascunho", valor_999999="5,00")
        self.assertEqual(S.objects.latest("pk").itens.count(), 2)


class MuitasDespesasTest(PedidoPelaTela):
    """O pedido vai até um número de despesas. O pedido antigo que já passa dele não cresce."""

    def linhas(self, quantas, comprovante=True):
        """Como a tela manda: todos os campos de cada linha, e o de arquivo mesmo vazio."""
        campos = {}
        for i in range(quantas):
            campos |= {
                f"tipo_despesa_{i}": "PASSAGENS", f"cod_despesa_{i}": "1", f"cod_despesa_outro_{i}": "",
                f"data_despesa_{i}": "2026-12-01", f"descricao_{i}": f"gasto {i + 1}", f"valor_{i}": "1,00", f"km_{i}": "",
                f"remover_anexo_{i}": "1", f"anexo_{i}": SimpleUploadedFile(f"{i}.pdf", PDF) if comprovante else "",
            }
        return campos

    def antigo(self, quantas, **campos):
        sol = self.solicitacao(valor_total=quantas, centro_custo="Comercial", **campos)
        sol.itens.all().delete()
        ItemReembolso.objects.bulk_create(
            ItemReembolso(
                solicitacao=sol, tipo_despesa="PASSAGENS", cod_despesa="1", descricao=f"gasto {i + 1}", valor=1,
                data_despesa=date(2026, 12, 1),
            ) for i in range(quantas)
        )
        return sol

    def recusou(self, resposta, maximo, quantas):
        frase = f"Este pedido aceita até {maximo} despesas. Coloque as outras em um novo pedido."
        self.assertContains(resposta, frase)
        tela = resposta.context["tela"]
        self.assertEqual((tela["maisDespesas"], tela["avisoDeDespesas"]), (maximo, frase))
        digitadas = tela["solicitacao"]["itens"]
        self.assertEqual([i["descricao"] for i in digitadas], [f"gasto {n + 1}" for n in range(quantas)])
        self.assertEqual({i["valor"] for i in digitadas}, {1.0})

    def test_cabem_todas_com_comprovante(self):
        for acao in ("rascunho", "enviar"):
            with self.subTest(acao):
                self.enviar(acao=acao, **self.linhas(MAIS_DESPESAS))
                sol = S.objects.latest("pk")
                self.assertEqual(sol.itens.exclude(anexo="").count(), MAIS_DESPESAS)
        self.assertEqual((S.objects.count(), sol.status), (2, S.STATUS_PENDENTE))

    def test_uma_a_mais_volta_com_o_que_foi_digitado(self):
        for acao in ("rascunho", "enviar"):
            for comprovante in (True, False):
                with self.subTest(acao, comprovante=comprovante):
                    quantas = MAIS_DESPESAS + 1
                    with patch("intra.comprovantes.erro_do_arquivo") as abrir:
                        self.recusou(self.enviar(acao=acao, **self.linhas(quantas, comprovante)), MAIS_DESPESAS, quantas)
                    abrir.assert_not_called()
        self.assertFalse(S.objects.exists())

    def test_pedido_antigo_com_mais_continua_editavel_sem_crescer(self):
        antes = MAIS_DESPESAS + 39  # o maior que dava para gravar sem o limite
        rejeitado = {"status": S.STATUS_REJEITADO, "status_gestor": S.STATUS_REJEITADO}
        for quem, acao, situacao_antes in (
            (self.dono, "enviar", rejeitado), (self.dono, "rascunho", rejeitado), (self.financeiro, "enviar", {}),
        ):
            with self.subTest(acao, quem=quem.username):
                sol = self.antigo(antes, **situacao_antes)
                url = URL if quem == self.dono else f"/reembolso/{sol.pk}/editar-admin/"
                self.entrar(quem)
                for quantas in (antes + 1, antes):
                    campos = self.linhas(quantas, comprovante=False) | {"descricao_0": "gasto 1" if quantas > antes else "trocado"}
                    resposta = self.client.post(url, self.dados(editar_id=sol.pk, acao=acao, anexo_0=None, **{
                        campo: valor for campo, valor in campos.items() if campo != "anexo_0"
                    }))
                    if quantas > antes:
                        self.recusou(resposta, antes, quantas)
                        self.assertEqual(sol.itens.first().descricao, "gasto 1")
                self.assertEqual(resposta.status_code, 302)
                self.assertEqual((sol.itens.count(), sol.itens.first().descricao), (antes, "trocado"))

    def test_salvar_so_confere_o_comprovante_que_saiu(self):
        sol = self.antigo(4)
        for item in sol.itens.all():
            item.anexo.save("recibo.pdf", ContentFile(PDF))
        nomes = list(sol.itens.values_list("anexo", flat=True))
        onde = sol.itens.first().anexo.storage
        outro = self.solicitacao()
        outro.itens.update(anexo=nomes[1])
        sem_troca = {campo: valor for campo, valor in self.linhas(4, comprovante=False).items() if "anexo" not in campo}
        self.entrar(self.financeiro)
        for tirados in ((), (0, 1)):
            with self.subTest(tirados), CaptureQueriesContext(connection) as consultas, \
                    self.captureOnCommitCallbacks(execute=True):
                resposta = self.client.post(f"/reembolso/{sol.pk}/editar-admin/", self.dados(
                    editar_id=sol.pk, anexo_0=None, **sem_troca, **{f"remover_anexo_{i}": "1" for i in tirados},
                ))
            self.assertEqual(resposta.status_code, 302)
            conferidos = [c for c in consultas.captured_queries if 'WHERE "intra_itemreembolso"."anexo" = ' in c["sql"]]
            self.assertEqual(len(conferidos), len(tirados))
        self.assertEqual([onde.exists(nome) for nome in nomes], [False, True, True, True])
        self.assertEqual(list(sol.itens.values_list("anexo", flat=True)), ["", "", *nomes[2:]])

    def test_a_tela_nova_sabe_o_limite(self):
        self.assertEqual(self.entrar(self.dono).get(URL).context["tela"]["maisDespesas"], 100)
