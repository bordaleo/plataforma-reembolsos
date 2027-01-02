"""Assinatura no próprio sistema: quem assina, o quê, e o que fica registrado."""
import hashlib
import re
import time
from datetime import date, timedelta
from io import BytesIO
from unittest.mock import patch

from django.core import mail
from django.core.files.base import ContentFile
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.timezone import localtime
from pypdf import PdfReader
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth

from intra import assinaturas, lembretes, situacao
from intra.models import AssinaturaReembolso, DocumentoAssinatura
from intra.pdf_reembolso import FALTOU_TEMPO, ComprovanteIndisponivel

from .base import SENHA, S, BaseReembolso


class BaseAssinatura(BaseReembolso):
    def pagar(self, **campos):
        sol = self.aprovada(aprovado_por_gestor=self.chefe, **campos)
        self.entrar(self.financeiro)
        mail.outbox.clear()
        self.client.post(f"/reembolso/{sol.pk}/marcar-pago/", {"versoes": self.versoes(sol)})
        sol.refresh_from_db()
        return sol

    def url(self, sol):
        return reverse("intra:reembolso_assinar", args=[sol.pk])

    def assinar(self, sol, user, **dados):
        self.entrar(user)
        doc = assinaturas.documento_atual(sol)
        corpo = {"senha": SENHA, "aceite": "on", "documento": doc.sha256 if doc else ""}
        corpo.update(dados)
        resposta = self.client.post(self.url(sol), corpo)
        sol.refresh_from_db()
        return resposta

    def codigo_impresso(self, sol):
        """O que a página de comprovante manda acrescentar ao endereço."""
        paginas = PdfReader(BytesIO(self.client.get(f"/reembolso/{sol.pk}/pdf/").getvalue())).pages
        return re.search(r"\?original=(\w+)", paginas[-1].extract_text())[1]

    def total(self):
        return AssinaturaReembolso.objects.count()

    def destinos(self):
        return sorted(d for m in mail.outbox for d in m.to)


class AssinarTest(BaseAssinatura):
    def test_pagar_pede_as_duas_assinaturas_sem_docusign(self):
        with patch("intra.pedido_assinatura.enviar_documento_para_assinatura") as externo:
            sol = self.pagar()
        externo.assert_not_called()
        self.assertEqual(sol.status, S.STATUS_PAGO_AGUARDANDO_ASSINATURAS)
        self.assertEqual(self.destinos(), [self.chefe.email, self.dono.email])
        self.assertIn(self.url(sol), mail.outbox[0].body)

    def test_conta_desativada_nao_recebe_o_pedido_de_assinatura(self):
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(is_active=False)
        sol = self.pagar()
        self.assertEqual(self.destinos(), [self.dono.email])
        self.assertEqual(assinaturas.avisar(sol, RequestFactory().get("/")), ["Chefe"])

    def test_pagamento_programado_tambem_pede(self):
        sol = self.aprovada(
            aprovado_por_gestor=self.chefe, data_pagamento_programada=date(2026, 1, 1),
            status=S.STATUS_PAGAMENTO_AGENDADO,
        )
        self.entrar(self.financeiro).get("/ultimos-reembolsos/")
        sol.refresh_from_db()
        self.assertTrue(sol.pago)
        self.assertEqual(self.destinos(), [self.chefe.email, self.dono.email])

    def test_duas_assinaturas_concluem_e_ficam_registradas(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.assertFalse(sol.concluido)
        self.assinar(sol, self.chefe)
        self.assertTrue(sol.concluido)
        self.assertEqual(sol.status, S.STATUS_CONCLUIDO)
        self.assertEqual(
            set(AssinaturaReembolso.objects.values_list("papel", "usuario")),
            {("SOLICITANTE", self.dono.pk), ("GESTOR", self.chefe.pk)},
        )
        a = AssinaturaReembolso.objects.first()
        self.assertTrue(a.ip and a.termo and a.assinado_em)
        self.assertEqual(sol.historico.filter(acao="Assinada").count(), 2)

    def test_pdf_final_traz_o_comprovante(self):
        sol = self.pagar()
        antes = self.client.get(f"/reembolso/{sol.pk}/pdf/").getvalue()
        self.assinar(sol, self.dono)
        depois = PdfReader(BytesIO(self.client.get(f"/reembolso/{sol.pk}/pdf/").getvalue()))
        self.assertEqual(len(depois.pages), len(PdfReader(BytesIO(antes)).pages) + 1)
        texto = depois.pages[-1].extract_text()
        self.assertIn(self.dono.email, texto)
        self.assertIn("Aguardando", texto)
        self.assertIn(assinaturas.documento_atual(sol).sha256[:32], texto.replace("\n", ""))

    def folha(self, sol, **dados):
        """O texto da página das assinaturas, sem os comprovantes nem a página final."""
        paginas = PdfReader(BytesIO(self.client.get(f"/reembolso/{sol.pk}/pdf/", dados).getvalue())).pages
        return next(texto for texto in (p.extract_text() for p in paginas) if "Assinatura — " in texto)

    def test_o_nome_de_quem_assinou_aparece_na_linha(self):
        sol = self.pagar()
        self.assertNotIn("Assinado eletronicamente", self.folha(sol))
        self.assinar(sol, self.dono)
        folha = self.folha(sol)
        self.assertEqual((folha.count("Dono"), folha.count("Chefe")), (3, 1))  # o nome, o rótulo e agora a linha
        self.assertEqual(folha.count("Assinado eletronicamente em"), 1)
        self.assinar(sol, self.chefe)
        feita = assinaturas.documento_atual(sol).assinaturas.get(papel="GESTOR")
        folha = self.folha(sol)
        self.assertEqual((folha.count("Chefe"), folha.count("Assinado eletronicamente em")), (2, 2))
        self.assertIn(f"{localtime(feita.assinado_em):%d/%m/%Y às %H:%M}", folha)

    def test_vale_o_nome_do_dia_da_assinatura(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.dono.perfil_solicitante.nome_solicitante = "Nome Novo"
        self.dono.perfil_solicitante.save()
        self.assertNotIn("Nome Novo", self.folha(sol))

    def test_o_original_guardado_nao_muda_e_pode_ser_conferido(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.assinar(sol, self.chefe)
        url, doc = f"/reembolso/{sol.pk}/pdf/", assinaturas.documento_atual(sol)
        self.client.get(url)
        codigo = self.codigo_impresso(sol)
        original = self.client.get(url, {"original": codigo}).getvalue()
        self.assertEqual(hashlib.sha256(original).hexdigest(), doc.sha256)
        self.assertNotIn("Assinado eletronicamente", self.folha(sol, original=codigo))
        for errado in ("1", "", codigo[:-1], "0" * 16, codigo + "%"):
            self.assertEqual(self.client.get(url, {"original": errado}).status_code, 404, errado)
        self.assertEqual(self.entrar(self.colega).get(url, {"original": codigo}).status_code, 403)

    def test_marca_digitada_na_descricao_nao_leva_o_nome(self):
        """Muitos itens: a assinatura cai em outra página, e o texto da marca aparece antes dela."""
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        for _ in range(70):
            sol.itens.create(tipo_despesa="REFEICAO", descricao="[[SIG_SOL]]", valor=1, data_despesa=date(2026, 1, 1))
        self.entrar(self.financeiro).post(f"/reembolso/{sol.pk}/marcar-pago/", {"versoes": self.versoes(sol)})
        sol.refresh_from_db()
        self.assinar(sol, self.dono)
        paginas = [p.extract_text() for p in PdfReader(BytesIO(self.client.get(f"/reembolso/{sol.pk}/pdf/").getvalue())).pages]
        com_nome = [n for n, texto in enumerate(paginas) if "Assinado eletronicamente em" in texto]
        self.assertGreater(com_nome[0], 0)
        self.assertEqual(com_nome, [n for n, texto in enumerate(paginas) if "Assinatura — " in texto])

    def test_nome_comprido_fica_na_coluna_dele(self):
        nome = ("MARIA WAGNER " * 16)[:200].strip()
        self.dono.perfil_solicitante.nome_solicitante = nome
        self.dono.perfil_solicitante.save()
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.assertEqual(" ".join(self.folha(sol).split()).count("Assinado eletronicamente em"), 1)
        linhas, lista = [], []

        def ver(texto, cm, tm, fonte, tamanho):
            if "MARIA" in texto and fonte["/BaseFont"] == "/Helvetica-Bold":
                linhas.append((stringWidth(texto.strip(), "Helvetica-Bold", tamanho), tm[5] + tamanho))
            elif "DESLOCAMENTO KM" in texto:
                lista.append(tm[5])

        PdfReader(BytesIO(self.client.get(f"/reembolso/{sol.pk}/pdf/").getvalue())).pages[0].extract_text(visitor_text=ver)
        self.assertGreater(len(linhas), 1)
        self.assertLessEqual(max(largura for largura, _ in linhas), 65 * mm)
        self.assertLess(max(topo for _, topo in linhas), min(lista))  # abaixo da lista de classificações

    def test_rascunho_antigo_marcado_como_pago_nao_pede_assinatura(self):
        sol = self.pagar()
        self.assertEqual(assinaturas.pendentes_de(self.chefe), [sol])
        muito = timezone.now() - timedelta(days=30)
        S.objects.filter(pk=sol.pk).update(status=S.STATUS_RASCUNHO, pago_em=muito, assinatura_pedida_em=muito)
        self.assertEqual(assinaturas.pendentes_de(self.chefe), [])
        self.assertFalse(lembretes._sem_assinar().exists())
        sol.refresh_from_db()
        with self.assertRaises(assinaturas.ErroAssinatura):
            assinaturas.preparar(sol)
        self.assinar(sol, self.dono)
        self.assertEqual(self.total(), 0)

    def test_recusa_sem_senha_certa_sem_aceite_ou_com_documento_trocado(self):
        sol = self.pagar()
        for errado in ({"senha": "outra"}, {"aceite": ""}, {"documento": "0" * 64}):
            with self.subTest(errado):
                self.assertEqual(self.assinar(sol, self.dono, **errado).status_code, 200)
                self.assertEqual(self.total(), 0)

    def test_so_quem_e_parte_assina(self):
        sol = self.pagar()
        for user in (self.outro_gestor, self.colega, self.financeiro):
            with self.subTest(user.email):
                self.assertEqual(self.assinar(sol, user).status_code, 403)
                self.assertEqual(self.client.get(self.url(sol)).status_code, 403)
        self.assertEqual(self.total(), 0)

    def test_ninguem_assina_duas_vezes_nem_pelos_dois(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        self.assinar(sol, self.dono)
        self.assertEqual(self.total(), 1)
        S.objects.filter(pk=sol.pk).update(aprovado_por_gestor=self.dono, nome_gestor="")
        self.assinar(sol, self.dono)
        self.assertEqual(self.total(), 1)
        self.assertFalse(sol.concluido)

    def test_nao_assina_antes_de_pagar(self):
        sol = self.aprovada(aprovado_por_gestor=self.chefe)
        self.assinar(sol, self.dono)
        self.assertEqual((self.total(), DocumentoAssinatura.objects.count()), (0, 0))

    def test_arquivo_adulterado_nao_e_assinado_nem_mostrado(self):
        sol = self.pagar()
        doc = assinaturas.documento_atual(sol)
        doc.arquivo.save("x.pdf", ContentFile(b"%PDF-outro"))
        self.assinar(sol, self.dono)
        self.assertEqual(self.total(), 0)
        self.assertEqual(self.client.get(f"/reembolso/{sol.pk}/pdf/").status_code, 503)

    def test_tela_de_quem_falta_mostra_o_botao(self):
        sol = self.pagar()
        self.entrar(self.dono)
        self.assertContains(self.client.get("/meus-reembolsos/"), self.url(sol))
        self.assertContains(self.client.get(self.url(sol)), "senha")
        self.assinar(sol, self.dono)
        self.assertNotContains(self.client.get("/meus-reembolsos/"), self.url(sol))


    def test_tela_inicial_avisa_so_quem_falta(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        # Duas vezes: no aviso do alto da tela e no sino.
        for user, avisa in ((self.chefe, 2), (self.dono, 0), (self.outro_gestor, 0)):
            with self.subTest(user.email):
                html = self.entrar(user).get("/").content.decode()
                self.assertEqual(html.count(self.url(sol)), avisa)


class LembreteTest(BaseAssinatura):
    def test_financeiro_lembra_so_quem_falta(self):
        sol = self.pagar()
        self.assinar(sol, self.dono)
        mail.outbox.clear()
        url = reverse("intra:reembolso_enviar_docusign", args=[sol.pk])
        self.assertEqual(self.client.post(url).status_code, 403)
        self.entrar(self.financeiro).post(url)
        self.assertEqual(self.destinos(), [self.chefe.email])


class EdicaoTest(BaseAssinatura):
    def editar(self, sol, **campos):
        self.entrar(self.financeiro)
        dados = {
            "centro_custo": "Área",
            "tipo_despesa_0": "PASSAGENS",
            "cod_despesa_0": "1",
            "data_despesa_0": "2026-01-10",
            "descricao_0": "ônibus",
            "valor_0": "10,00",
            "nome_gestor": self.chefe.email,
            "forma_pagamento": "PIX",
            "pix_chave": "chave",
            "pix_banco": "Banco",
            "pix_cpf": "52998224725",
            "status_admin": "pago_aguardando_assinaturas",
        }
        dados.update(campos, versao=situacao.versao(sol.pk))
        self.client.post(reverse("intra:reembolso_admin_editar", args=[sol.pk]), dados)
        sol.refresh_from_db()

    def assinada(self):
        sol = self.pagar()
        self.editar(sol)
        self.assinar(sol, self.dono)
        return sol, assinaturas.documento_atual(sol)

    def test_modificar_conta_um_tempo_so_para_conferir_e_gerar(self):
        sol, _ = self.assinada()
        antes = time.monotonic()
        with patch("intra.assinaturas.gerar_pdf", side_effect=ComprovanteIndisponivel(FALTOU_TEMPO)) as gerar, \
                patch("intra.views.reembolso._erros_do_pedido", side_effect=lambda *_, **__: vistos.append(time.monotonic()) or []):
            vistos = []
            self.editar(sol, descricao_0="outra coisa")
        comeco = gerar.call_args.kwargs["comeco"]
        self.assertTrue(antes <= comeco <= vistos[0], (antes, comeco, vistos))

    def test_mudar_o_conteudo_pede_assinatura_de_novo(self):
        sol, doc = self.assinada()
        self.assinar(sol, self.chefe)
        self.assertTrue(sol.concluido)
        mail.outbox.clear()
        self.editar(sol, descricao_0="outra coisa", status_admin="concluido")
        self.assertFalse(sol.concluido)
        novo = assinaturas.documento_atual(sol)
        self.assertNotEqual(novo.pk, doc.pk)
        self.assertEqual(novo.assinaturas.count(), 0)
        self.assertEqual(doc.assinaturas.count(), 2)  # as antigas ficam guardadas
        self.assertEqual(self.destinos(), [self.chefe.email, self.dono.email])

    def test_o_codigo_impresso_abre_sempre_o_mesmo_documento(self):
        """Quem tem o PDF antigo na mão confere o antigo, e não o que o substituiu."""
        sol, doc = self.assinada()
        url, antigo = f"/reembolso/{sol.pk}/pdf/", self.codigo_impresso(sol)
        self.editar(sol, descricao_0="outra coisa")
        self.assinar(sol, self.dono)
        novo = self.codigo_impresso(sol)
        self.assertNotEqual(antigo, novo)
        for codigo, dono in ((antigo, doc), (novo, assinaturas.documento_atual(sol))):
            conteudo = self.client.get(url, {"original": codigo}).getvalue()
            self.assertEqual(hashlib.sha256(conteudo).hexdigest(), dono.sha256)
        outro = self.aprovada()
        self.assertEqual(self.client.get(f"/reembolso/{outro.pk}/pdf/", {"original": antigo}).status_code, 404)
        self.assertEqual(self.entrar(self.colega).get(url, {"original": antigo}).status_code, 403)

    def test_salvar_sem_mudar_mantem_as_assinaturas(self):
        sol, doc = self.assinada()
        self.editar(sol)
        self.assertEqual(assinaturas.documento_atual(sol), doc)
        self.assertEqual(doc.assinaturas.count(), 1)

    def test_voltar_para_antes_do_pagamento_descarta_o_documento(self):
        sol, _ = self.assinada()
        self.editar(sol, status_admin="aguardando_pagamento")
        self.assertIsNone(assinaturas.documento_atual(sol))


class DocusignOpcionalTest(BaseAssinatura):
    def test_pedido_que_ja_esta_no_docusign_continua_la(self):
        sol = self.aprovada(pago=True, envelope_id_docusign="env-1", status_docusign="sent")
        self.entrar(self.dono)
        with patch("intra.views.pagamento.criar_url_assinatura", return_value="https://docusign.invalid/x"):
            resposta = self.client.get(self.url(sol))
        self.assertEqual(resposta["Location"], "https://docusign.invalid/x")
        self.assertEqual(DocumentoAssinatura.objects.count(), 0)

    @override_settings(ASSINATURA_PROVEDOR="docusign")
    def test_empresa_pode_escolher_o_docusign(self):
        with patch(
            "intra.pedido_assinatura.enviar_documento_para_assinatura",
            return_value={"envelopeId": "env-9", "status": "sent"},
        ) as externo:
            sol = self.pagar()
        externo.assert_called_once()
        self.assertEqual(sol.envelope_id_docusign, "env-9")
        self.assertEqual(DocumentoAssinatura.objects.count(), 0)
