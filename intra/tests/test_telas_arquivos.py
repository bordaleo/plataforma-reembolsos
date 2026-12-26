"""Estilo e script moram em arquivos; os dados chegam ao script como JSON."""
import json
import re
from pathlib import Path

from django.contrib.staticfiles import finders
from django.test import SimpleTestCase
from django.urls import reverse

from intra.models import PerfilSolicitante

from .base import BaseReembolso

TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "intra"
TEXTO = '</script><script>alert("x")</script>\'&'


class TemplatesTest(SimpleTestCase):
    def test_nada_de_estilo_ou_script_escrito_na_tela(self):
        for tela in TEMPLATES.glob("*.html"):
            with self.subTest(tela=tela.name):
                texto = tela.read_text(encoding="utf-8")
                self.assertNotRegex(texto, r"<style|<script\s*>|\|safe|autoescape off")

    def test_nenhuma_tela_carrega_arquivo_de_outro_site(self):
        for pasta, tipo in (("templates", "html"), ("static/css", "css")):
            arquivos = list((TEMPLATES.parents[1] / pasta).rglob(f"*.{tipo}"))
            self.assertTrue(arquivos)
            for arquivo in arquivos:
                with self.subTest(arquivo.name):
                    self.assertNotRegex(
                        arquivo.read_text(encoding="utf-8"),
                        r"""(?i)<(script|link|img|iframe)\b[^>]*(src|href)=["']?(https?:)?//|(url\(|@import)\s*["']?(https?:)?//""",
                    )

    def test_arquivos_citados_existem(self):
        for tela in TEMPLATES.glob("*.html"):
            for nome in re.findall(r"\{% static '([^']+)' %\}", tela.read_text(encoding="utf-8")):
                with self.subTest(tela=tela.name, arquivo=nome):
                    self.assertIsNotNone(finders.find(nome))


class DadosDaTelaTest(BaseReembolso):
    def dados(self, resposta):
        """Lê o que o script da tela vai ler, e confere que nada escapou para o HTML."""
        html = resposta.content.decode()
        self.assertNotIn('<script>alert', html)
        return json.loads(re.search(r'id="dados-da-tela"[^>]*>(.*?)</script>', html, re.S)[1])

    def test_perfil_no_formulario(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix=TEXTO)
        tela = self.dados(self.entrar(self.dono).get(reverse("intra:reembolso")))
        self.assertEqual(tela["perfil"]["chave_pix"], TEXTO)
        self.assertIsNone(tela["solicitacao"])

    def test_pedido_em_edicao(self):
        sol = self.solicitacao(pix_chave=TEXTO)
        sol.itens.update(descricao=TEXTO)
        url = reverse("intra:reembolso_admin_editar", args=[sol.pk])
        tela = self.dados(self.entrar(self.financeiro).get(url))
        self.assertEqual(tela["solicitacao"]["pix_chave"], TEXTO)
        self.assertEqual(tela["solicitacao"]["itens"][0]["descricao"], TEXTO)

    def test_centro_de_custo_no_dashboard(self):
        self.aprovada(centro_custo=TEXTO)
        tela = self.dados(self.entrar(self.financeiro).get(reverse("intra:dashboard_gestor")))
        self.assertEqual([area["centro_label"] for area in tela["areas"]], [TEXTO])
