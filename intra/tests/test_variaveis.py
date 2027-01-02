"""As variáveis do ambiente: o que faz o sistema não ligar, o que vale quando estão vazias e cada modelo que o projeto entrega."""
import os
import re
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

CHAVES = {"DJANGO_SECRET_KEY": "x" * 50, "DADOS_CHAVE": "a" * 40}
BANCO = {"DATABASE_URL": "postgresql:///rf-x?host=/var/run/postgresql"}
PASTA = {"ARQUIVOS_PASTA": os.path.abspath(os.sep + "arquivos")}
AWS = {"AWS_ACCESS_KEY_ID": "uma", "AWS_SECRET_ACCESS_KEY": "outra"}
BALDE = {"AWS_STORAGE_BUCKET_NAME": "balde"}
PUBLICADO = {**CHAVES, **BANCO, **PASTA}
DO_SISTEMA = ("DJANGO_", "DADOS_", "DATABASE_", "DEMO", "ARQUIVOS_", "AWS_", "EMAIL_", "DEFAULT_", "PERSONALIZACAO_", "RENDER_", "COPIA_", "SITE_")


def do_projeto(*caminho):
    return settings.BASE_DIR.joinpath(*caminho).read_text(encoding="utf-8")


def variaveis(texto):
    return dict(re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", texto, re.M))


class ComAmbiente(SimpleTestCase):
    def ligar(self, mostrar="'ligou'", modulo="settings", **ambiente):
        limpo = {c: v for c, v in os.environ.items() if not c.startswith(DO_SISTEMA)}
        return subprocess.run(
            [sys.executable, "-c", f"from base import {modulo} as s; print({mostrar})"],
            env={**limpo, "PYTHONUTF8": "1", **ambiente}, cwd=settings.BASE_DIR, capture_output=True, text=True, encoding="utf-8",
        )

    def le(self, mostrar, **ambiente):
        feito = self.ligar(mostrar, **ambiente)
        self.assertEqual(feito.returncode, 0, feito.stderr)
        return feito.stdout.strip()

    def recusa(self, *citadas, **ambiente):
        feito = self.ligar(**ambiente)
        self.assertNotEqual(feito.returncode, 0, ambiente)
        mensagem = feito.stderr.strip().splitlines()[-1]
        self.assertIn("ImproperlyConfigured", mensagem)
        for citada in citadas:
            self.assertIn(citada, mensagem)
        return mensagem


class RecusaTest(ComAmbiente):
    def test_liga_e_desliga_so_aceita_true_false_ou_vazio(self):
        for nome, vazio in (("EMAIL_USE_TLS", "True"), ("PERSONALIZACAO_ATIVA", "False"), ("DEMO", "False")):
            for valor, vale in (("", vazio), (" TRUE ", "True"), ("false", "False")):
                with self.subTest(nome, valor=valor):
                    self.assertEqual(self.le(f"s.{nome}", **PUBLICADO, **{nome: valor}), vale)
            self.assertEqual(self.le(f"s.{nome}", **PUBLICADO), vazio)
            for valor in ("1", "sim"):
                with self.subTest(nome, valor=valor):
                    mensagem = self.recusa(f"{nome} precisa ser True ou False", **PUBLICADO, **{nome: valor})
                    self.assertNotIn(valor, mensagem)
            self.recusa(nome, DJANGO_DEBUG="True", **{nome: "sim"})  # no computador também

    def test_publicado_precisa_dizer_qual_e_o_banco(self):
        for vazia in ({}, {"DATABASE_URL": " "}):
            self.recusa("Defina DATABASE_URL", "sqlite:///", **CHAVES, **PASTA, **vazia)
        nome = "s.DATABASES['default']['NAME']"
        self.assertEqual(self.le(nome, **{**PUBLICADO, "DATABASE_URL": "sqlite:///escrito.sqlite3"}), "escrito.sqlite3")
        self.assertTrue(self.le(nome, DJANGO_DEBUG="True").endswith("db.sqlite3"))

    def test_publicado_precisa_dizer_onde_ficam_os_comprovantes(self):
        for resto in ({}, AWS, {"ARQUIVOS_PASTA": " "}, {"AWS_STORAGE_BUCKET_NAME": " "}):
            with self.subTest(resto):
                self.recusa("AWS_STORAGE_BUCKET_NAME", "ARQUIVOS_PASTA", **CHAVES, **BANCO, **resto)

    def test_as_chaves_da_aws_vao_juntas(self):
        for falta in AWS:
            for vazia in ("", " "):
                for resto in (PUBLICADO, {**PUBLICADO, **BALDE}, {"DJANGO_DEBUG": "True"}):
                    with self.subTest(falta, vazia=vazia, resto=resto):
                        mensagem = self.recusa(f"Falta {falta}", **{**resto, **AWS, falta: vazia})
                        self.assertNotIn("outra", mensagem)
        for resto in (PUBLICADO, {"DJANGO_DEBUG": "True"}):
            self.assertNotIn("balde", self.recusa("AWS_STORAGE_BUCKET_NAME", *AWS, **resto, **BALDE))

    def test_regiao_vazia_vale_a_padrao(self):
        for valor, vale in (("", "us-east-2"), (" ", "us-east-2"), (" sa-east-1 ", "sa-east-1")):
            self.assertEqual(self.le("s.AWS_S3_REGION_NAME", **PUBLICADO, AWS_S3_REGION_NAME=valor), vale)

    def test_remetente_vazio_usa_a_conta_quando_ela_e_um_email(self):
        conta = {"EMAIL_HOST_USER": "conta@example.test"}
        for ambiente, vale in (
            ({**conta}, "conta@example.test"), ({**conta, "DEFAULT_FROM_EMAIL": " "}, "conta@example.test"),
            ({**conta, "DEFAULT_FROM_EMAIL": "Acme <a@example.test>"}, "Acme <a@example.test>"),
            ({"EMAIL_HOST_USER": "apikey", "DEFAULT_FROM_EMAIL": ""}, ""), ({"DEFAULT_FROM_EMAIL": ""}, ""),
        ):
            with self.subTest(ambiente):
                self.assertEqual(self.le("s.DEFAULT_FROM_EMAIL", **PUBLICADO, **ambiente), vale)

    def test_os_testes_nao_dependem_do_ambiente_de_quem_programa(self):
        feito = self.ligar(
            modulo="settings_teste", **BALDE, AWS_ACCESS_KEY_ID="uma", DEMO="sim", PERSONALIZACAO_ATIVA="sim", EMAIL_USE_TLS="sim"
        )
        self.assertEqual(feito.stdout.strip(), "ligou", feito.stderr)
        feito = self.ligar(
            modulo="settings_teste", ARQUIVOS_PASTA="solta", ATRAS_DE_PROXY="sim", HSTS_SEGUNDOS="muitos", PRAZO_GUARDA_ANOS="0",
            CADASTROS_POR_HORA="0", EMAIL_PORT="porta",
        )
        self.assertEqual(feito.stdout.strip(), "ligou", feito.stderr)
        # Estas duas só são lidas com o sistema publicado.
        self.assertEqual(
            self.le("s.os.environ['ATRAS_DE_PROXY'] + s.os.environ['HSTS_SEGUNDOS']", modulo="settings_teste", ATRAS_DE_PROXY="sim", HSTS_SEGUNDOS="muitos"),
            "",
        )
        feito = self.ligar(modulo="settings_teste", AWS_SECRET_ACCESS_KEY="outra")
        self.assertEqual(feito.stdout.strip(), "ligou", feito.stderr)


class ModelosTest(ComAmbiente):
    """Lê os arquivos do projeto: um modelo que o sistema recuse falha aqui, e não na instalação."""

    ONDE = "s.STORAGES['default']['BACKEND'].split('.')[-1], s.DEMO, s.EMAIL_USE_TLS"
    NO_DISCO, NO_S3 = "FileSystemStorage False True", "S3Boto3Storage False True"

    def test_no_computador_e_ao_reunir_os_arquivos_do_site(self):
        self.assertEqual(self.le(self.ONDE, DJANGO_DEBUG="True"), self.NO_DISCO)
        self.assertEqual(self.le(self.ONDE, **{**variaveis(do_projeto(".env.example")), "DJANGO_DEBUG": "True"}), self.NO_DISCO)

    def test_demonstracao_do_render(self):
        texto = do_projeto("render.yaml")
        demo = dict(re.findall(r'- key: (\w+)\s+value: "(.*)"', texto))
        demo |= {nome: "x" * 50 for nome in re.findall(r"- key: (\w+)\s+generateValue: true", texto)}
        self.assertLessEqual({"DEMO", "DJANGO_DEBUG", "DJANGO_SECRET_KEY"}, set(demo))
        self.assertEqual(self.le(self.ONDE, **demo, RENDER_EXTERNAL_HOSTNAME="x.onrender.com"), "FileSystemStorage True True")

    def test_verificacao_do_github(self):
        passo = do_projeto(".github", "workflows", "verificar.yml").partition("- name: Ligar como no Render")[2].partition("run: |")[0]
        ambiente = dict(re.findall(r'^ +([A-Z_]+): "(.*)"', passo, re.M))
        self.assertEqual(ambiente["DJANGO_DEBUG"], "False")
        self.assertEqual(self.le(self.ONDE, **ambiente, DJANGO_SECRET_KEY="x" * 50), "FileSystemStorage True True")

    def test_modelo_de_variaveis_preenchido(self):
        modelo = {**variaveis(do_projeto(".env.example")), **CHAVES, **BANCO}
        self.assertEqual(self.le(self.ONDE, **{**modelo, **PASTA}), self.NO_DISCO)
        self.assertEqual(self.le(self.ONDE, **{**modelo, **AWS, **BALDE}), self.NO_S3)

    def test_instalacao_propria(self):
        texto = do_projeto("instalar", "reeflua.sh").partition('cat >"$novo" <<FIM\n')[2].partition("\nFIM\n")[0]
        texto = texto.replace("$casa", PASTA["ARQUIVOS_PASTA"]).replace("$conta", "rf-x").replace("$1", "x.example.test")
        empresa = {**variaveis(texto), **CHAVES, "COPIA_CHAVE": "c" * 40}
        self.assertNotIn("$", "".join(empresa.values()))
        self.assertEqual(self.le(self.ONDE, **empresa), self.NO_DISCO)
        com_copia = {**empresa, **AWS, "COPIA_DESTINO": "s3://copias/x"}
        self.assertEqual(self.le(self.ONDE, **com_copia), self.NO_DISCO)
        self.assertEqual(self.le("s.AWS_ACCESS_KEY_ID", **com_copia), "uma")

    def test_render_com_s3(self):
        self.assertEqual(self.le(self.ONDE, **CHAVES, **BANCO, **AWS, **BALDE, RENDER_EXTERNAL_HOSTNAME="x.onrender.com"), self.NO_S3)
