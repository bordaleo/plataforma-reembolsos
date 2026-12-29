"""Escreve numa pasta nova tudo o que é da empresa, aberto: uma planilha e os arquivos. Para a saída do cliente."""
from django.core.management.base import BaseCommand, CommandError

from intra import exportacao
from intra.registro import motivo


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("pasta", help="O caminho inteiro de uma pasta que ainda não existe, fora do sistema.")
        parser.add_argument("--sem-docusign", action="store_true", help="Não baixar os documentos que estão no DocuSign.")

    def handle(self, *args, pasta, sem_docusign, **options):
        try:
            feita = exportacao.exportar(pasta, com_docusign=not sem_docusign)
        except exportacao.NaoDeu as erro:
            raise CommandError(str(erro)) from erro
        except Exception as erro:  # sem isto, o log do servidor receberia dados de pessoas
            raise CommandError(
                f"A exportação não foi feita ({motivo(erro)}). O que já saiu está aberto na pasta terminada em .parcial: "
                "apague-a. O erro inteiro sai com --traceback."
            ) from erro
        problemas = []
        if feita["faltam"]:
            problemas.append(f"{len(feita['faltam'])} arquivo(s) não foram achados, não abriram ou não conferem")
        if feita["fechados"]:
            problemas.append(f"{len(feita['fechados'])} dado(s) não abriram")
        self.stdout.write(
            f"{'Exportado' if problemas else 'Exportado e conferido'}: {sum(feita['linhas'].values())} registro(s) e {feita['arquivos']} arquivo(s) em {pasta}. "
            "Tudo está aberto, com CPF e dados bancários: entregue por um meio seguro e apague daqui."
        )
        if problemas:
            raise CommandError(f"O resto está pronto, mas {' e '.join(problemas)}. A lista está no LEIA-ME.txt.")
