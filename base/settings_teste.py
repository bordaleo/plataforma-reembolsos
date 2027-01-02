"""Configuração dos testes: banco em memória, sem e-mail, S3 ou DocuSign reais.

`python manage.py test` usa este arquivo sozinho, mesmo que o ambiente
tenha DATABASE_URL ou chaves de produção.
"""
import os
import tempfile

# Antes de ler o settings: os testes não dependem do que está no ambiente.
os.environ.update(
    DJANGO_DEBUG="True", DADOS_CHAVE="", DATABASE_URL="", COPIA_CHAVE="", COPIA_DESTINO="", COPIA_DIAS="",
    LIMPEZA_AUTOMATICA="", DEMO="", PERSONALIZACAO_ATIVA="", EMAIL_USE_TLS="",
    AWS_ACCESS_KEY_ID="", AWS_SECRET_ACCESS_KEY="", AWS_STORAGE_BUCKET_NAME="",
    SITE_ATIVO="", SITE_EMAIL="", SITE_WHATSAPP="",
    ARQUIVOS_PASTA="", ATRAS_DE_PROXY="", HSTS_SEGUNDOS="", PRAZO_GUARDA_ANOS="", CADASTROS_POR_HORA="", EMAIL_PORT="",
)

from .settings import *  # noqa: E402,F401,F403

DATABASES = {
    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
}
# Só na verificação do GitHub: PostgreSQL descartável, sempre na própria máquina.
if os.environ.get("TESTE_BANCO") == "postgres":
    DATABASES["default"] = {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": "127.0.0.1",
        "PORT": "5432",
        "USER": "postgres",
        "NAME": "postgres",
    }
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
EMAIL_HOST = "localhost"
EMAIL_HOST_USER = ""
EMAIL_HOST_PASSWORD = ""
DEFAULT_FROM_EMAIL = "reembolsos@example.test"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
# Os modelos escolhem o lugar dos arquivos por estas chaves: nada de S3 nem da pasta media/.
AWS_ACCESS_KEY_ID = AWS_SECRET_ACCESS_KEY = AWS_STORAGE_BUCKET_NAME = ""
_pasta_arquivos = tempfile.TemporaryDirectory(prefix="reembolsos-teste-")
MEDIA_ROOT = _pasta_arquivos.name
TEM_DADOS_CHAVE = True
DADOS_CHAVES_SECRETAS = ["texto fixo dos testes, sem valor fora daqui"]
DEMO = False
TAREFAS_NA_HORA = True
PERSONALIZACAO_ATIVA = False
AVISO_DE_ERRO_EMAIL = []
SITE_ATIVO = False
SITE_EMAIL = ""
SITE_WHATSAPP = ""
ASSINATURA_PROVEDOR = "interno"
DOCUSIGN_INTEGRATION_KEY = ""
DOCUSIGN_USER_ID = ""
DOCUSIGN_ACCOUNT_ID = ""
DOCUSIGN_PRIVATE_KEY = ""
DOCUSIGN_BASE_URI = "https://docusign.invalid"
DOCUSIGN_AUTH_SERVER = "docusign.invalid"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
LOGGING = {"version": 1, "disable_existing_loggers": True}
