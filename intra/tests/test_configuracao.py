"""Personalização por empresa: desligada não aparece em nada; ligada vale em tudo."""
from datetime import timedelta
from io import BytesIO

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader

from .. import decisoes, empresa
from ..models import Configuracao, SolicitacaoReembolso as S
from ..pdf_folha import gerar_folha
from intra import situacao
from .base import BaseReembolso

LIGADA = override_settings(PERSONALIZACAO_ATIVA=True)


def png(cor="red", tamanho=(40, 20)):
    saida = BytesIO()
    Image.new("RGB", tamanho, cor).save(saida, "PNG")
    return saida.getvalue()


class ComEmpresa(BaseReembolso):
    def setUp(self):
        super().setUp()
        Configuracao.objects.create(
            nome="Acme & Filhos", cor="#7a1f3d", logo=png(), financeiro_aprova_proprio=False, limite_por_pedido=50
        )
        self.do_financeiro = self.solicitacao(
            user=self.financeiro, gestor=self.chefe, status_gestor=S.STATUS_APROVADO
        )

    def folha(self):
        return PdfReader(BytesIO(gerar_folha(self.do_financeiro))).pages[0]

    def enviar(self, valor):
        self.entrar(self.dono)
        return self.client.post(reverse("intra:reembolso"), {
            "acao": "enviar", "centro_custo": "Area", "nome_gestor": self.chefe.email,
            "data_despesa_0": "2026-01-10", "tipo_despesa_0": "PASSAGENS", "cod_despesa_0": "1",
            "descricao_0": "ida", "valor_0": valor, "forma_pagamento": "PIX", "pix_chave": "x",
            "pix_banco": "Banco", "pix_cpf": "11144477735",
        })


class DesligadaTest(ComEmpresa):
    """Existe uma configuração gravada, e mesmo assim nada dela pode aparecer."""

    def test_enderecos_nao_existem_para_ninguem(self):
        for pessoa in (None, self.dono, self.chefe, self.financeiro):
            if pessoa:
                self.entrar(pessoa)
            for nome in ("configuracao", "marca_logo"):
                with self.subTest(nome=nome, pessoa=pessoa):
                    self.assertEqual(self.client.get(reverse(f"intra:{nome}")).status_code, 404)
        self.assertEqual(self.client.post(reverse("intra:configuracao"), {"nome": "X"}).status_code, 404)

    def test_telas_ficam_com_a_marca_padrao(self):
        telas = [(None, "/login/"), (self.dono, "/"), (self.chefe, "/")]
        telas += [(self.financeiro, u) for u in ("/", "/gestores/", "/dashboard/", "/aprovar-reembolsos/")]
        for pessoa, url in telas:
            with self.subTest(url=url, pessoa=pessoa):
                if pessoa:
                    self.entrar(pessoa)
                html = self.client.get(url).content.decode()
                self.assertIn("Plataforma de Reembolsos", html)
                self.assertIn("--marca: #2c3e50", html)
                for sobra in ("Acme", "#7a1f3d", "marca/logo", "marca-inicial", "configuracao", "Configurações"):
                    self.assertNotIn(sobra, html)

    def test_emails_e_pdf_ficam_com_a_marca_padrao(self):
        decisoes.aprovar_no_financeiro(self.do_financeiro.pk, self.financeiro)
        mensagem = mail.outbox[-1]
        corpo = mensagem.subject + mensagem.body + mensagem.alternatives[0][0]
        self.assertIn("Plataforma de Reembolsos", corpo)
        self.assertNotIn("Acme", corpo)
        self.assertEqual(mensagem.attachments, [])
        self.assertIn("Plataforma de Reembolsos", self.folha().extract_text())
        self.assertEqual(len(self.folha().images), 0)

    def test_regras_ficam_no_padrao(self):
        self.assertIn(self.do_financeiro, decisoes.fila_do_financeiro(self.financeiro))
        decisoes.aprovar_no_financeiro(self.do_financeiro.pk, self.financeiro)
        antes = S.objects.count()
        self.enviar("50,01")
        self.assertEqual(S.objects.count(), antes + 1)


@LIGADA
class LigadaTest(ComEmpresa):
    def dados(self, **campos):
        return {"nome": "Nova", "cor": "#123456", "financeiro_aprova_proprio": "on", "limite_por_pedido": "", **campos}

    def test_so_o_financeiro_abre(self):
        url = reverse("intra:configuracao")
        self.assertEqual(self.client.get(url).status_code, 302)
        self.assertEqual(self.entrar(self.dono).get(url).status_code, 403)
        self.assertEqual(self.entrar(self.chefe).get(url).status_code, 403)
        self.assertContains(self.entrar(self.financeiro).get(url), "Configurações")

    def test_marca_vale_em_telas_emails_e_pdf(self):
        login = self.client.get("/login/")
        self.assertContains(login, "Acme &amp; Filhos")
        self.assertContains(login, "--marca: #7a1f3d")
        self.assertContains(login, "/marca/logo.png")
        self.assertEqual(self.client.get(reverse("intra:marca_logo"))["Content-Type"], "image/png")
        decisoes.decidir_como_gestor(self.solicitacao(gestor=self.chefe).pk, self.chefe, False, None, "faltou nota")
        mensagem = mail.outbox[-1]
        self.assertIn("Acme & Filhos", mensagem.subject)
        self.assertIn("#7a1f3d", mensagem.alternatives[0][0])
        self.assertIn(b"Content-ID: <logo>", mensagem.message().as_bytes())
        self.assertIn("Acme & Filhos", self.folha().extract_text())
        self.assertEqual(len(self.folha().images), 1)

    def test_salvar_escurece_cor_clara_e_refaz_o_logo(self):
        self.entrar(self.financeiro)
        logo = SimpleUploadedFile("logo.png", png("blue", (2000, 400)))
        self.client.post(reverse("intra:configuracao"), self.dados(cor="#ffff00", novo_logo=logo))
        config = Configuracao.objects.get()
        self.assertEqual(config.nome, "Nova")
        self.assertEqual(config.cor, empresa.cor_legivel("#ffff00"))
        self.assertNotEqual(config.cor, "#ffff00")
        self.assertEqual(Image.open(BytesIO(bytes(config.logo))).size, (480, 96))
        self.client.post(reverse("intra:configuracao"), self.dados(tirar_logo="on"))
        self.assertIsNone(Configuracao.objects.get().logo)
        self.assertContains(self.client.get("/"), 'class="marca-inicial"')

    def test_recusa_valores_ruins(self):
        self.entrar(self.financeiro)
        ruins = [
            {"cor": "red;}"}, {"nome": ""}, {"limite_por_pedido": "-1"},
            {"novo_logo": SimpleUploadedFile("logo.png", b"<svg onload=alert(1)>")},
        ]
        for campos in ruins:
            with self.subTest(campos):
                self.assertEqual(self.client.post(reverse("intra:configuracao"), self.dados(**campos)).status_code, 200)
                self.assertEqual(Configuracao.objects.get().nome, "Acme & Filhos")

    def test_financeiro_nao_decide_o_proprio_pedido(self):
        pk = self.do_financeiro.pk
        self.assertNotIn(self.do_financeiro, decisoes.fila_do_financeiro(self.financeiro))
        for decidir in (
            lambda: decisoes.aprovar_no_financeiro(pk, self.financeiro),
            lambda: decisoes.pagar_ou_agendar(pk, self.financeiro, None),
            lambda: decisoes.rejeitar_no_financeiro(pk, self.financeiro, "x"),
        ):
            with self.assertRaises(decisoes.NaoPermitido):
                decidir()
        # Nem mudando a situação pela tela de modificar.
        self.entrar(self.financeiro)
        url = reverse("intra:reembolso_admin_editar", args=[pk])
        self.assertRedirects(self.client.get(url), reverse("intra:aprovar_reembolsos"))
        resposta = self.client.post(url, {
            "versao": situacao.versao(pk),
            "status_admin": "aguardando_pagamento", "centro_custo": "Area", "nome_gestor": self.chefe.email,
            "data_despesa_0": "2026-01-10", "tipo_despesa_0": "PASSAGENS", "cod_despesa_0": "1",
            "descricao_0": "ida", "valor_0": "10,00", "forma_pagamento": "PIX", "pix_chave": "x",
            "pix_banco": "Banco", "pix_cpf": "11144477735",
        })
        self.assertEqual(resposta.status_code, 302)
        self.do_financeiro.refresh_from_db()
        self.assertEqual(self.do_financeiro.status_gestor_admin, S.STATUS_PENDENTE)
        self.assertFalse(self.do_financeiro.historico.exists())

    def test_financeiro_nao_paga_o_proprio_pedido(self):
        S.objects.filter(pk=self.do_financeiro.pk).update(
            status_gestor_admin=S.STATUS_APROVADO, status=S.STATUS_AGUARDANDO_PAGAMENTO
        )
        pk, amanha = self.do_financeiro.pk, timezone.localdate() + timedelta(days=1)
        for pagar in (
            lambda: decisoes.marcar_paga(pk, self.financeiro, None),
            lambda: decisoes.pagar_ou_agendar(pk, self.financeiro, None, amanha),
        ):
            with self.assertRaisesMessage(decisoes.NaoPermitido, "Outra pessoa do financeiro"):
                pagar()

    def test_limite_por_pedido(self):
        antes = S.objects.count()
        self.assertContains(self.enviar("50,01"), "limite de R$ 50,00")
        self.assertEqual(S.objects.count(), antes)
        self.enviar("50,00")
        self.assertEqual(S.objects.count(), antes + 1)


class CorTest(BaseReembolso):
    def test_cor_padrao_nao_muda(self):
        self.assertEqual(empresa.cor_legivel("#2c3e50"), "#2c3e50")

    def test_branco_vira_cinza_legivel(self):
        self.assertGreaterEqual(
            empresa._contraste_com_branco([int(empresa.cor_legivel("#ffffff")[i:i + 2], 16) for i in (1, 3, 5)]), 4.5
        )
