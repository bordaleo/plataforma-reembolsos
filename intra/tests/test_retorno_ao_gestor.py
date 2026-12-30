"""Quando o pedido muda depois da aprovação, o gestor aprova de novo. E o histórico mostra o antes e o depois."""
from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from intra import decisoes, gestores, privacidade, situacao
from intra.formulario import _duas_casas, _km_guardado
from intra.models import GestorAutorizado, RegraUsuario, VALOR_KM_PADRAO, TipoDespesa

from .base import BaseReembolso, PDF, S, User
from .test_edicao_do_financeiro import APROVADO, PENDENTE, REJEITADO, ComFinanceiro, Edicao


class Itens(Edicao):
    """Os itens do pedido são iguais aos que a tela manda, para só contar o que o teste muda."""

    def solicitacao(self, **campos):
        sol = super().solicitacao(**{
            "centro_custo": "Área", "pix_banco": "Banco", "pix_cpf": "52998224725", "gestor": self.chefe, **campos,
        })
        sol.itens.update(tipo_despesa="PASSAGENS", cod_despesa="1", data_despesa="2026-01-10")
        return sol


class ReenvioAposRejeicaoTest(Itens, BaseReembolso):
    def rejeitada(self, **campos):
        return self.solicitacao(**{
            "status": REJEITADO, "status_gestor": APROVADO, "status_gestor_admin": REJEITADO,
            "motivo_rejeicao_gestor_admin": "confira", "aprovado_por_gestor": self.chefe,
            "aprovado_em_gestor": timezone.now(), **campos,
        })

    def reenviar(self, sol, dono=None, **campos):
        mail.outbox.clear()
        resposta = self.entrar(dono or self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, acao="enviar", **campos), follow=True
        )
        sol.refresh_from_db()
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_mudanca_no_que_o_gestor_aprovou_volta_para_ele(self):
        casos = {
            "valor": ({"valor_0": "11,00"}, "R$ 10,00 → R$ 11,00"),
            "valor menor": ({"valor_0": "9,00"}, "R$ 10,00 → R$ 9,00"),
            "descrição": ({"descricao_0": "táxi"}, "'recibo, Passagens de Ônibus, código 1, 10/01/2026, R$ 10,00' → 'táxi, "),
            "data": ({"data_despesa_0": "2026-01-11"}, "11/01/2026"),
            "centro de custo": ({"centro_custo": "Outra"}, "Centro de custo: 'Área' → 'Outra'"),
            "comprovante": (
                {"anexo_0": SimpleUploadedFile("novo.pdf", PDF)}, "Comprovante do item 1 incluído"
            ),
        }
        for nome, (campos, texto) in casos.items():
            with self.subTest(nome):
                sol = self.rejeitada()
                aviso = self.reenviar(sol, **campos)
                self.assertIn("volta ao gestor antes do financeiro", aviso)
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor")
                self.assertEqual((sol.aprovado_por_gestor, sol.aprovado_em_gestor), (None, None))
                self.assertEqual([m.to for m in mail.outbox], [[self.chefe.email]])
                self.assertIn("já tinha sido aprovado e mudou", mail.outbox[0].body)
                self.assertIn(texto, sol.historico.get().descricao)
                self.assertIn("O pedido voltou ao gestor.", sol.historico.get().descricao)

    def test_mudar_so_o_pagamento_volta_ao_financeiro(self):
        sol = self.rejeitada()
        self.assertNotIn("volta ao gestor", self.reenviar(
            sol, forma_pagamento="TRANSFERENCIA", transf_banco="Banco", transf_agencia="1", transf_conta_numero="2",
            transf_conta_tipo="Corrente", transf_cpf="52998224725",
        ))
        self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_gestor_admin", self.chefe))

    def test_trocar_o_gestor_pede_a_aprovacao_do_novo(self):
        sol = self.rejeitada()
        self.reenviar(sol, nome_gestor=self.outro_gestor.email)
        self.assertEqual((self.situacao_de(sol), sol.gestor), ("aguardando_gestor", self.outro_gestor))
        self.assertEqual([m.to for m in mail.outbox], [[self.outro_gestor.email]])

    def test_gestor_recusado_nao_volta_a_ser_indicado(self):
        GestorAutorizado.objects.create(email="recusado@example.test", situacao=GestorAutorizado.RECUSADO)
        sol = self.rejeitada()
        self.assertIn("não autorizou", self.reenviar(sol, nome_gestor="recusado@example.test"))
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor_admin")

    def test_gestor_que_saiu_pede_outro(self):
        def desativado():
            User.objects.filter(pk=self.chefe.pk).update(is_active=False)

        def sem_papel():
            User.objects.filter(pk=self.chefe.pk).update(is_active=True)
            self.chefe.regras_usuario.all().delete()
            GestorAutorizado.objects.create(email=self.chefe.email, situacao=GestorAutorizado.RECUSADO)

        for sair in (desativado, sem_papel):
            with self.subTest(sair.__name__):
                sol = self.rejeitada()
                sair()
                self.assertIn("Indique outra pessoa", self.reenviar(sol, valor_0="11,00"))
                self.assertEqual((self.situacao_de(sol), sol.valor_total), ("rejeitado_gestor_admin", 10))

    def test_gestor_desativado_nao_e_indicado_nem_na_lista_autorizada(self):
        GestorAutorizado.objects.create(email=self.chefe.email, situacao=GestorAutorizado.AUTORIZADO)
        User.objects.filter(pk=self.chefe.pk).update(is_active=False)
        self.assertIn("está desativada", self.reenviar(self.rejeitada(), valor_0="11,00"))

    def test_aprovacao_de_conta_desativada_nao_vale_no_reenvio(self):
        """Sem entrar, a pessoa não assinaria o documento."""
        sol = self.rejeitada()
        User.objects.filter(pk=self.chefe.pk).update(is_active=False)
        self.assertIn("está desativada", self.reenviar(sol, pix_chave="outra"))
        self.assertIn("volta ao gestor", self.reenviar(sol, pix_chave="outra", nome_gestor=self.outro_gestor.email))
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_sem_gestor_nao_reenvia(self):
        sol = self.rejeitada(gestor=None, nome_gestor=None)
        self.assertIn("Informe o e-mail do gestor", self.reenviar(sol, nome_gestor="", valor_0="11,00"))
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor_admin")

    def test_item_antigo_sem_km_guardado_nao_conta_como_mudanca(self):
        sol = self.rejeitada()
        sol.itens.update(tipo_despesa="DESLOCAMENTO", valor="12.00", anexo="recibo.pdf")
        S.objects.filter(pk=sol.pk).update(valor_total="12.00")
        sol.refresh_from_db()
        km = str(sol.itens.get().valor / VALOR_KM_PADRAO)
        self.assertIn("Nenhuma alteração", self.reenviar(sol, tipo_despesa_0="DESLOCAMENTO", km_0=km))


    def test_valor_antigo_que_nenhum_km_alcanca_nao_muda(self):
        sol = self.rejeitada(valor_total="10.06")
        sol.itens.update(tipo_despesa="DESLOCAMENTO", valor="10.06", anexo="recibo.pdf")
        sol.refresh_from_db()
        km = _km_guardado(sol.itens.get())
        self.assertNotEqual(_duas_casas(km * VALOR_KM_PADRAO), sol.valor_total)
        self.assertIn("Nenhuma alteração", self.reenviar(sol, tipo_despesa_0="DESLOCAMENTO", km_0=str(km)))
        self.reenviar(sol, tipo_despesa_0="DESLOCAMENTO", km_0=str(km + 1))
        self.assertEqual((self.situacao_de(sol), sol.valor_total > 10), ("aguardando_gestor", True))

    def test_espaco_e_quebra_guardados_nao_contam_como_mudanca(self):
        sol = self.rejeitada(centro_custo="Área ")
        sol.itens.update(descricao="táxi  até\r\naqui ", cod_despesa="1 ", km="9.09")
        self.assertIn("Nenhuma alteração", self.reenviar(sol, descricao_0="táxi atéaqui"))

    def test_campos_que_juntos_dao_o_mesmo_texto_contam_como_mudanca(self):
        sol = self.rejeitada()
        sol.itens.update(anexo="recibo.pdf")
        TipoDespesa.objects.create(codigo="PASSAGENS, CÓDIGO 1", nome="Outra passagem", anexo_opcional=True)
        self.reenviar(sol, tipo_despesa_0="PASSAGENS, código 1", cod_despesa_0="", forma_pagamento="")
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_valor_maior_no_reenvio_tambem_e_so_do_gestor(self):
        for por_rascunho in (False, True):
            with self.subTest(por_rascunho):
                sol = self.rejeitada()
                if por_rascunho:
                    self.entrar(self.dono).post(reverse("intra:reembolso"), self.tela(
                        sol, editar_id=sol.pk, acao="rascunho", valor_0="50,00", nome_gestor=""
                    ))
                    self.assertIn("Valor total: R$ 10,00 → R$ 50,00", sol.historico.get().descricao)
                    self.assertIn("Informe o e-mail do gestor", self.reenviar(sol, valor_0="50,00", nome_gestor=""))
                self.assertIn("volta ao gestor", self.reenviar(sol, valor_0="50,00"))
                self.assertIn(
                    "pelo gestor administrativo: confira.", sol.historico.order_by("-pk").first().descricao
                )
                self.entrar(self.financeiro).post(
                    self.url(sol), self.tela(sol, valor_0="50,00", status_admin="pago_aguardando_assinaturas")
                )
                self.assertEqual((self.situacao_de(sol), sol.pago), ("aguardando_gestor", False))

    def test_rascunho_de_pedido_que_o_gestor_rejeitou_nao_prende(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=REJEITADO, motivo_rejeicao_gestor="caro", aprovado_por_gestor=self.chefe,
            aprovado_em_gestor=timezone.now(),
        )
        self.entrar(self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, acao="rascunho", valor_0="50,00")
        )
        self.assertNotIn("volta ao gestor", self.reenviar(sol, valor_0="50,00"))
        self.assertFalse(sol.so_gestor_decide)
        self.assertIn("pelo gestor: caro.", sol.historico.order_by("-pk").first().descricao)


class TelaDeAprovarAntigaTest(Itens, BaseReembolso):
    """Quem aprova ou paga confirma o que a tela dele mostrava, não o que o pedido virou."""

    def setUp(self):
        super().setUp()
        self.quando = (timezone.localdate() + timedelta(days=5)).isoformat()

    def mandar(self, quem, rota, pedidos, versoes, **dados):
        args = [] if rota == "reembolso_decidir_lote" else [pedidos[0].pk]
        dados = {"acao": "aprovar", "ids_csv": ",".join(str(p.pk) for p in pedidos), "versoes": versoes, **dados}
        resposta = self.entrar(quem).post(reverse(f"intra:{rota}", args=args), dados, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_nao_aprova_nem_paga_o_que_mudou(self):
        no_financeiro = {"status_gestor": APROVADO}
        pagavel = {**no_financeiro, "status_gestor_admin": APROVADO, "status": S.STATUS_AGUARDANDO_PAGAMENTO}
        pagar = {"marcar_como_pago": "on"}
        casos = [
            (self.chefe, "reembolso_decidir", {}, {}),
            (self.chefe, "reembolso_decidir_lote", {}, {}),
            (self.financeiro, "reembolso_decidir", no_financeiro, {}),
            (self.financeiro, "reembolso_decidir_lote", no_financeiro, pagar),
            (self.financeiro, "reembolso_programar_pagamento", no_financeiro, pagar),
            (self.financeiro, "reembolso_programar_pagamento", pagavel, {"data_pagamento": self.quando}),
            (self.financeiro, "reembolso_marcar_pago", pagavel, {}),
        ]
        for quem, rota, campos, dados in casos:
            with self.subTest(quem.email, rota=rota, dados=dados):
                sol = self.solicitacao(**campos)
                antiga, antes = self.versoes(sol), self.situacao_de(sol)
                S.objects.filter(pk=sol.pk).update(valor_total=50)
                mail.outbox.clear()
                for versoes in (antiga, "", f"{sol.pk}:", f"{sol.pk}:é", "x:y"):
                    aviso = self.mandar(quem, rota, [sol], versoes, **dados)
                    self.assertRegex(aviso, "mudou enquanto|Mudaram enquanto")
                    self.assertIn(f"#{sol.pk}", aviso)
                self.assertEqual((self.situacao_de(sol), sol.pago, self.acoes(sol)), (antes, False, []))
                self.assertEqual(mail.outbox, [])
                self.mandar(quem, rota, [sol], self.versoes(sol), **dados)
                self.assertNotEqual((self.situacao_de(sol), self.acoes(sol)), (antes, []))

    def test_endereco_de_origem_malformado_volta_a_fila(self):
        for rota in ("reembolso_decidir", "reembolso_decidir_lote"):
            with self.subTest(rota):
                sol = self.solicitacao()
                r = self.entrar(self.chefe).post(
                    reverse(f"intra:{rota}", args=[] if rota.endswith("lote") else [sol.pk]),
                    {"acao": "aprovar", "ids_csv": sol.pk, "versoes": self.versoes(sol)}, HTTP_REFERER="http://[x/?page=2",
                )
                self.assertRedirects(r, reverse("intra:aprovar_reembolsos"), fetch_redirect_response=False)
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor_admin")

    def test_no_lote_so_fica_de_fora_o_que_mudou(self):
        igual, mudou = self.solicitacao(), self.solicitacao()
        versoes = self.versoes(igual, mudou)
        mudou.itens.update(descricao="outra")
        aviso = self.mandar(self.chefe, "reembolso_decidir_lote", [igual, mudou], versoes)
        self.assertIn("1 solicitação aprovada", aviso)
        self.assertIn(f"não foram aprovados: #{mudou.pk}.", aviso)
        self.assertEqual((self.situacao_de(igual), self.situacao_de(mudou)),
                         ("aguardando_gestor_admin", "aguardando_gestor"))

    def test_rejeitar_nao_depende_da_tela_nem_perde_o_motivo(self):
        sol = self.solicitacao()
        antiga = self.versoes(sol)
        S.objects.filter(pk=sol.pk).update(valor_total=50)
        self.mandar(self.chefe, "reembolso_decidir", [sol], antiga, acao="rejeitar", motivo_rejeicao="caro")
        self.assertEqual((self.situacao_de(sol), sol.motivo_rejeicao_gestor), ("rejeitado_gestor", "caro"))

    def test_as_telas_trazem_a_versao(self):
        esperando = self.solicitacao()
        tela = self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")).context["tela"]
        self.assertEqual(tela["versoes"], {esperando.pk: situacao.versao(esperando.pk)})
        pagavel = self.aprovada()
        agendado = self.aprovada(
            status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada=timezone.localdate() + timedelta(days=3)
        )
        lista = self.entrar(self.financeiro).get(reverse("intra:ultimos_reembolsos"))
        self.assertContains(lista, f'name="versoes" value="{self.versoes(pagavel)}"')
        self.assertContains(lista, f'data-versao="{situacao.versao(agendado.pk)}"')


class AumentoPeloFinanceiroTest(Itens, ComFinanceiro):
    APROVADAS = {
        "aguardando_gestor_admin": {"status": PENDENTE, "status_gestor_admin": PENDENTE},
        "aguardando_pagamento": {},
        "pagamento_agendado": {
            "status": S.STATUS_PAGAMENTO_AGENDADO, "data_pagamento_programada": timezone.localdate() + timedelta(days=3)
        },
    }

    def aprovada(self, **campos):
        return super().aprovada(**{
            "aprovado_por_gestor": self.chefe, "aprovado_em_gestor": timezone.now(), **campos
        })

    def test_valor_maior_volta_ao_gestor(self):
        for situacao_antes, campos in self.APROVADAS.items():
            with self.subTest(situacao_antes):
                mail.outbox.clear()
                sol = self.aprovada(**campos)
                self.assertEqual(self.situacao_de(sol), situacao_antes)
                self.assertIn("voltou ao gestor", self.salvar(sol, valor_0="10,01"))
                self.assertEqual((self.situacao_de(sol), sol.status_gestor_admin), ("aguardando_gestor", PENDENTE))
                self.assertEqual((sol.aprovado_por_gestor, sol.data_pagamento_programada), (None, None))
                self.assertEqual([m.to for m in mail.outbox], [[self.chefe.email]])
                self.assertIn("já tinha sido aprovado e mudou", mail.outbox[0].body)
                descricao = sol.historico.get().descricao
                self.assertIn("Valor total: R$ 10,00 → R$ 10,01", descricao)
                self.assertIn("→ 'Aguarda gestor'", descricao)
                self.assertIn("O valor aumentou, e o pedido voltou ao gestor.", descricao)

    def test_escolher_aguarda_gestor_ao_aumentar_tambem_avisa(self):
        rejeitado = {"status": REJEITADO, "status_gestor_admin": REJEITADO, "motivo_rejeicao_gestor_admin": "x"}
        for campos in ({}, rejeitado):
            with self.subTest(campos):
                mail.outbox.clear()
                sol = self.aprovada(**campos)
                self.assertIn("voltou ao gestor", self.salvar(sol, valor_0="50,00", status_admin="aguardando_gestor"))
                self.assertEqual([m.to for m in mail.outbox], [[self.chefe.email]])
                self.assertIn("e o pedido voltou ao gestor.", sol.historico.get().descricao)

    def test_erro_ao_aumentar_mantem_na_tela_o_valor_digitado(self):
        sol = self.aprovada()
        resposta = self.client.post(self.url(sol), self.tela(sol, valor_0="50,00", nome_gestor=""))
        self.assertIn("indique o gestor", " ".join(str(m) for m in resposta.context["messages"]))
        self.assertEqual(resposta.context["tela"]["solicitacao"]["itens"][0]["valor"], 50)
        self.assertEqual(sol.itens.get().valor, 10)

    def test_marca_que_sobrou_nao_trava_pedido_ja_aprovado(self):
        """A versão anterior aprova sem baixar a marca."""
        sol = self.aprovada(so_gestor_decide=True)
        self.salvar(sol, status_admin="aguardando_gestor_admin")
        self.assertEqual((self.situacao_de(sol), sol.so_gestor_decide), ("aguardando_gestor_admin", False))

    def test_valor_menor_ou_texto_nao_volta_mas_fica_no_historico(self):
        casos = {"menor": ({"valor_0": "9,00"}, "R$ 10,00 → R$ 9,00"), "texto": ({"descricao_0": "táxi"}, "'táxi, ")}
        for nome, (campos, texto) in casos.items():
            with self.subTest(nome):
                sol = self.aprovada()
                self.salvar(sol, **campos)
                self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_pagamento", self.chefe))
                self.assertIn(texto, sol.historico.get().descricao)

    def test_itens_trocados_com_o_mesmo_total_aparecem_no_historico(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="4,00", **{
            "tipo_despesa_1": "PASSAGENS", "cod_despesa_1": "2", "data_despesa_1": "2026-01-12",
            "descricao_1": "almoço", "valor_1": "6,00", "anexo_1": SimpleUploadedFile("a.pdf", PDF),
        })
        self.assertEqual((sol.valor_total, self.situacao_de(sol)), (10, "aguardando_pagamento"))
        descricao = sol.historico.get().descricao
        self.assertIn("Item 1: 'recibo, Passagens de Ônibus, código 1, 10/01/2026, R$ 10,00' → 'recibo, ", descricao)
        self.assertIn("Item 2 incluído: 'almoço, Passagens de Ônibus, código 2, 12/01/2026, R$ 6,00'", descricao)
        dados = self.tela(sol, valor_1="10,00")
        for campo in ("tipo_despesa", "cod_despesa", "data_despesa", "descricao"):
            dados[f"{campo}_1"] = dados.pop(f"{campo}_0")
        del dados["valor_0"]
        dados["anexo_1"] = SimpleUploadedFile("b.pdf", PDF)
        self.salvar(sol, dados)
        ultima = sol.historico.order_by("-pk").first().descricao
        self.assertIn("Item 1 retirado: 'recibo, Passagens de Ônibus, código 1, 10/01/2026, R$ 4,00'", ultima)
        self.assertIn("Comprovante do item 2 trocado", ultima)

    def test_financeiro_nao_decide_no_lugar_do_gestor(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        amanha = timezone.localdate() + timedelta(days=1)
        for alvo in situacao.STATUS_ADMIN_LABELS:
            if alvo == "aguardando_gestor":
                continue
            with self.subTest(alvo):
                self.salvar(sol, valor_0="50,00", status_admin=alvo, motivo_rejeicao="não", data_pagamento=str(amanha))
                self.assertEqual((self.situacao_de(sol), sol.valor_total), ("aguardando_gestor", 50))
        for campos in (
            {"acao": "aprovar"}, {"acao": "aprovar", "marcar_como_pago": "on"},
            {"acao": "rejeitar", f"motivo_{sol.pk}": "x"},
        ):
            with self.subTest(lote=campos):
                self.client.post(reverse("intra:reembolso_decidir_lote"), {
                    "ids": [sol.pk], "versoes": self.versoes(sol), **campos
                })
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor")
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.pagar_ou_agendar(sol.pk, self.financeiro, None)
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.decidir_como_gestor(sol.pk, self.financeiro, True, None)

    def test_dividir_em_dois_passos_nao_dispensa_o_gestor(self):
        """Devolver antes, aumentar e só depois aprovar no lugar dele; ou reduzir de volta."""
        sol = self.aprovada()
        self.salvar(sol, status_admin="aguardando_gestor")
        self.salvar(sol, valor_0="50,00")
        for valor in ("50,00", "10,00"):
            self.assertIn("só o gestor indicado", self.salvar(sol, valor_0=valor, status_admin="aguardando_pagamento"))
            self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_aumentar_e_escolher_outra_situacao_nao_grava_nada(self):
        for alvo in ("pago_aguardando_assinaturas", "rejeitado_gestor_admin"):
            with self.subTest(alvo):
                sol = self.aprovada()
                self.assertIn("só o gestor indicado", self.salvar(
                    sol, valor_0="50,00", status_admin=alvo, motivo_rejeicao="x"
                ))
                self.assertEqual((self.situacao_de(sol), sol.valor_total), ("aguardando_pagamento", 10))
                self.assertFalse(sol.so_gestor_decide or sol.historico.exists())

    def test_gestor_aprova_e_o_financeiro_segue(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        request = self.client.get(reverse("intra:privacidade")).wsgi_request
        decisoes.decidir_como_gestor(sol.pk, self.chefe, True, request)
        self.assertEqual((self.situacao_de(sol), sol.so_gestor_decide), ("aguardando_gestor_admin", False))
        self.salvar(sol, valor_0="50,00", status_admin="aguardando_pagamento")
        self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_pagamento", self.chefe))

    def test_gestor_rejeita_e_o_financeiro_nao_reverte(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        request = self.client.get(reverse("intra:privacidade")).wsgi_request
        decisoes.decidir_como_gestor(sol.pk, self.chefe, False, request, motivo="caro")
        self.assertIn("só o gestor indicado", self.salvar(sol, valor_0="50,00", status_admin="aguardando_pagamento"))
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor")

    def test_aumento_em_pedido_rejeitado_passa_pelo_gestor_no_reenvio(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=APROVADO, status_gestor_admin=REJEITADO, motivo_rejeicao_gestor_admin="x",
        )
        self.salvar(sol, valor_0="50,00", motivo_rejeicao="x")
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor_admin")
        self.entrar(self.dono).post(reverse("intra:reembolso"), self.tela(
            sol, editar_id=sol.pk, acao="enviar", valor_0="50,00", forma_pagamento="",
        ))
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_trocar_o_gestor_e_a_saida_quando_ele_nao_pode(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        mail.outbox.clear()
        self.salvar(sol, valor_0="50,00", nome_gestor=self.outro_gestor.email)
        self.assertEqual([m.to for m in mail.outbox], [[self.outro_gestor.email]])
        self.assertEqual((sol.gestor, self.situacao_de(sol)), (self.outro_gestor, "aguardando_gestor"))

    def test_sem_gestor_o_aumento_pede_um(self):
        for gestor, aviso in (("", "indique o gestor"), (self.dono.email, "não pode ser quem fez o pedido")):
            with self.subTest(gestor):
                sol = self.aprovada(gestor=None, nome_gestor=None)
                self.assertIn(aviso, self.salvar(sol, valor_0="50,00", nome_gestor=gestor))
                self.assertEqual((sol.valor_total, self.situacao_de(sol)), (10, "aguardando_pagamento"))
                self.salvar(sol, valor_0="50,00")
                self.assertEqual((sol.gestor, self.situacao_de(sol)), (self.chefe, "aguardando_gestor"))

    def test_aumento_confere_se_o_gestor_ainda_pode(self):
        sol = self.aprovada()
        User.objects.filter(pk=self.chefe.pk).update(is_active=False)
        self.assertIn("está desativada", self.salvar(sol, valor_0="50,00"))
        self.assertEqual(sol.valor_total, 10)
        self.assertIn("modificada com sucesso", self.salvar(sol, valor_0="9,00"))  # sem aumento, segue como estava

    def test_pedido_pago_nao_aumenta(self):
        pagas = {"pago": {}, "concluído": {"concluido": True, "status": S.STATUS_CONCLUIDO}}
        for nome, campos in pagas.items():
            for alvo in (None, "aguardando_gestor"):
                with self.subTest(nome, alvo=alvo):
                    sol = self.aprovada()
                    self.pagar(sol)
                    S.objects.filter(pk=sol.pk).update(**campos or {"pago": True})
                    sol.refresh_from_db()
                    acoes = self.acoes(sol)
                    escolha = {"status_admin": alvo} if alvo else {}
                    self.assertIn("já foi pago", self.salvar(sol, valor_0="50,00", **escolha))
                    self.assertEqual((sol.valor_total, sol.pago, self.acoes(sol)), (10, True, acoes))

    def test_pedido_que_voltou_impede_excluir_o_gestor(self):
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")
        with self.assertRaises(privacidade.NaoPodeExcluir):
            privacidade.excluir(self.chefe, self.financeiro)

    def test_financeiro_que_tambem_e_gestor_so_decide_se_for_o_indicado(self):
        self.financeiro.regras_usuario.create(role=RegraUsuario.ROLE_GESTOR)
        sol = self.aprovada()
        self.salvar(sol, valor_0="50,00")
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")
        with self.assertRaises(decisoes.NaoPermitido):
            decisoes.decidir_como_gestor(sol.pk, self.financeiro, True, None)


class RascunhoDoRejeitadoTest(Itens, BaseReembolso):
    """Guardar como rascunho não muda para quem o pedido volta: isso depende do que mudou nele."""

    def rejeitada(self, **campos):
        return self.solicitacao(**{
            "status": REJEITADO, "status_gestor": APROVADO, "status_gestor_admin": REJEITADO,
            "motivo_rejeicao_gestor_admin": "confira", "aprovado_por_gestor": self.chefe,
            "aprovado_em_gestor": timezone.now(), **campos,
        })

    def mandar(self, sol, acao, **campos):
        mail.outbox.clear()
        resposta = self.entrar(self.dono).post(
            reverse("intra:reembolso"), self.tela(sol, editar_id=sol.pk, acao=acao, **campos), follow=True
        )
        sol.refresh_from_db()
        return " ".join(str(m) for m in resposta.context["messages"])

    def test_mudar_so_o_pagamento_volta_ao_financeiro(self):
        sol = self.rejeitada()
        for _ in range(2):  # o segundo rascunho parte do primeiro
            self.mandar(sol, "rascunho", pix_chave="outra")
            self.assertEqual((sol.status, sol.aprovacao_guardada), (S.STATUS_RASCUNHO, True))
        aviso = self.mandar(sol, "enviar", pix_chave="outra")
        self.assertNotIn("volta ao gestor", aviso)
        self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_gestor_admin", self.chefe))
        self.assertEqual([m.to for m in mail.outbox], [[self.financeiro.email]])
        self.assertFalse(sol.aprovacao_guardada)

    def test_mudar_o_que_o_gestor_aprovou_volta_a_ele(self):
        casos = {"valor": {"valor_0": "11,00"}, "menor": {"valor_0": "9,00"}, "texto": {"descricao_0": "táxi"},
                 "gestor": {"nome_gestor": self.outro_gestor.email}}
        for nome, campos in casos.items():
            for no_rascunho in (True, False):
                with self.subTest(nome, no_rascunho=no_rascunho):
                    sol = self.rejeitada()
                    self.mandar(sol, "rascunho", **(campos if no_rascunho else {}))
                    self.assertEqual(sol.aprovacao_guardada, not no_rascunho)
                    self.mandar(sol, "enviar", **campos)
                    self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("aguardando_gestor", None))

    def test_segundo_rascunho_mudado_tambem_volta_a_ele(self):
        sol = self.rejeitada()
        for valor, guardada in (("10,00", True), ("50,00", False), ("10,00", False)):
            self.mandar(sol, "rascunho", valor_0=valor)
            self.assertEqual(sol.aprovacao_guardada, guardada)
        self.mandar(sol, "enviar")
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_mudar_e_desfazer_no_rascunho_tambem_volta_a_ele(self):
        sol = self.rejeitada()
        self.mandar(sol, "rascunho", valor_0="50,00")
        self.mandar(sol, "rascunho")
        self.mandar(sol, "enviar")
        self.assertEqual((self.situacao_de(sol), sol.valor_total), ("aguardando_gestor", 10))

    def test_rascunho_anterior_a_regra_volta_ao_gestor(self):
        sol = self.rejeitada(
            status=S.STATUS_RASCUNHO, status_gestor=S.STATUS_RASCUNHO, status_gestor_admin=S.STATUS_RASCUNHO
        )
        self.assertIn("volta ao gestor", self.mandar(sol, "enviar"))

    def test_gestor_que_saiu_enquanto_era_rascunho(self):
        sol = self.rejeitada()
        self.mandar(sol, "rascunho")
        User.objects.filter(pk=self.chefe.pk).update(is_active=False)
        self.mandar(sol, "enviar", nome_gestor=self.outro_gestor.email)
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_rejeitado_pelo_gestor_nunca_guarda_aprovacao(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=REJEITADO, motivo_rejeicao_gestor="caro", aprovado_em_gestor=timezone.now()
        )
        self.mandar(sol, "rascunho")
        self.assertFalse(sol.aprovacao_guardada)
        self.mandar(sol, "enviar")
        self.assertEqual(self.situacao_de(sol), "aguardando_gestor")

    def test_centavo_do_km_antigo_no_rascunho(self):
        sol = self.rejeitada(valor_total="10.06")
        sol.itens.update(tipo_despesa="DESLOCAMENTO", valor="10.06", anexo="recibo.pdf")
        sol.refresh_from_db()
        campos = {"tipo_despesa_0": "DESLOCAMENTO", "km_0": str(_km_guardado(sol.itens.get()))}
        self.mandar(sol, "rascunho", **campos)
        self.assertEqual((str(sol.valor_total), sol.aprovacao_guardada), ("10.06", True))

    def test_km_so_aparece_no_historico_do_item_que_o_tem(self):
        sol = self.rejeitada()
        sol.itens.update(anexo="recibo.pdf")
        self.mandar(sol, "enviar", tipo_despesa_0="DESLOCAMENTO", km_0="10")
        antes, depois = sol.historico.get().descricao.split("Item 1: ")[1].split(" → ")
        self.assertNotIn("km", antes)
        self.assertIn("10,00 km", depois)
        S.objects.filter(pk=sol.pk).update(
            status=REJEITADO, status_gestor=APROVADO, status_gestor_admin=REJEITADO
        )
        sol.refresh_from_db()
        self.mandar(sol, "enviar", valor_0="9,00")
        antes, depois = sol.historico.order_by("-pk").first().descricao.split("Item 1: ")[1].split(" → ")
        self.assertIn("10,00 km", antes)
        self.assertNotIn("km", depois)

    def test_rejeicao_do_gestor_nao_conta_como_volta(self):
        sol = self.solicitacao(status=REJEITADO, status_gestor=REJEITADO, motivo_rejeicao_gestor="caro")
        self.assertNotIn("volta ao gestor", self.mandar(sol, "enviar", valor_0="9,00"))
        self.assertNotIn("já tinha sido aprovado", mail.outbox[0].body)

    def test_conta_ativa_com_o_mesmo_email_basta(self):
        User.objects.create_user("antiga", self.outro_gestor.email.upper(), "x").delete()
        antiga = User.objects.create_user("antiga", "temporario@example.test", "x")
        User.objects.filter(pk=antiga.pk).update(email=self.outro_gestor.email, is_active=False)
        self.assertEqual(gestores.motivo_para_nao_indicar(self.outro_gestor.email), "")


class QuemRejeitaTest(Itens, ComFinanceiro):
    def test_depois_do_gestor_quem_rejeita_e_o_financeiro(self):
        for campos in ({}, {"status_gestor_admin": PENDENTE, "status": PENDENTE}, {"pago": True}):
            with self.subTest(campos):
                sol = self.aprovada(aprovado_por_gestor=self.chefe, **campos)
                antes = self.situacao_de(sol)
                aviso = self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="não")
                self.assertIn("escolha Rejeitado pelo financeiro", aviso)
                self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), (antes, self.chefe))
                self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="não")
                self.assertEqual((self.situacao_de(sol), sol.aprovado_por_gestor), ("rejeitado_gestor_admin", self.chefe))

    def test_quem_so_e_do_financeiro_nao_aprova_como_gestor(self):
        """O pedido indica quem foi gestor e hoje é só do financeiro."""
        for papel, acao in ((False, []), (True, ["Aprovada pelo gestor"])):
            with self.subTest(papel=papel):
                if papel:
                    RegraUsuario.objects.create(user=self.financeiro, role=RegraUsuario.ROLE_GESTOR)
                sol = self.solicitacao(nome_gestor=self.financeiro.email)
                S.objects.filter(pk=sol.pk).update(gestor=self.financeiro)
                self.salvar(sol, status_admin="aguardando_gestor_admin", nome_gestor=self.financeiro.email)
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor_admin")
                self.assertEqual(self.acoes(sol), [situacao.MODIFICADA, *acao])

    def test_so_a_decisao_atual_diz_quem_rejeitou(self):
        """O gestor rejeitou antes do reenvio; agora quem rejeita, e corrige o motivo, é o financeiro."""
        sol = self.solicitacao()
        decisoes.decidir_como_gestor(sol.pk, self.chefe, False, None, motivo="do gestor")
        sol.refresh_from_db()
        self.assertTrue(situacao.gestor_decidiu(sol))
        S.objects.filter(pk=sol.pk).update(status=PENDENTE, status_gestor=PENDENTE, motivo_rejeicao_gestor="")
        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="do financeiro")
        self.assertFalse(situacao.gestor_decidiu(sol))
        mail.outbox.clear()
        self.salvar(sol, motivo_rejeicao="corrigido")
        self.assertEqual(sol.motivo_rejeicao_gestor, "corrigido")
        self.assertFalse(situacao.gestor_decidiu(sol))

    def test_antes_do_gestor_o_financeiro_pode_rejeitar_por_ele(self):
        sol = self.solicitacao()
        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="não")
        self.assertEqual(self.situacao_de(sol), "rejeitado_gestor")

    def test_gestor_recebe_aviso_quando_o_pedido_passa_a_esperar_por_ele(self):
        sol = self.aprovada()
        self.salvar(sol, status_admin="aguardando_gestor")
        self.assertEqual([m.to for m in mail.outbox], [[self.chefe.email]])
        mail.outbox.clear()
        self.salvar(sol, pix_chave="outra")
        self.assertEqual(mail.outbox, [])
        self.salvar(sol, nome_gestor=self.outro_gestor.email)
        self.assertEqual([m.to for m in mail.outbox], [[self.outro_gestor.email]])

    def test_corrigir_o_motivo_em_pedido_que_so_o_gestor_decide(self):
        sol = self.solicitacao(
            status=REJEITADO, status_gestor=REJEITADO, motivo_rejeicao_gestor="caro", so_gestor_decide=True
        )
        self.assertIn("modificada com sucesso", self.salvar(sol, motivo_rejeicao="muito caro"))
        self.assertEqual((sol.motivo_rejeicao_gestor, sol.so_gestor_decide), ("muito caro", True))

    def test_concluido_sem_marca_de_pago_nao_aumenta(self):
        sol = self.aprovada(concluido=True, status=S.STATUS_CONCLUIDO)
        self.assertIn("já foi pago", self.salvar(sol, valor_0="50,00"))
        self.assertEqual(sol.valor_total, 10)


class LoteDizQuaisTest(Itens, BaseReembolso):
    def lote(self, quem, pedidos, **dados):
        return " ".join(str(m) for m in self.entrar(quem).post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids_csv": ",".join(str(p) for p in pedidos), **dados,
        }, follow=True).context["messages"])

    def test_cita_quem_saiu_da_fila(self):
        fica, decidido, excluido = (self.solicitacao() for _ in range(3))
        versoes, pks = self.versoes(fica, decidido, excluido), [fica.pk, decidido.pk, excluido.pk]
        S.objects.filter(pk=decidido.pk).update(status_gestor=APROVADO)
        excluido.delete()
        aviso = self.lote(self.chefe, pks, versoes=versoes)
        self.assertIn("1 solicitação aprovada", aviso)
        self.assertIn(f"Não esperam mais a sua decisão: #{pks[1]}, #{pks[2]}.", aviso)
        aviso = self.lote(self.chefe, pks, versoes=versoes)
        self.assertIn(f"Nada foi aprovado. Não esperam mais a sua decisão: #{pks[0]}, #{pks[1]}, #{pks[2]}.", aviso)

    def test_cita_quem_nao_pode_ser_decidido(self):
        certo, sem_quem = self.solicitacao(status_gestor=APROVADO), self.solicitacao(status_gestor=APROVADO)
        saiu = User.objects.create_user("saiu", "saiu@example.test", "x")
        User.objects.filter(pk=saiu.pk).update(is_active=False, username=f"excluido-{saiu.pk}")
        S.objects.filter(pk=sem_quem.pk).update(aprovado_por_gestor=saiu)
        aviso = self.lote(
            self.financeiro, [certo.pk, sem_quem.pk], versoes=self.versoes(certo, sem_quem), marcar_como_pago="on"
        )
        self.assertIn(f"Não foi possível aprovar: #{sem_quem.pk}.", aviso)
        self.assertTrue(S.objects.get(pk=certo.pk).pago)

    def test_lista_enorme_e_resumida(self):
        aviso = self.lote(self.chefe, range(900001, 900031))
        self.assertIn("#900020 e mais 10.", aviso)
        self.assertNotIn("#900021", aviso)


class QuemVeTest(Itens, BaseReembolso):
    def test_historico_vai_ao_gestor_so_enquanto_ele_decide(self):
        sol = self.solicitacao()
        sol.historico.create(usuario=self.financeiro, acao="Modificada pelo gestor administrativo", descricao="x")
        url = reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk])

        def linhas(quem):
            return len(self.entrar(quem).get(url).json()["historico"])

        self.assertEqual((linhas(self.chefe), linhas(self.financeiro)), (1, 1))
        S.objects.filter(pk=sol.pk).update(status_gestor=APROVADO)
        self.assertEqual((linhas(self.chefe), linhas(self.financeiro)), (0, 1))

    def test_versao_so_e_calculada_para_quem_paga(self):
        self.aprovada(aprovado_por_gestor=self.chefe)
        for quem, rota, vezes in (
            (self.chefe, "ultimos_reembolsos_gestor", 0), (self.financeiro, "ultimos_reembolsos", 1)
        ):
            with patch("intra.situacao.versao", return_value="v") as conta:
                self.assertEqual(len(self.entrar(quem).get(reverse(f"intra:{rota}")).context["pedidos"]), 1)
            self.assertEqual(conta.call_count, vezes)

    def test_pedido_excluido_durante_a_lista_fica_sem_versao(self):
        sol = self.solicitacao()
        self.assertEqual(list(situacao.versoes([sol.pk, 999999])), [sol.pk])

    def test_campo_da_tela_de_aprovar_leva_a_versao(self):
        sol = self.solicitacao(status_gestor=APROVADO, status_gestor_admin=APROVADO,
                               status=S.STATUS_AGUARDANDO_PAGAMENTO)
        espera = self.solicitacao(status_gestor=APROVADO)
        tela = self.entrar(self.financeiro).get(reverse("intra:aprovar_reembolsos"))
        self.assertEqual(tela.context["tela"]["versoes"], {p.pk: situacao.versao(p.pk) for p in (sol, espera)})
        self.assertContains(tela, 'name="versoes"', count=2)  # a decisão e a janela de pagamento
