"""Grava abertos os comprovantes e documentos, para voltar a uma versão que não os abre cifrados. Só com o sistema fora do ar."""
from django.core.management.base import BaseCommand, CommandError

from intra import protecao

from .trocar_chave import regravar_arquivos


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
        deu, texto = regravar_arquivos(protecao.decifrar_arquivo)
        if not deu:
            raise CommandError(f"{texto} Não volte à versão anterior: rode de novo depois de resolver.")
        self.stdout.write(
            f"{texto} Publique agora a versão anterior: esta aqui cifra o que for enviado. "
            "Se desistir da volta, rode `python manage.py trocar_chave`."
        )
