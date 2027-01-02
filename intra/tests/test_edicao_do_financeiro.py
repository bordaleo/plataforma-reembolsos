"""Modificar pedido: o que vale é o que está gravado agora, não a tela aberta antes."""
import threading
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.db import connections
from django.test import Client, RequestFactory, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from intra import assinaturas, decisoes, pedido_assinatura, privacidade, situacao
from intra.admin import SolicitacaoReembolsoAdmin
from intra.models import Configuracao, DocumentoAssinatura, RegraUsuario
from intra.pedido_assinatura import _guardar_status_docusign

from .base import S, SENHA, BaseReembolso, User

APROVADO, PENDENTE, REJEITADO = S.STATUS_APROVADO, S.STATUS_PENDENTE, S.STATUS_REJEITADO


class Edicao:
    """O que o financeiro manda ao salvar a tela de modificar."""

    def url(self, sol):
        return reverse("intra:reembolso_admin_editar", args=[sol.pk])

    def tela(self, sol, **campos):
        """A tela aberta agora, com o que a pessoa mudou nela."""
        return {
            "versao": situacao.versao(sol.pk), "centro_custo": "Área", "nome_gestor": self.chefe.email,
            "tipo_despesa_0": "PASSAGENS", "cod_despesa_0": "1", "data_despesa_0": "2026-01-10",
            "descricao_0": "recibo", "valor_0": "10,00", "forma_pagamento": "PIX", "pix_chave": "PIX-SECRETA",
            "pix_banco": "Banco", "pix_cpf": "52998224725", "status_admin": situacao._get_status_descritivo(sol),
            **campos,
        }

    def situacao_de(self, sol):
        sol.refresh_from_db()
        return situacao._get_status_descritivo(sol)

    def acoes(self, sol):
        return list(sol.historico.order_by("pk").values_list("acao", flat=True))


class ComFinanceiro(Edicao, BaseReembolso):
    def setUp(self):
        super().setUp()
        self.entrar(self.financeiro)

    def salvar(self, sol, dados=None, **campos):
        sol.refresh_from_db()
        resposta = self.client.post(self.url(sol), dados or self.tela(sol, **campos), follow=True)
        sol.refresh_from_db()
        return " ".join(str(m) for m in resposta.context["messages"])

    def pagar(self, sol):
        request = RequestFactory().get("/")
        request.user = self.financeiro
        decisoes.marcar_paga(sol.pk, self.financeiro, request)
        sol.refresh_from_db()


class ItemEsvaziadoTest(ComFinanceiro):
    def test_item_esvaziado_com_comprovante_guardado_nao_some(self):
        sol = self.solicitacao(centro_custo="Área")
        sol.itens.create(tipo_despesa="X", descricao="táxi", valor=5, anexo="recibo.pdf")
        vazio = {f"{campo}_1": "" for campo in ("tipo_despesa", "cod_despesa", "data_despesa", "descricao", "valor")}
        self.assertIn("item 2", self.salvar(sol, **vazio).lower())
        self.assertEqual(sol.itens.count(), 2)


class TelaAntigaTest(ComFinanceiro):
    AVISO = "mudou enquanto esta tela estava aberta"

    def test_a_tela_traz_a_versao_e_ela_salva(self):
        sol = self.aprovada()
        versao = self.client.get(self.url(sol)).context["versao"]
        self.assertIn("modificada com sucesso", self.salvar(sol, self.tela(sol, versao=versao, valor_0="12,00")))
        self.assertEqual(sol.valor_total, 12)

    def test_nao_desfaz_o_pagamento(self):
        sol = self.aprovada()
        antiga = self.tela(sol, valor_0="5,00")
        self.pagar(sol)
        acoes = self.acoes(sol)
        aviso = self.salvar(sol, antiga)
        self.assertIn(self.AVISO, aviso)
        self.assertIn("Valor total: R$ 10,00 → R$ 5,00", aviso)  # a pessoa vê o que precisa refazer
        self.assertEqual((sol.pago, sol.valor_total, self.acoes(sol)), (True, 10, acoes))

    def test_qualquer_mudanca_recusa(self):
        mudancas = {
            "situação": {"status_gestor_admin": PENDENTE},
            "valor": {"valor_total": 99},
            "data": {"data_pagamento_programada": timezone.localdate()},
            "conta": {"pix_chave": "outra"},
            "conclusão": {"concluido": True},
        }
        for nome, campos in mudancas.items():
            with self.subTest(nome):
                sol = self.aprovada()
                antiga = self.tela(sol)
                S.objects.filter(pk=sol.pk).update(**{k: v for k, v in campos.items() if k != "pix_chave"})
                if "pix_chave" in campos:
                    sol.pix_chave = campos["pix_chave"]
                    sol.save()
                self.assertIn(self.AVISO, self.salvar(sol, antiga))
                self.assertFalse(sol.historico.exists())

    def test_item_trocado_recusa(self):
        sol = self.aprovada()
        antiga = self.tela(sol)
        sol.itens.update(descricao="outra")
        self.assertIn(self.AVISO, self.salvar(sol, antiga))

    def test_tela_sem_versao_nao_salva(self):
        sol = self.aprovada()
        dados = self.tela(sol, valor_0="5,00")
        del dados["versao"]
        self.assertIn(self.AVISO, self.salvar(sol, dados))
        self.assertEqual(sol.valor_total, 10)

    def test_salvar_duas_vezes_a_mesma_tela_grava_uma(self):
        sol = self.aprovada()
        dados = self.tela(sol, valor_0="12,00")
        self.salvar(sol, dados)
        self.assertIn(self.AVISO, self.salvar(sol, dados))
        self.assertEqual(self.acoes(sol), ["Modificada pelo gestor administrativo"])


class SituacaoEscolhidaTest(ComFinanceiro):
    def test_desfazer_pagamento_fica_no_historico(self):
        sol = self.aprovada()
        self.pagar(sol)
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertEqual((self.situacao_de(sol), sol.pago_em), ("aguardando_pagamento", None))
        desfeito = sol.historico.get(acao="PAGAMENTO_DESFEITO")
        self.assertEqual(desfeito.usuario, self.financeiro)
        self.assertIn(f"{timezone.localdate():%d/%m/%Y}", desfeito.descricao)
        self.assertIn("R$ 10,00", desfeito.descricao)

    def test_pagar_pela_edicao_registra_o_pagamento(self):
        sol = self.aprovada()
        self.salvar(sol, status_admin="pago_aguardando_assinaturas")
        self.assertTrue(sol.pago and sol.pago_em)
        self.assertIn("PAGAMENTO_REALIZADO", self.acoes(sol))
        self.assertIsNotNone(assinaturas.documento_atual(sol))

    def test_pagamento_pede_assinatura_num_documento_novo(self):
        """Um documento que sobrou de antes do pagamento não é reaproveitado."""
        def pela_edicao(sol):
            self.salvar(sol, status_admin="pago_aguardando_assinaturas")

        for pagar in (self.pagar, pela_edicao):
            with self.subTest(pagar.__name__):
                sol = self.aprovada()
                self.salvar(sol)
                sobra = DocumentoAssinatura.objects.create(solicitacao=sol, sha256="x", arquivo="de-antes.pdf")
                pagar(sol)
                atual = assinaturas.documento_atual(sol)
                self.assertTrue(sol.pago and atual and atual != sobra)
                self.assertEqual(self.acoes(sol).count("Documento substituído"), 1)

    def test_so_pedido_pago_e_concluido(self):
        sol = self.aprovada()
        self.assertIn("ainda não foi pago", self.salvar(sol, status_admin="concluido"))
        self.assertFalse(sol.concluido)
        self.salvar(sol)  # deixa o conteúdo igual ao da tela: mudar algo pediria novas assinaturas
        self.pagar(sol)
        self.salvar(sol, status_admin="concluido")
        self.assertEqual((sol.pago, sol.concluido), (True, True))

    def test_concluido_sem_pagamento_nao_volta_a_fila(self):
        sol = self.aprovada(concluido=True, status=S.STATUS_CONCLUIDO)
        self.assertEqual(self.client.get(reverse("intra:aprovar_reembolsos")).context["solicitacoes"], [])
        with self.assertRaisesMessage(decisoes.NaoPermitido, "já foi concluída"):
            decisoes.marcar_paga(sol.pk, self.financeiro, None)
        with self.assertRaisesMessage(decisoes.NaoPermitido, "já foi concluída"):
            decisoes.pagar_ou_agendar(sol.pk, self.financeiro, None, timezone.localdate() + timedelta(days=1))

    def test_docusign_so_conclui_pedido_pago(self):
        for pago in (False, True):
            sol = self.aprovada(envelope_id_docusign="env", status_docusign="sent", pago=pago)
            _guardar_status_docusign(sol, "completed")
            sol.refresh_from_db()
            self.assertEqual((sol.status_docusign, sol.concluido), ("completed", pago))

    def test_docusign_confere_o_pagamento_na_hora_de_gravar(self):
        sol = self.aprovada(envelope_id_docusign="env", status_docusign="sent", pago=True)
        S.objects.filter(pk=sol.pk).update(pago=False)
        _guardar_status_docusign(sol, "completed")
        sol.refresh_from_db()
        self.assertFalse(sol.concluido)

    def test_quem_muda_a_decisao_e_quem_consta(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=REJEITADO, aprovado_por_gestor=self.chefe,
            aprovado_em_gestor=timezone.now() - timedelta(days=3), motivo_rejeicao_gestor="faltou nota",
        )
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertEqual(sol.aprovado_por_gestor, self.financeiro)
        self.assertEqual(sol.motivo_rejeicao_gestor, "")
        self.assertLess(timezone.now() - sol.aprovado_em_gestor, timedelta(minutes=5))

    def test_decisao_que_ja_valia_continua_de_quem_a_tomou(self):
        quando = timezone.now() - timedelta(days=3)
        sol = self.solicitacao(status_gestor=APROVADO, aprovado_por_gestor=self.chefe, aprovado_em_gestor=quando)
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertEqual((sol.aprovado_por_gestor, sol.aprovado_em_gestor), (self.chefe, quando))
        self.assertEqual(sol.aprovado_por_gestor_admin, self.financeiro)

    def test_financeiro_nao_aprova_o_proprio_pedido_como_gestor(self):
        sol = self.solicitacao(user=self.financeiro)
        for alvo in ("aguardando_gestor_admin", "aguardando_pagamento", "pago_aguardando_assinaturas"):
            with self.subTest(alvo):
                self.assertIn("no lugar do gestor", self.salvar(sol, status_admin=alvo))
                self.assertEqual((sol.status_gestor, sol.pago), (PENDENTE, False))

    def test_rejeitar_pede_motivo_e_avisa(self):
        casos = {"rejeitado_gestor": "motivo_rejeicao_gestor", "rejeitado_gestor_admin": "motivo_rejeicao_gestor_admin"}
        for alvo, campo in casos.items():
            with self.subTest(alvo):
                sol = self.solicitacao(status_gestor=PENDENTE if alvo == "rejeitado_gestor" else APROVADO)
                antes = self.situacao_de(sol)
                self.assertIn("motivo da rejeição", self.salvar(sol, status_admin=alvo, motivo_rejeicao="  "))
                self.assertEqual(self.situacao_de(sol), antes)
                mail.outbox.clear()
                self.salvar(sol, status_admin=alvo, motivo_rejeicao="nota ilegível")
                self.assertEqual((self.situacao_de(sol), getattr(sol, campo)), (alvo, "nota ilegível"))
                self.assertIn(self.dono.email, mail.outbox[0].to)
                self.assertIn("nota ilegível", mail.outbox[0].body)
                self.assertIn("nota ilegível", sol.historico.latest("pk").descricao)

    def test_motivo_de_500_letras_cabe_com_quebras_de_linha_e_o_resto_sai(self):
        motivo = "linha\n" * 83 + "ab"  # 500 letras, como o limite da tela conta
        digitado = " " + motivo.replace("\n", "\r\n")
        for sobra in ("", "cortado"):
            with self.subTest(sobra):
                na_lista, na_edicao = self.solicitacao(status_gestor=APROVADO), self.solicitacao(status_gestor=APROVADO)
                decisoes.rejeitar_no_financeiro(na_lista.pk, self.financeiro, digitado + sobra)
                self.salvar(na_edicao, status_admin="rejeitado_gestor_admin", motivo_rejeicao=digitado + sobra)
                na_lista.refresh_from_db()
                self.assertEqual(na_lista.motivo_rejeicao_gestor_admin, motivo)
                self.assertEqual(na_edicao.motivo_rejeicao_gestor_admin, motivo)

    def test_corrigir_so_o_motivo_grava_e_avisa(self):
        for quem, campos in (
            ("gestor", {"status_gestor": REJEITADO}),
            ("gestor_admin", {"status_gestor": APROVADO, "status_gestor_admin": REJEITADO, "motivo_rejeicao_gestor": "de antes"}),
            ("gestor", {"status_gestor": REJEITADO, "status_gestor_admin": REJEITADO}),
        ):
            with self.subTest(campos):
                campo = f"motivo_rejeicao_{quem}"
                sol = self.solicitacao(**{
                    "status": REJEITADO, "aprovado_por_gestor": self.chefe, campo: "linha um\nlinha dois", **campos,
                })
                mail.outbox.clear()
                self.salvar(sol, motivo_rejeicao="linha um\r\nlinha dois")  # nada mudou
                self.assertEqual(mail.outbox, [])
                self.assertIn("com sucesso", self.salvar(sol, motivo_rejeicao="corrigido"))
                self.assertEqual((getattr(sol, campo), sol.aprovado_por_gestor), ("corrigido", self.chefe))
                self.assertIn("Motivo da rejeição: corrigido", sol.historico.latest("pk").descricao)
                self.assertIn("corrigido", mail.outbox[0].body)

    def test_corrigir_o_motivo_nao_mexe_no_pagamento(self):
        for campos in ({"status_gestor": REJEITADO}, {"status_gestor": APROVADO, "status_gestor_admin": REJEITADO}):
            with self.subTest(campos):
                sol = self.solicitacao(status=REJEITADO, pago=True, pago_em=timezone.now(), **campos)
                self.salvar(sol, motivo_rejeicao="corrigido")
                self.assertEqual((sol.pago, sol.motivo_da_rejeicao), (True, "corrigido"))
                self.assertNotIn("PAGAMENTO_DESFEITO", self.acoes(sol))

    def test_apagar_o_motivo_e_recusado(self):
        sol = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO, motivo_rejeicao_gestor="faltou nota")
        self.assertIn("motivo da rejeição", self.salvar(sol, motivo_rejeicao=" "))
        self.assertEqual(sol.motivo_rejeicao_gestor, "faltou nota")

    def test_quem_aprovou_continua_mesmo_sem_data(self):
        sol = self.solicitacao(user=self.financeiro, status_gestor=APROVADO, aprovado_por_gestor=self.chefe)
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertEqual(sol.aprovado_por_gestor, self.chefe)

    def test_conteudo_mudado_nao_fica_concluido(self):
        for antes in ("pago_aguardando_assinaturas", "concluido"):
            with self.subTest(antes):
                sol = self.aprovada()
                self.salvar(sol)
                self.pagar(sol)
                if antes == "concluido":
                    self.salvar(sol, status_admin="concluido")
                aviso = self.salvar(sol, status_admin="concluido", descricao_0="outro texto")
                self.assertIn("assinado de novo", aviso)
                self.assertEqual(self.situacao_de(sol), "pago_aguardando_assinaturas")
                texto = sol.historico.get(acao="Modificada pelo gestor administrativo", descricao__contains="outro texto").descricao
                self.assertNotIn("→ 'Concluído'", texto)
                self.assertEqual("'Concluído' → 'Aguarda assinatura'" in texto, antes == "concluido")

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_envio_demorado_de_um_pedido_que_mudou_nao_diz_que_falhou(self):
        sol, envelopes = self.aprovada(), []

        def demorar(**_):
            envelopes.append(f"env-{len(envelopes) + 1}")
            meu = envelopes[-1]
            if meu == "env-1":  # outra pessoa muda o pedido, e o envio dela termina primeiro
                S.objects.filter(pk=sol.pk).update(centro_custo="Outra área")
                pedido_assinatura._enviar_docusign_para_solicitacao(S.objects.get(pk=sol.pk))
            return {"envelopeId": meu, "status": "sent"}

        with patch("intra.assinaturas.cancelar_envelope", return_value=True) as cancelar, patch(
            "intra.pedido_assinatura.enviar_documento_para_assinatura", side_effect=demorar
        ):
            self.pagar(sol)
        cancelar.assert_called_once_with("env-1")
        self.assertEqual(sol.envelope_id_docusign, "env-2")
        self.assertFalse(sol.historico.filter(acao="Pedido de assinatura falhou").exists())

    def test_concluido_de_gestor_excluido_diz_como_encerrar(self):
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        self.pagar(sol)
        S.objects.filter(pk=sol.pk).update(concluido=True, status=S.STATUS_CONCLUIDO)
        privacidade.excluir(self.chefe, self.financeiro)
        aviso = self.salvar(sol, descricao_0="outra", nome_gestor="")
        self.assertIn("A conta do gestor que aprovou foi excluída", aviso)
        self.salvar(sol, status_admin="concluido", descricao_0="outra", nome_gestor="")
        self.assertTrue(sol.concluido)

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_pagar_pela_edicao_envia_ao_docusign_uma_vez(self):
        sol = self.aprovada()

        def enviar(pedido, *args, **kwargs):
            S.objects.filter(pk=sol.pk).update(envelope_id_docusign="env")
            return "success", ""

        with patch("intra.views.reembolso._pedir_assinaturas", side_effect=enviar) as externo:
            self.salvar(sol, status_admin="pago_aguardando_assinaturas")
            self.salvar(sol, valor_0="12,00")
        self.assertEqual(externo.call_count, 1)

    def test_recusa_devolve_o_motivo_e_a_data_digitados(self):
        sol = self.solicitacao()
        resposta = self.client.post(self.url(sol), self.tela(
            sol, status_admin="rejeitado_gestor", motivo_rejeicao="motivo digitado", data_pagamento="2031-01-02",
            centro_custo="",
        ))
        self.assertContains(resposta, "motivo digitado")
        self.assertContains(resposta, 'value="2031-01-02"')


class DataProgramadaTest(ComFinanceiro):
    def setUp(self):
        super().setUp()
        self.hoje = timezone.localdate()
        self.amanha = self.hoje + timedelta(days=1)

    def agendada(self, **campos):
        return self.aprovada(status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=self.amanha, **campos)

    def test_agendar_pede_data_futura(self):
        sol = self.aprovada()
        for data in ("", "2026-13-40", self.hoje.isoformat()):
            with self.subTest(data):
                aviso = self.salvar(sol, status_admin="pagamento_agendado", data_pagamento=data)
                self.assertIn("a partir de amanhã", aviso)
                self.assertEqual(self.situacao_de(sol), "aguardando_pagamento")
        self.salvar(sol, status_admin="pagamento_agendado", data_pagamento=self.amanha.isoformat())
        self.assertEqual((self.situacao_de(sol), sol.data_pagamento_programada), ("pagamento_agendado", self.amanha))

    def test_mudar_so_a_data_e_salvar_sem_mudar(self):
        sol = self.agendada()
        self.salvar(sol)
        self.assertEqual(sol.data_pagamento_programada, self.amanha)
        depois = self.amanha + timedelta(days=5)
        self.salvar(sol, data_pagamento=depois.isoformat())
        self.assertEqual(sol.data_pagamento_programada, depois)
        self.assertIn(f"Data de pagamento: {self.amanha:%d/%m/%Y} → {depois:%d/%m/%Y}", sol.historico.latest("pk").descricao)

    def test_a_data_sai_quando_o_pedido_deixa_de_estar_agendado(self):
        for alvo in situacao.STATUS_ADMIN_LABELS:
            # O agendado já passou pelo gestor: rejeitar agora é do financeiro.
            if alvo in ("pagamento_agendado", "concluido", "rejeitado_gestor"):
                continue
            with self.subTest(alvo):
                sol = self.agendada()
                self.salvar(sol, status_admin=alvo, motivo_rejeicao="x")
                self.assertEqual((self.situacao_de(sol), sol.data_pagamento_programada), (alvo, None))

    def test_reenvio_e_nova_aprovacao_nao_herdam_a_data(self):
        campos = {"status": REJEITADO, "status_gestor_admin": REJEITADO, "status_gestor": APROVADO}
        sol = self.solicitacao(data_pagamento_programada=self.hoje, **campos)
        dados = self.tela(sol, editar_id=sol.pk, valor_0="11,00", acao="enviar")
        self.entrar(self.dono).post(reverse("intra:reembolso"), dados)
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.data_pagamento_programada), (PENDENTE, None))
        S.objects.filter(pk=sol.pk).update(data_pagamento_programada=self.hoje, status_gestor=APROVADO)
        decisoes.aprovar_no_financeiro(sol.pk, self.financeiro)
        sol.refresh_from_db()
        self.assertIsNone(sol.data_pagamento_programada)

    def test_so_o_agendado_e_pago_na_data(self):
        """Pedido antigo com data que sobrou continua na fila, com o botão de pagar."""
        sobra = self.aprovada(data_pagamento_programada=self.hoje)
        agendada = self.agendada()
        S.objects.filter(pk=agendada.pk).update(data_pagamento_programada=self.hoje)
        cache.clear()
        na_tela = self.client.get(reverse("intra:aprovar_reembolsos")).context["solicitacoes"]
        self.assertEqual([(s.pk, s.pode_marcar_pago) for s in na_tela], [(sobra.pk, True)])
        for sol, pago in ((sobra, False), (agendada, True)):
            sol.refresh_from_db()
            self.assertEqual(sol.pago, pago)

    def test_situacao_mudada_depois_da_busca_nao_e_paga(self):
        sol = self.agendada()
        S.objects.filter(pk=sol.pk).update(data_pagamento_programada=self.hoje)
        travar = decisoes.travar

        def no_meio(pk):
            S.objects.filter(pk=pk).update(status=S.STATUS_AGUARDANDO_PAGAMENTO)
            return travar(pk)

        cache.clear()
        with patch.object(decisoes, "travar", no_meio):
            self.client.get(reverse("intra:aprovar_reembolsos"))
        sol.refresh_from_db()
        self.assertFalse(sol.pago)


class ExcluirPedidoTest(ComFinanceiro):
    def excluir(self, sol):
        self.client.post(reverse("intra:reembolso_admin_excluir", args=[sol.pk]))
        return not S.objects.filter(pk=sol.pk).exists()

    def test_pedido_pago_fica_guardado(self):
        sol = self.aprovada()
        self.assertContains(self.client.get(self.url(sol)), "form-excluir-admin")
        self.pagar(sol)
        self.assertNotContains(self.client.get(self.url(sol)), "form-excluir-admin")
        self.assertFalse(self.excluir(sol))
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertFalse(sol.pago)
        self.assertFalse(self.excluir(sol))  # já esteve pago
        self.assertEqual(DocumentoAssinatura.objects.filter(solicitacao=sol).count(), 1)

    def test_pagamento_sem_registro_no_historico_tambem_fica(self):
        """Versões anteriores não registravam o pagamento feito pela edição."""
        sol = self.aprovada(pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertFalse(self.excluir(sol))

    def test_exclusao_da_pessoa_guarda_o_que_ja_esteve_pago(self):
        sol, nunca = self.aprovada(), self.solicitacao(status=REJEITADO, status_gestor=REJEITADO)
        self.pagar(sol)
        self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="conta errada")
        feito = privacidade.excluir(self.dono, self.financeiro)
        self.assertEqual((feito["apaga"], feito["guarda"]), (1, 1))
        self.assertEqual(list(S.objects.all()), [sol])
        self.assertFalse(S.objects.filter(pk=nunca.pk).exists())
        # Vence pelo último registro no histórico, porque não chegou a ser concluído.
        self.assertEqual(list(privacidade.pedidos_vencidos()), [])
        sol.historico.update(criado_em=timezone.now() - timedelta(days=2000))
        self.assertEqual(list(privacidade.pedidos_vencidos()), [sol])

    def test_rascunho_em_uso_nao_vence(self):
        sol = self.aprovada()
        self.pagar(sol)
        self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="conta errada")
        sol.historico.update(criado_em=timezone.now() - timedelta(days=2000))
        self.entrar(self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, valor_0="33,00", acao="rascunho")
        )
        self.assertEqual(S.objects.get(pk=sol.pk).status, S.STATUS_RASCUNHO)
        self.assertEqual(list(privacidade.pedidos_vencidos()), [])

    def test_concluido_sem_marca_de_pago_continua_guardado_ao_reabrir(self):
        sol = self.aprovada(concluido=True, status=S.STATUS_CONCLUIDO)
        self.salvar(sol, status_admin="aguardando_pagamento")
        self.assertFalse(self.excluir(sol))

    def test_telas_dizem_o_prazo_do_que_ja_esteve_pago(self):
        sol = self.aprovada()
        self.pagar(sol)
        self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="conta errada")
        tela = self.client.get(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]))
        self.assertContains(tela, "1 pedido que está ou já esteve pago")
        self.assertContains(tela, "se terminou rejeitado ou como rascunho, do último registro no histórico")
        mail.outbox.clear()
        resposta = self.client.post(
            reverse("intra:cadastro_dados", args=[self.dono.pk]), {"acao": "excluir", "senha": SENHA}, follow=True
        )
        self.assertContains(resposta, "1 pedido(s) que estão ou já estiveram pagos continuam guardados")
        self.assertIn("do último registro no histórico", mail.outbox[0].body)

    def test_pedido_em_andamento_nao_vence(self):
        sol = self.aprovada()
        self.pagar(sol)
        sol.historico.update(criado_em=timezone.now() - timedelta(days=2000))
        self.assertEqual(list(privacidade.pedidos_vencidos()), [])
        S.objects.filter(pk=sol.pk).update(pago=False, status=S.STATUS_AGUARDANDO_PAGAMENTO)
        self.assertEqual(list(privacidade.pedidos_vencidos()), [])

    def test_pedido_nunca_pago_sai(self):
        self.assertTrue(self.excluir(self.aprovada()))


class PainelTest(Edicao, BaseReembolso):
    def test_painel_nao_muda_decisao_pagamento_nem_valor(self):
        sol = self.aprovada()
        self.entrar(User.objects.create_superuser("raiz", "raiz@example.test", SENHA))
        url = reverse("admin:intra_solicitacaoreembolso_change", args=[sol.pk])
        form = self.client.get(url).context["adminform"].form
        dados = {k: v for k, v in form.initial.items() if k in form.fields and v is not None}
        dados.update(cod_despesa="9", centro_custo="Nova", nome_gestor="novo@example.test", so_gestor_decide="on", pago="on", concluido="on", valor_total="999", status=S.STATUS_CONCLUIDO)
        self.assertEqual(self.client.post(url, dados).status_code, 302)
        sol.refresh_from_db()
        self.assertEqual((sol.cod_despesa, sol.pago, sol.concluido, sol.valor_total), ("9", False, False, 10))
        self.assertEqual((sol.centro_custo, sol.nome_gestor), ("", self.chefe.email))
        self.assertFalse(sol.so_gestor_decide)
        self.assertEqual(self.client.get(reverse("admin:intra_solicitacaoreembolso_add")).status_code, 403)
        self.assertEqual(sol.status, S.STATUS_AGUARDANDO_PAGAMENTO)


class BotaoDePagarTest(ComFinanceiro):
    def test_some_no_proprio_pedido_se_a_empresa_bloqueia(self):
        for bloqueia in (False, True):
            proprio, outro = self.aprovada(user=self.financeiro), self.aprovada()
            agendado = self.aprovada(
                user=self.financeiro, status=S.STATUS_PAGAMENTO_AGENDADO,
                data_pagamento_programada=timezone.localdate() + timedelta(days=3),
            )
            regra = lambda user, sol: bloqueia and sol.user_id == user.pk  # noqa: B023, E731
            with self.subTest(bloqueia), patch("intra.empresa.bloqueia_proprio_pedido", regra), \
                    patch("intra.empresa.atual", return_value=Configuracao(financeiro_aprova_proprio=not bloqueia)):
                pagina = self.client.get(reverse("intra:aprovar_reembolsos")).context["solicitacoes"]
                botao = {s.pk: s.pode_marcar_pago for s in pagina}
                self.assertEqual(botao, {outro.pk: True} if bloqueia else {proprio.pk: True, outro.pk: True})
                lista = self.client.get(reverse("intra:ultimos_reembolsos")).content.decode()
                self.assertEqual(f'action="{reverse("intra:reembolso_marcar_pago", args=[proprio.pk])}"' in lista, not bloqueia)
                self.assertIn(f'action="{reverse("intra:reembolso_marcar_pago", args=[outro.pk])}"', lista)
                self.assertEqual(f'js-pagar" data-pk="{agendado.pk}"' in lista, not bloqueia)
            S.objects.all().delete()

    def test_mudar_data_so_com_as_duas_aprovacoes(self):
        campos = {"status": S.STATUS_PAGAMENTO_AGENDADO, "data_pagamento_programada": timezone.localdate() + timedelta(days=3)}
        pode, falta = self.aprovada(**campos), self.aprovada(status_gestor=PENDENTE, **campos)
        lista = self.client.get(reverse("intra:ultimos_reembolsos")).content.decode()
        self.assertIn(f'js-pagar" data-pk="{pode.pk}"', lista)
        self.assertNotIn(f'js-pagar" data-pk="{falta.pk}"', lista)

    def test_pedido_sem_o_gestor_fica_so_na_fila_dele(self):
        self.aprovada(status_gestor=PENDENTE, gestor=self.chefe)
        self.assertEqual(self.client.get(reverse("intra:aprovar_reembolsos")).context["solicitacoes"], [])


class GestorExcluidoTest(ComFinanceiro):
    """A conta fica guardada porque decidiu outro pedido."""

    def setUp(self):
        super().setUp()
        self.decidido = self.aprovada(
            user=self.colega, gestor=self.chefe, aprovado_por_gestor=self.chefe,
            pago=True, concluido=True, status=S.STATUS_CONCLUIDO,
        )

    def test_pedido_que_ja_esteve_pago_pede_outro_gestor(self):
        sol = self.aprovada(gestor=self.chefe)
        self.pagar(sol)
        self.salvar(sol, status_admin="aguardando_gestor")
        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="refaça")
        privacidade.excluir(self.chefe, self.financeiro)
        sol.refresh_from_db()
        self.decidido.refresh_from_db()
        self.assertEqual((sol.gestor, sol.nome_gestor), (None, None))
        self.assertEqual(self.decidido.gestor, self.chefe)  # o concluído continua dizendo quem era

    def rejeitado_no_financeiro(self, **campos):
        sol = self.solicitacao(**{
            "status": REJEITADO, "status_gestor": APROVADO, "status_gestor_admin": REJEITADO, "gestor": self.chefe,
            "aprovado_por_gestor": self.chefe, "aprovado_em_gestor": timezone.now(), **campos,
        })
        privacidade.excluir(self.chefe, self.financeiro)
        return sol

    def test_reenvio_passa_pelo_gestor_novo(self):
        sol = self.rejeitado_no_financeiro()
        self.entrar(self.dono).post(reverse("intra:reembolso"), self.tela(
            sol, editar_id=sol.pk, valor_0="11,00", acao="enviar", nome_gestor=self.outro_gestor.email,
        ))
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")
        self.assertEqual((sol.gestor, sol.aprovado_por_gestor), (self.outro_gestor, None))

    def test_edicao_passa_a_aprovacao_a_quem_editou(self):
        sol = self.rejeitado_no_financeiro()
        self.salvar(sol, status_admin="aguardando_pagamento", nome_gestor=self.outro_gestor.email)
        self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_pagamento", self.financeiro))

    def test_financeiro_nao_assume_a_aprovacao_do_proprio_pedido(self):
        sol = self.rejeitado_no_financeiro(user=self.financeiro)
        aviso = self.salvar(sol, status_admin="aguardando_pagamento", nome_gestor=self.outro_gestor.email)
        self.assertIn("no lugar do gestor", aviso)
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor_admin")


class ReenvioTest(Edicao, BaseReembolso):
    def test_rascunho_antigo_que_consta_pago_registra_ao_ser_enviado(self):
        sol = self.solicitacao(
            status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO, status_gestor_admin=S.STATUS_RASCUNHO, pago=True,
        )
        self.entrar(self.dono).post(reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, acao="enviar"))
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.pago), (PENDENTE, False))
        self.assertTrue(privacidade.ja_foi_pago(sol))

    def test_historico_cita_o_motivo_de_quem_rejeitou(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=APROVADO, status_gestor_admin=REJEITADO,
            motivo_rejeicao_gestor="antigo", motivo_rejeicao_gestor_admin="atual",
        )
        self.entrar(self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, valor_0="11,00", acao="enviar")
        )
        self.assertIn("pelo gestor administrativo: atual.", sol.historico.get().descricao)

    def test_botao_corrigir_so_quando_a_tela_abre(self):
        campos = {"status": REJEITADO, "status_gestor": REJEITADO}
        pode, pago = self.solicitacao(**campos), self.solicitacao(pago=True, **campos)
        lista = self.entrar(self.dono).get(reverse("intra:meus_reembolsos"))
        self.assertContains(lista, f"?editar={pode.pk}\"")
        self.assertNotContains(lista, f"?editar={pago.pk}\"")

    def test_pedido_pago_nao_e_reaberto_por_quem_pediu(self):
        sol = self.solicitacao(status=REJEITADO, status_gestor_admin=REJEITADO, pago=True, pago_em=timezone.now())
        self.entrar(self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, valor_0="11,00", acao="enviar")
        )
        sol.refresh_from_db()
        self.assertEqual((sol.pago, sol.valor_total), (True, 10))

    def test_tela_aberta_antes_do_reenvio_nao_reabre(self):
        sol = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO)
        self.entrar(self.dono)
        travar = S.objects.select_for_update

        for acao in ("enviar", "rascunho"):
            S.objects.filter(pk=sol.pk).update(status=REJEITADO, status_gestor=REJEITADO)

            def no_meio(*args, **kwargs):
                S.objects.filter(pk=sol.pk).update(status=S.STATUS_AGUARDANDO_PAGAMENTO, status_gestor=APROVADO)
                return travar(*args, **kwargs)

            with self.subTest(acao), patch.object(S.objects, "select_for_update", no_meio):
                self.client.post(reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, valor_0="99,00", acao=acao))
                sol.refresh_from_db()
                self.assertEqual((sol.status_gestor, sol.valor_total), (APROVADO, 10))


@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(Edicao, TransactionTestCase):
    """Duas conexões de verdade: a segunda gravação espera a primeira e relê o pedido."""

    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        cache.clear()
        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", RegraUsuario.ROLE_GESTOR)
        self.financeiro = self.pessoa("fin", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)

    def cliente(self, user):
        cliente = Client()
        cliente.force_login(user)
        return cliente

    def durante_a_edicao(self, sol, dados, outra):
        return self.durante(lambda: self.cliente(self.financeiro).post(self.url(sol), dados), outra, sol)

    def durante(self, uma, outra, sol, onde=None, chegou=None):
        """Roda `uma` e, com o pedido travado por ela, ao chegar em `onde`, dispara a outra ação."""
        import intra.views.reembolso as tela

        modulo, nome = onde or (tela, "_gravar")
        gravar, erros = getattr(modulo, nome), []

        def rodar():
            try:
                outra()
            except Exception as erro:
                erros.append(str(erro))
            finally:
                connections.close_all()

        linha = threading.Thread(target=rodar)

        def no_meio(*args, **kwargs):
            linha.start()
            if chegou:  # a outra ação tem conferências antes do ponto que interessa
                self.assertTrue(chegou.wait(20), "A outra ação não chegou.")
            linha.join(1)
            self.assertTrue(linha.is_alive(), "A outra ação não esperou.")
            return gravar(*args, **kwargs)

        with patch.object(modulo, nome, no_meio):
            uma()
        linha.join(20)
        if S.objects.filter(pk=sol.pk).exists():
            sol.refresh_from_db()
        return erros

    def test_duas_edicoes_juntas_valem_uma(self):
        sol = self.aprovada()
        uma, outra = self.tela(sol, valor_0="4,06"), self.tela(sol, valor_0="8,00")
        cliente = self.cliente(self.financeiro)
        self.assertEqual(self.durante_a_edicao(sol, uma, lambda: cliente.post(self.url(sol), outra)), [])
        self.assertEqual(f"{sol.valor_total} {sol.itens.get().valor}", "4.06 4.06")
        self.assertEqual(sol.historico.count(), 1)

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_dois_envios_juntos_ao_docusign_guardam_um_envelope(self):
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        numeros = iter(("env-1", "env-2"))

        def enviar():
            pedido_assinatura._enviar_docusign_para_solicitacao(S.objects.get(pk=sol.pk))

        with patch("intra.assinaturas.cancelar_envelope", return_value=True) as cancelar, patch(
            "intra.pedido_assinatura.enviar_documento_para_assinatura",
            side_effect=lambda **_: {"envelopeId": next(numeros), "status": "sent"},
        ):
            # O retrato é lido de novo com o pedido travado: ali chega o segundo envio.
            retrato, vezes = assinaturas.retrato, []

            def ao_conferir(atual):
                vezes.append(atual.pk)
                if len(vezes) == 2:
                    linha.start()
                    linha.join(2)
                    self.assertTrue(linha.is_alive(), "O segundo envio não esperou.")
                return retrato(atual)

            def outra():
                try:
                    enviar()
                finally:
                    connections.close_all()

            linha = threading.Thread(target=outra)
            with patch.object(assinaturas, "retrato", ao_conferir):
                enviar()
                linha.join(20)
        sol.refresh_from_db()
        cancelar.assert_called_once()
        self.assertEqual({sol.envelope_id_docusign, cancelar.call_args.args[0]}, {"env-1", "env-2"})

    def test_exclusao_em_lote_no_painel_espera_o_pagamento(self):
        sol, outro = self.aprovada(), self.solicitacao()
        raiz = self.cliente(User.objects.create_superuser("raiz", "raiz@example.test", "x"))
        apagar = {"action": "delete_selected", "_selected_action": [sol.pk, outro.pk], "post": "yes"}
        status, chegou, apagar_os_marcados = [], threading.Event(), SolicitacaoReembolsoAdmin.delete_queryset

        def avisar(*args):
            chegou.set()
            return apagar_os_marcados(*args)

        with patch.object(SolicitacaoReembolsoAdmin, "delete_queryset", avisar):
            erros = self.durante(
                lambda: self.cliente(self.financeiro).post(
                    reverse("intra:reembolso_marcar_pago", args=[sol.pk]), {"versoes": BaseReembolso.versoes(self, sol)}
                ),
                lambda: status.append(raiz.post(reverse("admin:intra_solicitacaoreembolso_changelist"), apagar).status_code),
                sol, (decisoes.assinaturas, "descartar"), chegou,
            )
        self.assertEqual((erros, status), ([], [302]))
        self.assertEqual(list(S.objects.all()), [sol])
        self.assertTrue(sol.pago)

    def test_pagamento_espera_a_edicao_e_nao_paga_valor_que_a_tela_nao_mostrava(self):
        sol = self.aprovada()
        cliente, versoes = self.cliente(self.financeiro), BaseReembolso.versoes(self, sol)
        pagar = reverse("intra:reembolso_marcar_pago", args=[sol.pk])
        self.durante_a_edicao(sol, self.tela(sol, valor_0="8,00"), lambda: cliente.post(pagar, {"versoes": versoes}))
        self.assertEqual((sol.pago, f"{sol.valor_total}"), (False, "8.00"))
        cliente.post(pagar, {"versoes": BaseReembolso.versoes(self, sol)})
        self.assertIn("8,00", sol.historico.get(acao="PAGAMENTO_REALIZADO").descricao)

    def test_aprovacao_do_gestor_espera_a_edicao_e_nao_aprova_o_que_mudou(self):
        sol = self.solicitacao(gestor=self.chefe)
        cliente, versoes = self.cliente(self.chefe), BaseReembolso.versoes(self, sol)
        aprovar = reverse("intra:reembolso_decidir", args=[sol.pk])
        self.durante_a_edicao(
            sol, self.tela(sol, valor_0="42,00"), lambda: cliente.post(aprovar, {"acao": "aprovar", "versoes": versoes})
        )
        self.assertEqual((self.situacao_de(sol), sol.valor_total), ("aguardando_gestor", 42))

    def test_pagamento_espera_a_edicao_que_aumenta_e_nao_paga(self):
        sol = self.aprovada()
        self.durante_a_edicao(sol, self.tela(sol, valor_0="42,00"), lambda: decisoes.marcar_paga(
            sol.pk, self.financeiro, None
        ))
        self.assertEqual((self.situacao_de(sol), sol.pago), ("aguardando_gestor", False))

    def test_ultima_assinatura_nao_conclui_o_documento_trocado(self):
        sol = self.aprovada()
        request = RequestFactory().get("/")
        request.user = self.financeiro
        decisoes.marcar_paga(sol.pk, self.financeiro, request)
        sol.refresh_from_db()
        doc = assinaturas.documento_atual(sol)
        assinaturas.assinar(sol, self.dono, doc.sha256, "ip", "nav")
        erros = self.durante_a_edicao(
            sol, self.tela(sol, descricao_0="outro texto"),
            lambda: assinaturas.assinar(sol, self.chefe, doc.sha256, "ip", "nav"),
        )
        self.assertEqual(len(erros), 1)
        self.assertFalse(sol.concluido)
        self.assertEqual(assinaturas.documento_atual(sol).assinaturas.count(), 0)

    def test_exclusao_da_pessoa_nao_leva_o_pedido_pago_neste_instante(self):
        sol = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO)
        erros = self.durante_a_edicao(
            sol, self.tela(sol, status_admin="pago_aguardando_assinaturas"), lambda: self.excluir(self.dono)
        )
        self.assertIn("em andamento feitos por esta pessoa", erros[0])
        self.assertTrue(S.objects.filter(pk=sol.pk, pago=True).exists())

    def excluir(self, pessoa):
        privacidade.excluir(pessoa, self.financeiro)

    def rejeitado(self):
        return self.solicitacao(status=REJEITADO, status_gestor=REJEITADO, nome_gestor=self.chefe.email)

    def test_exclusao_da_pessoa_nao_leva_o_pedido_aprovado_neste_instante(self):
        sol = self.rejeitado()
        erros = self.durante_a_edicao(
            sol, self.tela(sol, status_admin="aguardando_pagamento"), lambda: self.excluir(self.dono)
        )
        self.assertIn("em andamento feitos por esta pessoa", erros[0])
        self.assertEqual(self.situacao_de(sol), "aguardando_pagamento")

    def test_edicao_recusada_nao_atrapalha_a_exclusao_da_pessoa(self):
        import intra.views.reembolso as tela

        sol, respostas = self.rejeitado(), []
        cliente, dados = self.cliente(self.financeiro), self.tela(sol, centro_custo="")
        erros = self.durante(
            lambda: respostas.append(cliente.post(self.url(sol), dados).status_code),
            lambda: self.excluir(self.dono), sol, (tela, "_mostrar_edicao"),
        )
        self.assertEqual((respostas, erros), ([200], []))
        self.assertFalse(User.objects.filter(pk=self.dono.pk).exists())

    def test_reenvio_e_exclusao_de_quem_pediu_ou_do_gestor(self):
        for pessoa, motivo in ((self.dono, "feitos por esta pessoa"), (self.chefe, "dependem desta pessoa")):
            with self.subTest(motivo):
                sol = self.rejeitado()
                cliente, dados = self.cliente(self.dono), self.tela(sol, editar_id=sol.pk, valor_0="11,00", acao="enviar")
                erros = self.durante(
                    lambda: cliente.post(reverse("intra:reembolso"), dados), lambda: self.excluir(pessoa), sol,  # noqa: B023
                )
                self.assertIn(motivo, erros[0])
                self.assertEqual((sol.status, sol.gestor, sol.valor_total), (PENDENTE, self.chefe, 11))
                S.objects.all().delete()

    def test_decidir_pedido_excluido_neste_instante_avisa(self):
        sol = self.aprovada()
        cliente = self.cliente(self.financeiro)
        erros = self.durante(
            lambda: cliente.post(reverse("intra:reembolso_admin_excluir", args=[sol.pk])),
            lambda: decisoes.marcar_paga(sol.pk, self.financeiro, None), sol, (privacidade, "apagar_pedido"),
        )
        self.assertEqual(erros, ["Esta solicitação não existe mais."])

    def test_financeiro_nao_se_exclui_mutuamente(self):
        outra, erros = self.pessoa("fin2", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO), []
        conferir = privacidade.impedimentos

        def rodar():
            try:
                privacidade.excluir(self.financeiro, outra)
            except Exception as erro:
                erros.append(str(erro))
            finally:
                connections.close_all()

        linha = threading.Thread(target=rodar)

        def no_meio(*args):
            motivos = conferir(*args)
            if threading.current_thread() is not linha:
                linha.start()
                linha.join(1)
            return motivos

        with patch.object(privacidade, "impedimentos", no_meio):
            privacidade.excluir(outra, self.financeiro)
        linha.join(20)
        self.assertEqual(erros, ["A sua conta não está mais ativa."])
        self.assertTrue(User.objects.filter(pk=self.financeiro.pk, is_active=True).exists())

    def test_dois_cliques_em_excluir_a_pessoa(self):
        sol = self.rejeitado()
        cliente, codigos = self.cliente(self.financeiro), []
        url = reverse("intra:cadastro_dados", args=[self.dono.pk])
        dados = {"acao": "excluir", "senha": SENHA}
        erros = self.durante(
            lambda: self.excluir(self.dono), lambda: codigos.append(cliente.post(url, dados, follow=True).status_code),
            sol, (privacidade, "apagar_pedido"),
        )
        self.assertEqual((erros, codigos), ([], [200]))

    def test_tela_de_assinar_nao_guarda_documento_de_pagamento_desfeito(self):
        for envio in (None, {"aceite": "on", "senha": SENHA}):
            with self.subTest(envio):
                sol = self.aprovada()
                request = RequestFactory().get("/")
                request.user = self.financeiro
                decisoes.marcar_paga(sol.pk, self.financeiro, request)
                cliente, url, codigos = self.cliente(self.dono), reverse("intra:reembolso_assinar", args=[sol.pk]), []
                abrir = lambda: codigos.append((cliente.post(url, envio) if envio else cliente.get(url)).status_code)  # noqa: B023, E731
                sol.refresh_from_db()
                erros = self.durante_a_edicao(sol, self.tela(sol, status_admin="aguardando_pagamento"), abrir)
                self.assertEqual((erros, codigos, sol.pago), ([], [302], False))
                self.assertIsNone(assinaturas.documento_atual(sol))
