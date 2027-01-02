"""Para onde vai o dinheiro: o que conta como mudança, o que fica no histórico e o que sai no documento."""
from datetime import datetime, timezone as fuso
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from intra import assinaturas, privacidade, situacao
from intra.models import HistoricoReembolso, ItemReembolso, PerfilSolicitante
from intra.pdf_folha import gerar_folha
from intra.pedido_assinatura import _enviar_docusign_para_solicitacao

from .base import S, BaseReembolso
from .test_edicao_do_financeiro import APROVADO, REJEITADO, ComFinanceiro
from .test_retorno_ao_gestor import Itens

PIX = {"forma_pagamento": "PIX", "pix_chave": "PIX-SECRETA", "pix_banco": "Banco", "pix_cpf": "529.982.247-25"}
CONTA = {
    "forma_pagamento": "TRANSFERENCIA", "transf_banco": "Banco A", "transf_agencia": "1234",
    "transf_conta_tipo": "CORRENTE", "transf_conta_numero": "555-1", "transf_cpf": "529.982.247-25",
}
CARTEIRA = {
    "forma_pagamento": "TRANSFERENCIA", "transf_banco": "Carteira Digital", "transf_conta_numero": "chave-1",
    "transf_carteira_digital": "chave-1", "transf_cpf": "529.982.247-25",
}
SEM_PIX = dict.fromkeys(("pix_chave", "pix_banco", "pix_cpf"))
COMPRIDA = "m" * 83 + "@carteira.example"  # as 100 letras que cabem


def do_banco(campos):
    return {**SEM_PIX, **{campo: valor for campo, valor in campos.items() if campo != "transf_carteira_digital"}}


class MudancaDoDestinoTest(Itens, ComFinanceiro):
    MUDANCAS = [
        (PIX, {"pix_chave": "OUTRA-CHAVE"}, "chave PIX"),
        (PIX, {"pix_banco": "Banco Z", "pix_cpf": "11144477735"}, "banco, CPF/CNPJ"),
        (CONTA, {"transf_agencia": "9999", "transf_conta_numero": "777-7"}, "agência, conta"),
        (CONTA, {"transf_conta_tipo": "POUPANCA"}, "tipo de conta"),
        (CARTEIRA, {"transf_carteira_digital": "chave-2"}, "conta"),
    ]

    def conferir_historico(self, registro, nomes, quem):
        self.assertEqual(registro.usuario, quem)
        self.assertIn(f"Destino do pagamento mudou ({nomes})", registro.descricao)
        for segredo in ("SECRETA", "OUTRA-CHAVE", "Banco Z", "111", "9999", "777-7", "555-1", "chave-"):
            self.assertNotIn(segredo, registro.descricao)

    def test_reenvio_que_so_corrige_o_destino_segue_para_o_financeiro(self):
        for atual, campos, nomes in self.MUDANCAS:
            with self.subTest(nomes, atual=atual["transf_banco"] if "transf_banco" in atual else "PIX"):
                sol = self.solicitacao(**{
                    **do_banco(atual), "status": REJEITADO, "status_gestor": APROVADO, "status_gestor_admin": REJEITADO,
                    "aprovado_por_gestor": self.chefe, "aprovado_em_gestor": timezone.now(),
                })
                dados = self.tela(sol, editar_id=sol.pk, acao="enviar", **{**atual, **campos})
                resposta = self.entrar(self.dono).post(reverse("intra:reembolso"), dados, follow=True)
                self.assertContains(resposta, "reenviada com sucesso")
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor_admin")
                self.conferir_historico(sol.historico.get(), nomes, self.dono)

    def test_financeiro_que_muda_o_destino_fica_no_historico(self):
        for atual, campos, nomes in self.MUDANCAS:
            with self.subTest(nomes):
                sol = self.aprovada(**do_banco(atual))
                self.salvar(sol, **{**atual, **campos})
                self.conferir_historico(sol.historico.get(), nomes, self.financeiro)

    def test_troca_de_letra_no_cnpj_e_mudanca_de_destino(self):
        for atual, campo in ((PIX, "pix_cpf"), (CONTA, "transf_cpf")):
            with self.subTest(campo):
                sol = self.aprovada(**do_banco({**atual, campo: "12.ABC.345/01DE-35"}))
                self.salvar(sol, **{**atual, campo: "12abc34501de35"})
                self.assertNotIn("Destino", sol.historico.first().descricao)
                self.salvar(sol, **{**atual, campo: "12.ABN.345/01DE-35"})
                self.assertTrue(sol.historico.filter(descricao__contains="Destino do pagamento mudou (CPF/CNPJ)").exists())

    def test_chave_copiada_e_gravada_como_vai_aparecer_no_documento(self):
        copiada, certa = " ana\u2011lima@example.test\u200b", "ana-lima@example.test"
        for tela, campo in (({**PIX, "pix_chave": copiada}, "pix_chave"),
                            ({**CARTEIRA, "transf_carteira_digital": copiada}, "transf_conta_numero")):
            sol = self.aprovada(**do_banco(PIX))
            self.salvar(sol, **tela)
            self.assertEqual(getattr(sol, campo), certa)
        for tela, campo in ((
            {"forma_pagamento": "PIX", "chave_pix": copiada, "banco_pix_select": "Nubank", "banco_pix": "Nubank",
             "cpf_pix": "529.982.247-25"}, "chave_pix"), (
            {"forma_pagamento": "TRANSFERENCIA", "banco_transf_select": "Carteira Digital", "banco": "Carteira Digital",
             "agencia": "0001", "conta_tipo": "CORRENTE", "conta_numero": "0", "carteira_digital": copiada, "cpf_transferencia": "529.982.247-25"}, "conta_numero")):
            for url, mais in (("/meu-perfil/", {"editar_pagamento": "1"}),
                              ("/completar-cadastro/", {"nome_solicitante": "Dono", "tipo_pessoa": "PF"})):
                with self.subTest(url, campo=campo):
                    PerfilSolicitante.objects.filter(user=self.dono).update(
                        forma_pagamento="PIX", chave_pix="" if "completar" in url else "velha", conta_numero="")
                    self.entrar(self.dono).post(url, {**tela, **mais})
                    self.assertEqual(getattr(PerfilSolicitante.objects.get(user=self.dono), campo), certa)

    def test_abrir_e_salvar_nao_conta_como_mudanca(self):
        for atual in (PIX, CONTA, CARTEIRA):
            with self.subTest(atual):
                # O CPF guardado sem pontos volta da tela com pontos.
                sol = self.aprovada(**{
                    campo: valor and valor.replace(".", "").replace("7-25", "725") for campo, valor in do_banco(atual).items()
                })
                self.salvar(sol, **atual)
                self.assertNotIn("Alterações", sol.historico.get().descricao)

    def test_campo_escondido_da_outra_forma_nao_e_guardado_nem_conta(self):
        casos = [
            (PIX, CONTA, ("transf_banco", "transf_agencia", "transf_conta_numero", "transf_cpf")),
            (CONTA, PIX, ("pix_chave", "pix_banco", "pix_cpf")),
            (CARTEIRA, {"transf_agencia": "1234", "transf_conta_tipo": "CORRENTE"}, ("transf_agencia", "transf_conta_tipo")),
        ]
        for atual, escondidos, vazios in casos:
            with self.subTest(atual["forma_pagamento"]):
                sol = self.aprovada(**do_banco(atual))
                self.salvar(sol, **{**escondidos, **atual})
                self.assertEqual([getattr(sol, campo) for campo in vazios], [None] * len(vazios))
                self.assertNotIn("Alterações", sol.historico.get().descricao)

    def test_tirar_o_escondido_de_pedido_antigo_nao_derruba_a_assinatura(self):
        sol = self.aprovada(**{**PIX, **CONTA, "forma_pagamento": "PIX"}, aprovado_por_gestor=self.chefe)
        self.pagar(sol)
        doc = assinaturas.preparar(sol)
        self.salvar(sol, **PIX)
        self.assertIsNone(sol.transf_conta_numero)
        self.assertEqual(assinaturas.documento_atual(sol), doc)
        self.salvar(sol, **{**PIX, "pix_chave": "OUTRA"})
        self.assertNotEqual(assinaturas.documento_atual(sol), doc)

    def test_rascunho_sem_forma_guarda_o_que_foi_digitado(self):
        dados = self.tela(self.solicitacao(), acao="rascunho", **{**CONTA, "forma_pagamento": ""})
        self.entrar(self.dono).post(reverse("intra:reembolso"), dados)
        rascunho = S.objects.get(status=S.STATUS_RASCUNHO)
        self.assertEqual((rascunho.pix_chave, rascunho.transf_conta_numero), ("PIX-SECRETA", "555-1"))


class FolhaTest(BaseReembolso):
    def texto(self, sol):
        return "\n".join(pagina.extract_text() for pagina in PdfReader(BytesIO(gerar_folha(sol))).pages)

    def test_so_mostra_o_destino_que_esta_no_pedido(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="CHAVE-DO-CADASTRO")
        texto = self.texto(self.solicitacao(**do_banco(CONTA)))
        self.assertIn("Conta: 555-1", texto)
        self.assertNotIn("PIX", texto)
        self.assertNotIn(self.dono.email, texto)
        self.assertIn("PIX: -", self.texto(self.solicitacao(pix_chave=None)))
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="")
        antigo = self.solicitacao(forma_pagamento=None, pix_chave=None)
        self.assertIn("PIX: -", self.texto(S.objects.get(pk=antigo.pk)))

    def test_cnpj_de_quem_recebe_so_se_omite_se_for_o_mesmo(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(tipo_pessoa="PJ", cnpj="12.ABC.345/01DE-35")
        for cnpj, aparece in (("12abc34501de35", False), ("12.ABN.345/01DE-35", True)):
            sol = self.solicitacao(user=get_user_model().objects.get(pk=self.dono.pk), pix_cpf=cnpj)
            self.assertEqual("CPF/CNPJ:" in self.texto(sol), aparece, cnpj)

    def test_a_data_e_a_de_brasilia(self):
        sol = self.solicitacao()
        S.objects.filter(pk=sol.pk).update(criado_em=datetime(2027, 1, 1, 1, 30, tzinfo=fuso.utc))
        sol.refresh_from_db()
        for sem_itens in (False, True):
            texto = self.texto(sol)
            self.assertIn(f"N° {sol.pk:02d}/2026", texto)
            self.assertIn("31 de dezembro de 2026", texto)
            self.assertIn("31/12/2026", texto)
            self.assertNotIn("2027", texto)
            sol.itens.all().delete()

    def test_a_conta_nunca_fica_embaixo_das_orientacoes(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(tipo_pessoa="PJ", cnpj="11222333000181")
        sol = self.solicitacao(**do_banco(CONTA))
        for total in range(1, 90):
            alturas = {}
            pagina = PdfReader(BytesIO(gerar_folha(sol))).pages[-1]
            pagina.extract_text(visitor_text=lambda t, cm, tm, *_: alturas.setdefault(t.strip()[:6], tm[5]))
            self.assertGreater(alturas["Conta:"], alturas["ORIENT"] + 10, total)
            self.assertGreater(alturas["Assina"], 30, total)
            ItemReembolso.objects.create(
                solicitacao=sol, tipo_despesa="X", valor=1, descricao="almoço com a equipe " * (total % 4 * 3),
            )

    def test_o_nome_do_gestor_e_o_de_quem_assina(self):
        """O financeiro decidiu no lugar do gestor indicado."""
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.financeiro)
        assina = assinaturas.signatarios(sol)[1]
        self.assertEqual(assina["user_id"], self.financeiro.pk)
        texto = self.texto(sol)
        self.assertIn(f"Assinatura — {assina['nome']}", texto)
        self.assertNotIn("Assinatura — Chefe", texto)


    def test_quem_fez_o_pedido_nunca_assina_como_gestor(self):
        sol = self.aprovada(pago=True, aprovado_por_gestor=self.dono)
        S.objects.filter(pk=sol.pk).update(gestor=self.chefe)
        sol.refresh_from_db()
        self.assertEqual(assinaturas.signatarios(sol)[1]["user_id"], self.chefe.pk)
        S.objects.filter(pk=sol.pk).update(gestor=self.dono)
        sol.refresh_from_db()
        self.assertIsNone(assinaturas.signatarios(sol)[1]["user_id"])

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_docusign_vai_para_quem_aprovou(self):
        sol = self.aprovada(pago=True, aprovado_por_gestor=self.financeiro)
        with patch("intra.pedido_assinatura.enviar_documento_para_assinatura", return_value={"envelopeId": "e"}) as enviar:
            self.assertEqual(_enviar_docusign_para_solicitacao(sol), ("ok", None))
        self.assertEqual(enviar.call_args.kwargs["email_gestor"], self.financeiro.email)
        self.assertEqual(enviar.call_args.kwargs["nome_gestor"], "Financeiro")

    def test_carteira_digital_mostra_a_chave_e_o_cpf(self):
        sol = self.solicitacao()
        S.objects.filter(pk=sol.pk).update(**{**SEM_PIX, **do_banco(CARTEIRA)})
        sol.refresh_from_db()
        texto = self.texto(sol)
        self.assertIn("chave-1", texto)
        self.assertIn("529.982.247-25", texto)


    def test_chave_comprida_da_carteira_sai_inteira_em_mais_de_uma_linha(self):
        sol = self.solicitacao()
        S.objects.filter(pk=sol.pk).update(**{**SEM_PIX, **do_banco({**CARTEIRA, "transf_conta_numero": COMPRIDA})})
        texto = self.texto(S.objects.get(pk=sol.pk))
        self.assertNotIn(COMPRIDA, texto)
        self.assertIn(COMPRIDA, "".join(texto.split()))

    def test_pedido_antigo_sem_forma_usa_a_chave_da_carteira_do_cadastro(self):
        sol = self.solicitacao(forma_pagamento=None, pix_chave=None)
        conta = {"forma_pagamento": "TRANSFERENCIA", "chave_pix": "", "banco_pix": "", "cpf_pix": "", "banco": "Carteira Digital",
                 "conta_numero": "ana@carteira.example", "cpf_transferencia": "529.982.247-25"}
        PerfilSolicitante.objects.filter(user=self.dono).update(**conta)
        texto = self.texto(S.objects.get(pk=sol.pk))
        for trecho in ("Chave (E-mail, CPF ou Telefone): ana@carteira.example", "Banco: Carteira Digital", "529.982.247-25"):
            self.assertIn(trecho, texto)
        for trecho in ("PIX:", "Agência:", "Conta:"):
            self.assertNotIn(trecho, texto)
        PerfilSolicitante.objects.filter(user=self.dono).update(forma_pagamento="PIX", chave_pix="pix@example.test")
        self.assertIn("PIX: pix@example.test", self.texto(S.objects.get(pk=sol.pk)))


class CarteiraNoCadastroTest(BaseReembolso):
    """Os três formulários que gravam os dados de pagamento, com o que a tela manda de verdade."""

    VELHA = {"agencia": "0001", "conta_tipo": "CORRENTE", "conta_numero": "123456"}

    def setUp(self):
        super().setUp()
        self.telas = (
            (self.dono, "/completar-cadastro/", {"nome_solicitante": "Dono", "tipo_pessoa": "PF"}),
            (self.dono, reverse("intra:meu_perfil"), {"editar_pagamento": "1"}),
            (self.financeiro, reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {"editar_pagamento": "1"}),
        )

    def perfil(self, **campos):
        vazio = dict.fromkeys(("chave_pix", "banco_pix", "cpf_pix", "agencia", "conta_tipo", "conta_numero"), "")
        PerfilSolicitante.objects.filter(user=self.dono).update(**{
            **vazio, "forma_pagamento": "TRANSFERENCIA", "banco": "Carteira Digital", "cpf_transferencia": "529.982.247-25", **campos})
        return self.gravado()

    def gravado(self):
        return PerfilSolicitante.objects.get(user=self.dono)

    def mandar(self, tela, chave, **campos):
        quem, url, mais = tela
        return self.entrar(quem).post(url, {
            "forma_pagamento": "TRANSFERENCIA", "banco_transf_select": "Carteira Digital", "banco": "Carteira Digital",
            "agencia": "", "conta_tipo": "", "conta_numero": "", "carteira_digital": chave, "cpf_transferencia": "529.982.247-25",
            "chave_pix": "", "banco_pix_select": "", "banco_pix": "", "cpf_pix": "", **mais, **campos})

    def antes(self, tela):
        """Quem completa o cadastro ainda não tem nada; nas outras telas, a pessoa recebe em outro banco."""
        if "completar" in tela[1]:
            return self.perfil(forma_pagamento="", banco="", cpf_transferencia=""), {}
        return self.perfil(banco="Nubank", **self.VELHA), self.VELHA

    def test_grava_a_chave_e_libera_a_plataforma(self):
        for tela in self.telas:
            for banco in ({}, {"banco_transf_select": "Outro", "banco": " carteira  digital"}):
                with self.subTest(tela[1], **banco):
                    _, escondidos = self.antes(tela)
                    self.mandar(tela, " ana@carteira.example\u200b", **escondidos, **banco)
                    perfil = self.gravado()
                    self.assertEqual((perfil.banco, perfil.conta_numero, perfil.agencia, perfil.conta_tipo),
                                     ("Carteira Digital", "ana@carteira.example", "", ""))
                    self.assertTrue(perfil.dados_completos)
                    self.assertEqual(self.entrar(self.dono).get("/reembolso/").status_code, 200)

    def test_sem_a_chave_nada_muda_e_o_aviso_fica_no_campo(self):
        for tela in self.telas:
            for chave, aviso in (("", "Informe a chave"), (" \u200b ", "Informe a chave"), ("12.345-6", "parece o número de uma conta"),
                                 ("98888-7777", "parece o número de uma conta"), ("a" * 101, "use até 100 caracteres")):
                with self.subTest(tela[1], chave=chave):
                    antes, escondidos = self.antes(tela)
                    resposta = self.mandar(tela, chave, **escondidos)
                    self.assertEqual(list(resposta.context["form"].errors), ["carteira_digital"])
                    self.assertIn(aviso, resposta.context["form"].errors["carteira_digital"][0])
                    self.assertContains(resposta, f'name="carteira_digital" value="{chave}"' if chave.strip(" \u200b") else "Informe a chave")
                    depois = self.gravado()
                    self.assertEqual((depois.banco, depois.conta_numero), (antes.banco, antes.conta_numero))

    def test_quem_recebe_por_pix_nao_precisa_da_chave_da_carteira_que_ficou_escolhida(self):
        for tela in self.telas:
            with self.subTest(tela[1]):
                self.antes(tela)
                self.mandar(tela, "", forma_pagamento="PIX", chave_pix="ana@pix.example", banco_pix_select="Nubank",
                            banco_pix="Nubank", cpf_pix="529.982.247-25")
                perfil = self.gravado()
                self.assertEqual((perfil.forma_pagamento, perfil.chave_pix, perfil.banco, perfil.conta_numero),
                                 ("PIX", "ana@pix.example", "", ""))

    def test_telefone_com_ddd_cpf_e_email_comprido_servem_de_chave(self):
        for chave in ("(11) 8888-7777", "+55 11 98888-7777", "529.982.247-25", COMPRIDA):
            with self.subTest(chave):
                self.perfil(conta_numero="antiga@carteira.example")
                self.mandar(self.telas[1], chave)
                self.assertEqual(self.gravado().conta_numero, chave)

    def test_outro_banco_continua_pedindo_agencia_tipo_e_conta(self):
        for tela in self.telas:
            with self.subTest(tela[1]):
                self.antes(tela)
                resposta = self.mandar(tela, "ana@carteira.example", banco_transf_select="Nubank", banco="Nubank")
                self.assertEqual(set(resposta.context["form"].errors), {"agencia", "conta_tipo", "conta_numero"})

    def test_conta_de_banco_continua_com_30_letras(self):
        for tela in self.telas:
            for conta, cabe in (("1" * 31, False), ("1" * 30, True)):
                with self.subTest(tela[1], letras=len(conta)):
                    self.antes(tela)
                    resposta = self.mandar(
                        tela, "", banco_transf_select="Nubank", banco="Nubank", agencia="1", conta_tipo="CORRENTE", conta_numero=conta)
                    if not cabe:
                        self.assertEqual(list(resposta.context["form"].errors), ["conta_numero"])
                        self.assertContains(resposta, 'name="conta_numero"')
                        self.assertEqual(resposta.context["form"]["conta_numero"].field.widget.attrs["maxlength"], "30")
                    self.assertEqual(self.gravado().conta_numero == conta, cabe)

    def test_a_tela_abre_com_a_chave_no_campo_dela_e_a_conta_vazia(self):
        self.perfil(conta_numero="ana@carteira.example")
        for quem, url, _ in self.telas[1:]:
            with self.subTest(url):
                form = self.entrar(quem).get(url).context["form"]
                self.assertEqual((form["carteira_digital"].value(), form["conta_numero"].value()), ("ana@carteira.example", ""))
                self.assertContains(self.client.get(url), 'name="carteira_digital" value="ana@carteira.example"')

    PELO_PIX = {"forma_pagamento": "PIX", "chave_pix": "ana@pix.example", "cpf_pix": "529.982.247-25"}

    def test_banco_outro_so_e_gravado_com_o_nome(self):
        """Nada digitado, espaços, o que não aparece na tela e a própria palavra são o mesmo que não dizer o nome."""
        for tela in self.telas:
            for campo, campos in (("banco_pix", self.PELO_PIX), ("banco", self.VELHA)):
                for nome, grava in (("", False), ("  ", False), ("\u200b \u00a0", False), ("Outro", False), (" OUTRO\u200b", False),
                                    ("Banco da Vila", True)):
                    with self.subTest(tela[1], campo=campo, nome=nome):
                        antes, _ = self.antes(tela)
                        escolha = "banco_pix_select" if campo == "banco_pix" else "banco_transf_select"
                        resposta = self.mandar(tela, "", **{**campos, escolha: "Outro", campo: nome})
                        if grava:
                            self.assertEqual(getattr(self.gravado(), campo), nome)
                            continue
                        self.assertEqual(resposta.context["form"].errors, {campo: ["Digite o nome do banco."]})
                        self.assertContains(resposta, "<li>Digite o nome do banco.</li>", 1)
                        depois = self.gravado()
                        self.assertEqual((depois.forma_pagamento, depois.banco, depois.banco_pix), (antes.forma_pagamento, antes.banco, ""))

    def test_vale_o_banco_escolhido_na_lista_e_nao_o_do_campo_escondido(self):
        for tela in self.telas:
            for campo, escolha, campos in (("banco_pix", "banco_pix_select", self.PELO_PIX), ("banco", "banco_transf_select", self.VELHA)):
                with self.subTest(tela[1], campo=campo):
                    self.antes(tela)
                    self.mandar(tela, "", **{**campos, escolha: "Nubank", campo: "Bradesco"})
                    perfil = self.gravado()
                    self.assertEqual((perfil.forma_pagamento, getattr(perfil, campo)), (campos.get("forma_pagamento", "TRANSFERENCIA"), "Nubank"))

    def test_banco_outro_da_forma_que_nao_foi_escolhida_nao_impede(self):
        for tela in self.telas:
            with self.subTest(tela[1]):
                self.antes(tela)
                self.mandar(tela, "", **self.PELO_PIX, banco_pix_select="Nubank", banco_pix="Nubank", banco_transf_select="Outro", banco="")
                self.assertEqual(self.gravado().banco_pix, "Nubank")
                self.antes(tela)
                self.mandar(tela, "", **self.VELHA, banco_transf_select="Nubank", banco="Nubank", banco_pix_select="Outro")
                self.assertEqual(self.gravado().banco, "Nubank")

    def test_cadastro_antigo_so_com_a_palavra_outro_continua_valendo(self):
        for campos in ({"banco": "Outro", **self.VELHA}, {**self.PELO_PIX, "banco": "", "banco_pix": "Outro"}):
            with self.subTest(campos["banco"]):
                self.assertTrue(self.perfil(**campos).dados_completos)
                self.assertEqual(self.entrar(self.dono).get("/reembolso/").status_code, 200)
                url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
                self.entrar(self.financeiro).post(url, {
                    "editar_acesso": "1", "nome_solicitante": "Novo Nome", "tipo_pessoa": "PF", "email": self.dono.email})
                self.assertEqual(self.gravado().nome_solicitante, "Novo Nome")
                self.perfil(nome_solicitante="Dono", **campos)

    def test_cadastro_ja_gravado_so_vale_com_uma_chave(self):
        for conta, completo in (("ana@carteira.example", True), ("123456", False), ("12345-X", False), ("", False)):
            with self.subTest(conta):
                self.assertIs(self.perfil(conta_numero=conta).dados_completos, completo)
        self.assertFalse(self.perfil(conta_numero="ana@carteira.example", cpf_transferencia="").dados_completos)
        self.assertFalse(self.perfil(banco="Nubank", conta_numero="123456").dados_completos)


class QuadroDeLeituraTest(BaseReembolso):
    def test_mostra_o_que_esta_gravado_quando_o_formulario_e_recusado(self):
        digitado = {"editar_pagamento": "1", "forma_pagamento": "PIX", "chave_pix": "RECUSADA", "banco_pix_select": "", "cpf_pix": "1"}
        antes = PerfilSolicitante.objects.get(user=self.dono).chave_pix
        for quem, url in (
            (self.dono, reverse("intra:meu_perfil")),
            (self.financeiro, reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])),
        ):
            with self.subTest(quem.email):
                resposta = self.entrar(quem).post(url, digitado)
                self.assertContains(resposta, 'value="RECUSADA"')  # o campo guarda o digitado
                self.assertContains(resposta, f"<dd>{antes}</dd>")
                self.assertNotContains(resposta, "<dd>RECUSADA</dd>")

    def test_dados_de_acesso_recusados(self):
        resposta = self.entrar(self.dono).post(
            reverse("intra:meu_perfil"), {"editar_acesso": "1", "tipo_pessoa": "PJ", "nome_solicitante": "RECUSADO", "cnpj": "1"}
        )
        self.assertNotContains(resposta, "<dd>RECUSADO</dd>")


class SalvarSemOGestorExcluidoTest(Itens, ComFinanceiro):
    def test_salva_sem_indicar_outro_e_as_assinaturas_continuam(self):
        sol = self.pronta()
        S.objects.filter(pk=sol.pk).update(aprovado_por_gestor=self.chefe)
        sol.refresh_from_db()
        self.pagar(sol)
        doc = assinaturas.documento_atual(sol)
        for quem in (self.dono, self.chefe):
            assinaturas.assinar(sol, quem, doc.sha256, "", "")
        self.client.post(
            reverse("intra:cadastro_dados", args=[self.chefe.pk]), {"acao": "excluir", "senha": "senha-de-teste-9"}
        )
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_gestor="do.cadastro@example.test")
        tela = self.client.get(self.url(sol))
        self.assertFalse(tela.context["gestor_obrigatorio"])
        self.assertNotContains(tela, "do.cadastro@example.test\"")
        self.assertIn("modificada com sucesso", self.salvar(sol, nome_gestor="", pix_banco="Banco"))
        self.assertEqual((self.situacao_de(sol), assinaturas.documento_atual(sol)), ("concluido", doc))
        self.assertEqual(sol.gestor_id, self.chefe.pk)
        self.assertIn("Indique o gestor", self.salvar(sol, nome_gestor="", status_admin="aguardando_gestor"))

    def test_com_gestor_no_pedido_o_campo_e_obrigatorio(self):
        self.assertTrue(self.client.get(self.url(self.pronta())).context["gestor_obrigatorio"])

    def pronta(self):
        sol = self.aprovada(pix_banco="Banco", pix_cpf="52998224725", centro_custo="Área")
        sol.itens.update(tipo_despesa="PASSAGENS", cod_despesa="1", data_despesa="2026-01-10")
        return sol


class GestorExcluidoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.pago = self.aprovada(
            pago=True, concluido=True, status=S.STATUS_CONCLUIDO, concluido_em=timezone.now(), gestor=self.chefe,
        )
        self.parecido = f"x{self.chefe.email}"
        for texto in (f"Gestor: '{self.outro_gestor.email}' → '{self.chefe.email.upper()}'. E {self.parecido}.",):
            HistoricoReembolso.objects.create(solicitacao=self.pago, acao="Solicitação editada", descricao=texto)

    def excluir(self):
        self.entrar(self.financeiro).post(
            reverse("intra:cadastro_dados", args=[self.chefe.pk]), {"acao": "excluir", "senha": "senha-de-teste-9"}
        )
        self.pago.refresh_from_db()
        return mail.outbox[-1].body

    def test_o_email_sai_dos_pedidos_dos_colegas(self):
        """Foi só indicada: não decidiu nem assinou, e nada dela precisa ficar."""
        self.assertNotIn("Seu nome continua", self.excluir())
        self.assertFalse(get_user_model().objects.filter(pk=self.chefe.pk).exists())
        self.assertEqual((self.pago.nome_gestor, self.pago.gestor), (None, None))
        descricao = self.pago.historico.get().descricao
        self.assertEqual(
            descricao, f"Gestor: '{self.outro_gestor.email}' → 'pessoa excluída'. E {self.parecido}."
        )

    def test_o_email_antigo_sai_e_o_que_agora_e_de_outra_pessoa_fica(self):
        antigo, de_outra = "antigo@example.test", self.outro_gestor.email
        S.objects.filter(pk=self.pago.pk).update(nome_gestor=antigo.title())
        outro = self.solicitacao(gestor=self.chefe, nome_gestor=de_outra, status=S.STATUS_REJEITADO)
        HistoricoReembolso.objects.create(solicitacao=outro, acao="x", descricao=f"{antigo}, e {de_outra}.")
        self.excluir()
        self.assertEqual(outro.historico.get().descricao, f"pessoa excluída, e {de_outra}.")
        self.assertIsNone(self.pago.nome_gestor)

    def test_pedido_sem_ligacao_sai_e_o_ligado_a_outra_conta_fica(self):
        solto = self.solicitacao(status=S.STATUS_REJEITADO)
        S.objects.filter(pk=solto.pk).update(gestor=None, nome_gestor=self.chefe.email.upper())
        de_outro = self.solicitacao(status=S.STATUS_REJEITADO)
        S.objects.filter(pk=de_outro.pk).update(gestor=self.outro_gestor, nome_gestor=self.chefe.email)
        self.excluir()
        solto.refresh_from_db()
        de_outro.refresh_from_db()
        self.assertEqual((solto.nome_gestor, de_outro.nome_gestor), (None, self.chefe.email))

    def test_onde_o_email_termina(self):
        email, historico = self.chefe.email, self.pago.historico.get()
        for texto, fica in (
            (f"{email}.", "pessoa excluída."), (f"({email})", "(pessoa excluída)"), (f"{email}.br", f"{email}.br"),
            (f"{email}-x", f"{email}-x"), (f"a+{email}", f"a+{email}"), (f"{email}, {email}", "pessoa excluída, pessoa excluída"),
        ):
            with self.subTest(texto):
                HistoricoReembolso.objects.filter(pk=historico.pk).update(descricao=texto)
                privacidade._tirar_do_historico(email)
                historico.refresh_from_db()
                self.assertEqual(historico.descricao, fica)

    def test_conta_sem_email_nao_mexe_no_historico_dos_outros(self):
        antes = self.pago.historico.get().descricao
        S.objects.filter(pk=self.pago.pk).update(gestor=None, nome_gestor="")
        get_user_model().objects.filter(pk=self.chefe.pk).update(email="")
        self.chefe.refresh_from_db()
        privacidade.excluir(self.chefe, self.financeiro)
        self.pago.refresh_from_db()
        self.assertEqual(self.pago.historico.get().descricao, antes)
        self.assertEqual(self.pago.nome_gestor, "")

    def test_quem_aprovou_continua_pelo_nome_e_fica_sabendo(self):
        S.objects.filter(pk=self.pago.pk).update(aprovado_por_gestor=self.chefe)
        self.assertIn("Seu nome continua em 1 pedido(s) de colegas", self.excluir())
        self.assertIsNone(self.pago.nome_gestor)
        self.assertEqual(self.pago.aprovado_por_gestor_id, self.chefe.pk)
        self.assertEqual(assinaturas.signatarios(self.pago)[1]["nome"], "Chefe")
        self.assertIn("ficam também o e-mail, o endereço IP e o navegador", mail.outbox[-1].body)
        self.assertIn("outro e-mail na plataforma", mail.outbox[-1].body)
        # O financeiro ainda consegue abrir e salvar o pedido.
        self.assertEqual(situacao._get_status_descritivo(self.pago), "concluido")
