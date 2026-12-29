"""Grava abertos os comprovantes e documentos, para voltar a uma versão que não os abre cifrados. Só com o sistema fora do ar."""
from django.core.management.base import BaseCommand, CommandError

from intra import protecao

from .trocar_chave import opcao_dos_perdidos, regravar_arquivos


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        opcao_dos_perdidos(parser)

    def handle(self, *args, aceitar_perdidos, **options):
        deu, texto = regravar_arquivos(protecao.decifrar_arquivo, aceitar_perdidos)
        if not deu:
            raise CommandError(f"{texto} Não volte à versão anterior: rode de novo depois de resolver.")
        self.stdout.write(
            f"{texto} Publique agora a versão anterior: esta aqui cifra o que for enviado. "
            "Se desistir da volta, rode `python manage.py migrate` e depois `python manage.py trocar_chave`."
        )
