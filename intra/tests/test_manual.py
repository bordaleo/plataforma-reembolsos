import re
from urllib.parse import unquote

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse
from pypdf import PdfReader

from .base import BaseReembolso


class ManualTest(TestCase):
    def test_abre_sem_login_e_todas_as_imagens_existem(self):
        pagina = self.client.get(reverse("intra:manual"))
        self.assertEqual(pagina.status_code, 200)
        imagens = re.findall(r'<img src="/static/([^"]+)"', pagina.content.decode())
        self.assertGreater(len(imagens), 5)
        for imagem in imagens:
            with self.subTest(imagem):
                self.assertIsNotNone(finders.find(imagem))


class PdfsDaTelaInicialTest(BaseReembolso):
    def test_abrem_e_nao_trazem_dados_de_cliente(self):
        self.entrar(self.dono)
        html = self.client.get(reverse("intra:home")).content.decode()
        links = {unquote(x) for x in re.findall(r'href="/static/(pdfs/[^"]+)"', html)}
        self.assertEqual(
            links, {"pdfs/manual-de-uso.pdf", "pdfs/politica-de-reembolso.pdf"}
        )
        for link in links:
            with self.subTest(link):
                texto = "".join(p.extract_text() for p in PdfReader(finders.find(link)).pages)
                self.assertIn("reembolso", texto.lower())
                self.assertNotIn("parceiros", texto.lower())
