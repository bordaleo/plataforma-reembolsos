"""Gera os PDFs abertos na tela inicial: o manual e a política de reembolso.

Rode depois de mudar `manual.html`, as imagens do manual ou o modelo da política:

    python docs/gerar_pdfs.py

Precisa do Google Chrome ou do Microsoft Edge. Não usa banco nem servidor.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PDFS = RAIZ / "intra" / "static" / "pdfs"
NAVEGADORES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    shutil.which("google-chrome") or "",
    shutil.which("chromium") or "",
]


def manual_html():
    sys.path.insert(0, str(RAIZ))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "base.settings_teste")
    import django

    django.setup()
    from django.template.loader import render_to_string

    pasta = (RAIZ / "intra" / "static").as_uri()
    html = render_to_string("intra/manual.html").replace(' loading="lazy"', "")
    return html.replace("/static/manual", f"{pasta}/manual").replace("/static/marca", f"{pasta}/marca")


def gerar(html, destino, navegador):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        origem = Path(tmp) / "pagina.html"
        origem.write_text(html, encoding="utf-8")
        saida = Path(tmp) / "saida.pdf"
        subprocess.run(
            [
                navegador,
                "--headless=new",
                "--allow-file-access-from-files",
                "--no-pdf-header-footer",
                f"--user-data-dir={Path(tmp) / 'perfil'}",
                f"--print-to-pdf={saida}",
                origem.as_uri(),
            ],
            check=True,
            timeout=60,
            capture_output=True,
        )
        shutil.copyfile(saida, destino)
    print(f"{destino.relative_to(RAIZ)}: {destino.stat().st_size // 1024} KB")


if __name__ == "__main__":
    navegador = next((n for n in NAVEGADORES if n and Path(n).exists()), None)
    if not navegador:
        sys.exit("Não encontrei o Chrome nem o Edge.")
    gerar(manual_html(), PDFS / "manual-de-uso.pdf", navegador)
    politica = RAIZ / "docs" / "modelos" / "politica-de-reembolso.html"
    gerar(politica.read_text(encoding="utf-8"), PDFS / "politica-de-reembolso.pdf", navegador)
