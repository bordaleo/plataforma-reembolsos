import re

from django.contrib.staticfiles import finders
from django.test import TestCase
from django.urls import reverse


class ManualTest(TestCase):
    def test_abre_sem_login_e_todas_as_imagens_existem(self):
        pagina = self.client.get(reverse("intra:manual"))
        self.assertEqual(pagina.status_code, 200)
        imagens = re.findall(r'<img src="/static/([^"]+)"', pagina.content.decode())
        self.assertGreater(len(imagens), 5)
        for imagem in imagens:
            with self.subTest(imagem):
                self.assertIsNotNone(finders.find(imagem))
