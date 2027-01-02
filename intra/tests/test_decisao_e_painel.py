"""A aprovação do gestor só existe se foi dada, e pedido pago fica guardado também no painel."""
import smtplib
from datetime import datetime, timedelta, timezone as fuso
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib import admin
from django.core import mail
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from intra import assinaturas, comprovantes, correio, decisoes
from intra.models import RegraUsuario
from intra.pdf_reembolso import FALTOU_TEMPO

from .base import S, SENHA, BaseReembolso
from .test_edicao_do_financeiro import APROVADO, PENDENTE, REJEITADO, ComFinanceiro
from .test_retorno_ao_gestor import Itens

ERRO = ("error", "não foi possível gerar o documento")


class RejeicaoTest(Itens, ComFinanceiro):
    def test_rejeicao_do_financeiro_so_depois_da_aprovacao_do_gestor(self):
        casos = {
            "pendente": {},
            "rejeitado pelo gestor": {
                "status": REJEITADO, "status_gestor": REJEITADO, "motivo_rejeicao_gestor": "gasto pessoal",
            },
        }
        for nome, campos in casos.items():
            with self.subTest(nome):
                sol = self.solicitacao(**campos)
                aviso = self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="falta nota")
                self.assertIn("escolha Rejeitado pelo gestor", aviso)
                self.assertEqual(sol.status_gestor, campos.get("status_gestor", PENDENTE))
                self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="falta nota")
                self.assertEqual(self.situacao_de(sol), "rejeitado_gestor")

    def test_reenvio_de_pedido_que_o_gestor_nao_aprovou_volta_para_ele(self):
        for decisao, esperado in ((PENDENTE, "aguardando_gestor"), (APROVADO, "aguardando_gestor_admin")):
            with self.subTest(decisao):
                sol = self.solicitacao(status=REJEITADO, status_gestor=decisao, status_gestor_admin=REJEITADO)
                self.entrar(self.dono).post("/reembolso/", self.tela(sol, editar_id=sol.pk, acao="enviar", pix_chave="outra"))
                self.assertEqual(self.situacao_de(sol), esperado)

    def test_aprovar_pela_edicao_avisa_como_o_botao(self):
        casos = [("aguardando_gestor_admin", "Aprovada pelo Financeiro", 1), ("aguardando_pagamento", "Reembolso Aprovada -", 2)]
        for alvo, assunto, quantos in casos:
            with self.subTest(alvo):
                sol = self.solicitacao()
                mail.outbox.clear()
                self.salvar(sol, status_admin=alvo)
                self.assertEqual(len(mail.outbox), quantos)
                self.assertIn(assunto, mail.outbox[0].subject)
                self.salvar(sol, status_admin=alvo, descricao_0="outra")
                self.assertEqual(len(mail.outbox), quantos)

    def test_decisao_final_chega_ao_dono_e_ao_gestor_com_o_texto_de_cada_um(self):
        for aprovar, frase in ((True, "aprovado"), (False, "rejeitado pelo financeiro")):
            with self.subTest(frase):
                sol = self.solicitacao(status_gestor=APROVADO)
                mail.outbox.clear()
                if aprovar:
                    decisoes.aprovar_no_financeiro(sol.pk, self.financeiro)
                else:
                    decisoes.rejeitar_no_financeiro(sol.pk, self.financeiro, "falta nota")
                do_dono, do_gestor = mail.outbox
                self.assertEqual((do_dono.to, do_gestor.to), ([self.dono.email], [self.chefe.email]))
                for carta, nome, titulo in (
                    (do_dono, "Dono", f"Seu pedido foi {frase}"), (do_gestor, "Chefe", f"O pedido de Dono foi {frase}"),
                ):
                    self.assertIn(f"Olá {nome},", carta.body)
                    self.assertIn(f"\n{titulo}\n", carta.body)
                    self.assertIn(f"Olá, {nome}.", carta.alternatives[0][0])
                    self.assertIn(titulo, carta.alternatives[0][0])
                    self.assertEqual("falta nota" in carta.body, not aprovar)

    def test_dono_sem_email_nao_tira_a_carta_do_gestor(self):
        type(self.dono).objects.filter(pk=self.dono.pk).update(email="")
        for decidir, extra in ((decisoes.aprovar_no_financeiro, ()), (decisoes.rejeitar_no_financeiro, ("falta nota",))):
            with self.subTest(decidir.__name__):
                sol = self.solicitacao(status_gestor=APROVADO)
                mail.outbox.clear()
                decidir(sol.pk, self.financeiro, *extra)
                self.assertEqual([m.to for m in mail.outbox], [[self.chefe.email]])

    def test_dono_e_gestor_com_o_mesmo_email_recebem_um_so(self):
        sol = self.solicitacao(status_gestor=APROVADO)
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(email=self.dono.email.upper())
        mail.outbox.clear()
        decisoes.aprovar_no_financeiro(sol.pk, self.financeiro)
        self.assertEqual([m.to for m in mail.outbox], [[self.dono.email]])

    def test_o_email_diz_quem_decidiu(self):
        rejeitado, aprovado = self.solicitacao(), self.solicitacao()
        self.salvar(rejeitado, status_admin="rejeitado_gestor", motivo_rejeicao="falta nota")
        self.assertIn("rejeitado pelo financeiro, no lugar do gestor", mail.outbox[-1].body)
        self.assertIn("entre em contato com o financeiro", mail.outbox[-1].body)
        self.salvar(aprovado, status_admin="aguardando_gestor_admin")
        self.assertIn("aprovado pelo financeiro, no lugar do gestor", mail.outbox[-1].body)
        for acao, frase in (("aprovar", "aprovado pelo gestor"), ("rejeitar", "rejeitado pelo gestor")):
            mail.outbox.clear()
            sol = self.solicitacao()
            self.entrar(self.chefe).post(reverse("intra:reembolso_decidir", args=[sol.pk]), {
                "acao": acao, "motivo_rejeicao": "falta nota", "versoes": self.versoes(sol)})
            self.assertIn(frase, mail.outbox[0].body)
            self.assertNotIn("no lugar", mail.outbox[0].body)

    def test_gestor_indicado_que_tambem_e_do_financeiro_decide_como_gestor(self):
        RegraUsuario.objects.create(user=self.financeiro, role=RegraUsuario.ROLE_GESTOR)
        dele = {"gestor": self.financeiro, "nome_gestor": self.financeiro.email}
        aprovado, rejeitado = self.solicitacao(**dele), self.solicitacao(**dele)
        self.salvar(aprovado, status_admin="aguardando_gestor_admin", nome_gestor=self.financeiro.email)
        self.assertIn("aprovado pelo gestor", mail.outbox[-1].body)
        for motivo in ("falta nota", "falta a nota"):
            self.salvar(rejeitado, status_admin="rejeitado_gestor", motivo_rejeicao=motivo, nome_gestor=self.financeiro.email)
            self.assertIn("rejeitado pelo gestor", mail.outbox[-1].body)
            self.assertNotIn("no lugar", mail.outbox[-1].body)
        self.assertEqual(rejeitado.historico.filter(acao="Rejeitada pelo gestor").count(), 1)

    def test_indicar_depois_quem_rejeitou_nao_muda_quem_decidiu(self):
        RegraUsuario.objects.create(user=self.financeiro, role=RegraUsuario.ROLE_GESTOR)
        sol = self.solicitacao(gestor=self.chefe)
        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="falta nota")
        self.salvar(sol, nome_gestor=self.financeiro.email)
        self.assertEqual(sol.gestor, self.financeiro)
        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="falta a nota", nome_gestor=self.financeiro.email)
        self.assertIn("rejeitado pelo financeiro, no lugar do gestor", mail.outbox[-1].body)

    def test_email_ao_financeiro_nao_diz_que_o_gestor_aprovou(self):
        for pelo_gestor in (True, False):
            with self.subTest(pelo_gestor=pelo_gestor):
                sol = self.solicitacao(gestor=self.chefe)
                if pelo_gestor:
                    decisoes.decidir_como_gestor(sol.pk, self.chefe, True, SimpleNamespace(build_absolute_uri=str))
                    sol.refresh_from_db()
                else:
                    self.entrar(self.financeiro)
                    self.salvar(sol, status_admin="aguardando_gestor_admin")
                self.entrar(self.financeiro)
                self.salvar(sol, status_admin="rejeitado_gestor_admin", motivo_rejeicao="pix errado")
                mail.outbox.clear()
                self.entrar(self.dono).post("/reembolso/", self.tela(sol, editar_id=sol.pk, acao="enviar", pix_chave="outra"))
                aviso = next(m for m in mail.outbox if "Aprovação Administrativa" in m.subject)
                for texto in (aviso.subject, aviso.body):
                    self.assertEqual("aprovad" in texto.lower() and "pelo gestor" in texto.lower(), pelo_gestor)
                    self.assertEqual("primeira aprovação" in texto.lower().replace("a primeira aprovação já foi feita", ""), not pelo_gestor)

    def test_corrigir_so_o_motivo_nao_troca_quem_rejeitou(self):
        def rejeitar(no_lugar):
            sol = self.solicitacao(gestor=self.chefe)
            if no_lugar:
                self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao="falta nota")
            else:
                decisoes.decidir_como_gestor(sol.pk, self.chefe, False, None, "falta nota")
            return sol

        for no_lugar in (False, True):
            for outro_gestor in (False, True):
                with self.subTest(no_lugar=no_lugar, outro_gestor=outro_gestor):
                    sol = rejeitar(no_lugar)
                    # O segundo salvamento já encontra outro gestor indicado.
                    for motivo in ("falta a nota fiscal", "a nota não é da empresa"):
                        gestor = {"nome_gestor": self.outro_gestor.email} if outro_gestor else {}
                        mail.outbox.clear()
                        self.salvar(sol, status_admin="rejeitado_gestor", motivo_rejeicao=motivo, **gestor)
                        self.assertEqual("no lugar do gestor" in mail.outbox[0].body, no_lugar)
                        self.assertIn(motivo, mail.outbox[0].body)
                    self.entrar(self.dono).post("/reembolso/", self.tela(sol, editar_id=sol.pk, acao="enviar", pix_chave="outra"))
                    quem = "gestor administrativo" if no_lugar else "gestor"
                    self.assertTrue(sol.historico.filter(descricao__contains=f"rejeição pelo {quem}: a nota").exists())
                    self.entrar(self.financeiro)

    def test_salvar_texto_antigo_com_quebra_mantem_as_assinaturas(self):
        sol = self.aprovada()
        sol.itens.update(
            descricao="um\r\ndois", tipo_despesa="PASSAGENS", cod_despesa="1", data_despesa="2026-01-10",
        )
        S.objects.filter(pk=sol.pk).update(centro_custo="Área", pix_banco="Banco", pix_cpf="52998224725")
        self.pagar(sol)
        doc = assinaturas.documento_atual(sol)
        self.salvar(sol, descricao_0="umdois")
        self.assertEqual(assinaturas.documento_atual(sol), doc)
        self.salvar(sol, descricao_0="três")
        self.assertNotEqual(assinaturas.documento_atual(sol), doc)

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_pago_sem_envelope_aguarda_assinatura(self):
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.assertEqual(self.situacao_de(sol), "pago_aguardando_assinaturas")


class DataELoteTest(ComFinanceiro):
    def lote(self, *pedidos, **campos):
        resposta = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids": [p.pk for p in pedidos], "versoes": self.versoes(*pedidos), **campos,
        }, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def pedido(self):
        return self.solicitacao(status_gestor=APROVADO)

    def test_data_passada_nao_paga(self):
        ontem = (timezone.localdate() - timedelta(days=1)).isoformat()
        for data in (ontem, "0026-12-30"):
            with self.subTest(data):
                sol = self.pedido()
                self.assertIn("já passou", self.lote(sol, data_pagamento=data))
                um = self.client.post(
                    reverse("intra:reembolso_programar_pagamento", args=[sol.pk]),
                    {"data_pagamento": data, "versoes": self.versoes(sol)}, follow=True,
                )
                self.assertContains(um, "já passou")
                sol.refresh_from_db()
                self.assertEqual((sol.pago, sol.status_gestor_admin), (False, PENDENTE))
        self.lote(sol, data_pagamento=timezone.localdate().isoformat())
        sol.refresh_from_db()
        self.assertTrue(sol.pago)

    def test_lote_diz_em_quais_a_assinatura_falhou(self):
        um, dois = self.pedido(), self.pedido()
        with patch("intra.decisoes._pedir_assinaturas", side_effect=lambda sol, r: ERRO if sol.pk == um.pk else ("ok", None)):
            aviso = self.lote(um, dois, marcar_como_pago="on")
        self.assertIn("2 solicitações aprovadas e marcadas como pagas", aviso)
        self.assertIn(f"#{um.pk}: o pedido de assinatura falhou, não foi possível gerar o documento", aviso)
        self.assertNotIn(f"#{dois.pk}:", aviso)

    def test_lote_para_a_tempo_e_diz_quais_ficaram(self):
        for como in ({"marcar_como_pago": "on"}, {"acao": "rejeitar"}):
            um, dois, tres = pedidos = [self.pedido() for _ in range(3)]
            if "acao" in como:
                como |= {f"motivo_{sol.pk}": "falta nota" for sol in pedidos}
            with self.subTest(como), patch.object(decisoes, "SEGUNDOS_PARA_COMECAR", -1):
                aviso = self.lote(*pedidos, **como)
            feitos = [sol.pk for sol in pedidos if S.objects.get(pk=sol.pk).status_gestor_admin != PENDENTE]
            ficaram = [sol.pk for sol in pedidos if sol.pk not in feitos]
            self.assertEqual(len(feitos), 1)
            self.assertIn("O tempo acabou antes de ", aviso)
            for pk in ficaram:
                self.assertIn(f"#{pk}", aviso)
            self.assertNotIn(f"#{feitos[0]}", aviso)
            self.assertIn("Nada mudou neles: decida de novo.", aviso)
        with patch.object(decisoes, "SEGUNDOS_PARA_COMECAR", -1):
            self.assertIn("Nada mudou nele: decida de novo.", self.lote(self.pedido(), self.pedido(), marcar_como_pago="on"))

    def test_lote_sem_tempo_para_o_documento_diz_uma_vez_o_que_fazer(self):
        sol = self.pedido()
        with patch("intra.decisoes._pedir_assinaturas", return_value=("error", FALTOU_TEMPO)):
            aviso = self.lote(sol, marcar_como_pago="on")
        self.assertIn("antes de o documento ficar pronto. Use Pedir assinatura em Últimos reembolsos.", aviso)
        self.assertNotIn("Peça a assinatura de novo", aviso)

    def test_o_tempo_do_lote_e_um_so_para_todos_os_documentos(self):
        comecos = []

        def guardar(sol, para_assinar, comeco, em_arquivo):
            comecos.append(comeco)
            raise OSError

        with patch("intra.assinaturas.gerar_pdf", side_effect=guardar):
            self.lote(self.pedido(), self.pedido(), marcar_como_pago="on")
        self.assertEqual((len(comecos), len(set(comecos))), (2, 1))
        self.assertIsNotNone(comecos[0])
        self.assertEqual(comprovantes.conta_do_documento(-1_000).comeco, -1_000)

    def test_lote_diz_quem_nao_recebeu_o_aviso(self):
        sol = self.pedido()
        with patch("intra.decisoes._pedir_assinaturas", return_value=("sem_aviso", "o e-mail não saiu para Dono")):
            self.assertIn(f"#{sol.pk}: o e-mail não saiu para Dono", self.lote(sol, marcar_como_pago="on"))

    def test_hoje_e_o_dia_de_brasilia(self):
        """23h30 em Brasília já é o dia seguinte no servidor."""
        noite = datetime(2026, 12, 11, 2, 30, tzinfo=fuso.utc)
        with patch("django.utils.timezone.now", return_value=noite):
            hoje, amanha = self.pedido(), self.pedido()
            self.assertNotIn("já passou", self.lote(hoje, data_pagamento="2026-12-10"))
            self.assertIn("10/12", timezone.localtime(noite).strftime("%d/%m"))
            self.assertIn("programado para 11/12/2026", self.lote(amanha, data_pagamento="2026-12-11"))
        hoje.refresh_from_db()
        amanha.refresh_from_db()
        self.assertEqual((hoje.pago, amanha.pago), (True, False))

    def test_numero_enorme_nao_derruba_a_tela(self):
        gigante = "9" * 5000
        sol = self.pedido()
        for url in (f"/aprovar-reembolsos/?busca={gigante}", f"/ultimos-reembolsos/?id={gigante}", f"/reembolso/?editar={gigante}"):
            with self.subTest(url[:30]):
                self.assertEqual(self.client.get(url, follow=True).status_code, 200)
        resposta = self.client.post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids": [gigante], "versoes": f"{gigante}:x", "marcar_como_pago": "on"}, follow=True)
        self.assertContains(resposta, "Seleção inválida")
        self.assertIn("1 solicitação aprovada", self.lote(sol, marcar_como_pago="on"))


class PainelTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.raiz = get_user_model().objects.create_superuser("raiz", "raiz@example.test", "x")
        self.entrar(self.raiz)
        self.pago = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)

    def apagar(self, obj):
        nome = f"admin:{obj._meta.app_label}_{obj._meta.model_name}_delete"
        self.client.post(reverse(nome, args=[obj.pk]), {"post": "yes"})
        return not type(obj).objects.filter(pk=obj.pk).exists()

    def test_pedido_pago_nao_sai(self):
        self.assertFalse(self.apagar(self.pago))
        self.client.post(reverse("admin:intra_solicitacaoreembolso_changelist"), {
            "action": "delete_selected", "_selected_action": [self.pago.pk], "post": "yes"})
        self.assertTrue(S.objects.filter(pk=self.pago.pk).exists())
        self.assertFalse(self.apagar(self.dono))

    def test_pagamento_desfeito_tambem_guarda_o_pedido(self):
        S.objects.filter(pk=self.pago.pk).update(pago=False)
        self.pago.historico.create(acao="PAGAMENTO_DESFEITO")
        self.assertFalse(self.apagar(self.pago))

    def test_pago_durante_a_exclusao_em_lote_fica(self):
        pago, outro = self.solicitacao(), self.solicitacao()
        painel = admin.site.get_model_admin(S)

        def pagar_antes(consulta, *args, **opcoes):
            S.objects.filter(pk=pago.pk).update(pago=True)
            return consulta.order_by("pk")

        with patch("django.db.models.query.QuerySet.select_for_update", pagar_antes), patch(
            "intra.admin.messages.warning"
        ) as aviso, patch("django.contrib.admin.ModelAdmin.message_user"):
            painel.delete_queryset(SimpleNamespace(user=self.financeiro), S.objects.filter(pk__in=[pago.pk, outro.pk]))
        self.assertEqual(list(S.objects.filter(pk__in=[pago.pk, outro.pk])), [pago])
        self.assertIn(f"#{pago.pk}", aviso.call_args.args[1])

    def test_pedido_nunca_pago_e_a_conta_dele_saem(self):
        self.assertTrue(self.apagar(self.solicitacao()))
        self.solicitacao(user=self.colega)
        self.assertTrue(self.apagar(self.colega))

    def test_quem_recebe_e_quanto_so_muda_nas_telas(self):
        self.client.post(reverse("admin:intra_solicitacaoreembolso_change", args=[self.pago.pk]), {
            "user": self.colega.pk, "forma_pagamento": "TRANSFERENCIA", "pix_chave": "desvio", "cod_despesa": "1",
            "transf_banco": "desvio", "transf_agencia": "9", "transf_conta_numero": "9", "envelope_id_docusign": "x"})
        self.pago.refresh_from_db()
        self.assertEqual(
            [getattr(self.pago, c) or "" for c in ("forma_pagamento", "transf_banco", "transf_agencia", "transf_conta_numero")],
            ["PIX", "", "", ""],
        )
        self.assertEqual(
            (self.pago.user, self.pago.pix_chave, self.pago.envelope_id_docusign or ""), (self.dono, "PIX-SECRETA", ""))


@override_settings(EMAIL_BACKEND="intra.correio.Correio")
class CorreioForaTest(Itens, BaseReembolso):
    """O servidor de e-mail não responde: a ação vale, e quem a fez fica sabendo."""

    def setUp(self):
        super().setUp()
        tomada = patch.object(smtplib, "SMTP", side_effect=TimeoutError)
        self.smtp = tomada.start()
        self.addCleanup(tomada.stop)

    def avisos(self, resposta):
        return " ".join(str(m) for m in resposta.context["messages"])

    def aprovar(self, *pedidos):
        return self.avisos(self.entrar(self.chefe).post(reverse("intra:reembolso_decidir_lote"), {
            "acao": "aprovar", "ids": [p.pk for p in pedidos], "versoes": self.versoes(*pedidos),
        }, follow=True))

    def test_o_lote_tenta_uma_vez_grava_tudo_e_avisa(self):
        pedidos = [self.solicitacao() for _ in range(3)]
        aviso = self.aprovar(*pedidos)
        self.assertEqual(self.smtp.call_count, 1)
        self.assertEqual(S.objects.filter(status_gestor=APROVADO).count(), 3)
        self.assertIn("3 solicitações aprovadas", aviso)
        self.assertIn("6 avisos por e-mail não saíram", aviso)

    def test_gestor_com_muitos_pedidos_tenta_uma_vez_e_diz_quantos_faltaram(self):
        for _ in range(correio.NA_TELA + 2):
            self.solicitacao()
        with patch("intra.segundo_plano.depois") as depois:
            aviso = self.avisos(self.entrar(self.financeiro).post(
                reverse("intra:gestores_decidir"), {"email": self.chefe.email, "acao": "recusar"}, follow=True
            ))
        self.assertEqual(self.smtp.call_count, 1)
        self.assertIn(f"{correio.NA_TELA + 2} avisos por e-mail não saíram", aviso)
        self.assertNotIn("ainda estão saindo", aviso)
        self.assertEqual([c for c in depois.call_args_list if c.args[0] == correio._um_por_um], [])

    def test_servidor_que_cai_depois_da_resposta_e_tentado_uma_vez(self):
        correio._um_por_um([correio.Correio(fail_silently=True).open] * 3)
        self.assertEqual(self.smtp.call_count, 1)

    def test_servidor_que_se_cala_no_meio_do_envio_tambem_conta(self):
        self.smtp.side_effect = None
        self.smtp.return_value.sendmail.side_effect = smtplib.SMTPServerDisconnected("timed out")
        self.assertIn("6 avisos por e-mail não saíram", self.aprovar(*[self.solicitacao() for _ in range(3)]))
        self.assertEqual(self.smtp.return_value.sendmail.call_count, 1)

    def test_servidor_que_se_cala_na_despedida_tambem_conta(self):
        self.smtp.side_effect = None
        self.smtp.return_value.quit.side_effect = smtplib.SMTPServerDisconnected("timed out")
        # A primeira mensagem já tinha sido aceita; as outras não esperam o mesmo servidor.
        self.assertIn("5 avisos por e-mail não saíram", self.aprovar(*[self.solicitacao() for _ in range(3)]))
        self.assertEqual(self.smtp.call_count, 1)

    def test_destinatario_recusado_nao_cala_os_outros(self):
        self.smtp.side_effect = None
        envio = self.smtp.return_value.sendmail
        envio.side_effect = smtplib.SMTPRecipientsRefused({})
        self.aprovar(*[self.solicitacao() for _ in range(3)])
        self.assertEqual(envio.call_count, 6)

    def test_a_proxima_acao_tenta_de_novo(self):
        self.aprovar(self.solicitacao())
        self.smtp.side_effect = None
        self.assertNotIn("não saí", self.aprovar(self.solicitacao()))
        self.assertGreater(self.smtp.call_count, 1)

    def test_pedido_novo_diz_que_o_aviso_nao_saiu(self):
        dados = self.tela(self.solicitacao())
        for gestor in (self.chefe.email, "ainda.nao@example.test"):
            with self.subTest(gestor):
                aviso = self.avisos(self.entrar(self.dono).post(
                    reverse("intra:reembolso"), {**dados, "acao": "enviar", "nome_gestor": gestor}, follow=True
                ))
                self.assertIn("enviado.", aviso)
                self.assertIn("o aviso por e-mail não saiu", aviso)
                self.assertNotIn("foi avisado", aviso)

    def test_financeiro_e_avisado_do_gestor_novo_ate_o_aviso_sair(self):
        def indicar():
            dados = {**self.tela(self.solicitacao()), "acao": "enviar", "nome_gestor": "ainda.nao@example.test"}
            return self.avisos(self.entrar(self.dono).post(reverse("intra:reembolso"), dados, follow=True))

        avisos_ao_financeiro = lambda: [m for m in mail.outbox if "Confirmar novo gestor" in m.subject]  # noqa: E731
        for _ in range(2):
            self.assertIn("o aviso por e-mail não saiu", indicar())
        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            for _ in range(2):
                self.assertNotIn("não saiu", indicar())
                self.assertEqual(len(avisos_ao_financeiro()), 1)

    def test_troca_de_senha_nao_diz_enviado(self):
        self.entrar(self.financeiro)
        resposta = self.client.post(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), {
            "alterar_senha": "1", "nova_senha": "Outra-senha-77", "confirmar_senha": "Outra-senha-77",
        }, follow=True)
        self.assertIn("O aviso por e-mail não saiu: conte à pessoa.", self.avisos(resposta))

    def test_pedido_e_recusa_de_exclusao(self):
        resposta = self.entrar(self.dono).post(reverse("intra:pedir_exclusao"), {"senha": SENHA}, follow=True)
        self.assertIn("o aviso por e-mail não saiu", self.avisos(resposta))
        resposta = self.entrar(self.financeiro).post(
            reverse("intra:cadastro_dados", args=[self.dono.pk]), {"acao": "recusar", "motivo": "pendência"}, follow=True
        )
        self.assertIn("o aviso por e-mail não saiu", self.avisos(resposta))
        self.assertNotIn("Resposta enviada", self.avisos(resposta))

    def test_fora_de_uma_tela_nada_e_guardado(self):
        for _ in range(2):
            self.assertRaises(TimeoutError, correio.Correio().open)
        self.assertIsNone(correio.Correio(fail_silently=True).open())
        self.assertEqual(self.smtp.call_count, 3)
        correio.nao_saiu()
