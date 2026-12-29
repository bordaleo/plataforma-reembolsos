"""Cifra de novo CPF, PIX, agência, conta, comprovantes e documentos com a primeira chave de DADOS_CHAVE."""
from collections import defaultdict

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from intra import copia, privacidade, protecao
from intra.arquivos import Parou, regravar
from intra.models import get_media_storage
from intra.registro import motivo


def opcao_dos_perdidos(parser):
    parser.add_argument(
        "--aceitar-perdidos", type=int, default=0, metavar="QUANTOS",
        help="Quantos comprovantes ou documentos em uso já se perderam de vez: sumiram ou estão danificados.",
    )


def regravar_arquivos(mudar, aceitar_perdidos=0):
    """Passa por todos os arquivos, em uso ou não. Devolve se deu certo e o que contar a quem rodou. Repetir continua de onde parou."""
    em_uso = copia.arquivos_em_uso()
    onde = defaultdict(lambda: "um arquivo que nenhum pedido usa", em_uso)
    try:
        nomes = {nome for _, nome in privacidade.arquivos_guardados()} | set(em_uso)
        trocados, nao_abrem, faltam = regravar(get_media_storage(), sorted(nomes), mudar)
    except Parou as erro:  # o texto do erro de origem traz o nome do arquivo, que pode ter o de uma pessoa
        return False, f"Os arquivos pararam no meio, em {onde[erro.nome]} ({motivo(erro.__cause__)}). Parte já mudou."
    except Exception as erro:
        return False, f"Não consegui listar os comprovantes e documentos ({motivo(erro)})."
    texto = f"Comprovantes e documentos: {trocados}."
    if get_user_model()._base_manager.exists():  # sem conta, o banco está à espera da cópia, e todos contam
        soltos = [nome for nome in nao_abrem if nome not in em_uso]
        faltam, nao_abrem = ([nome for nome in nomes if nome in em_uso] for nomes in (faltam, nao_abrem))
        if soltos:
            texto += (
                f" Outros {len(soltos)} não abrem, e nenhum pedido usa. Se falta a chave deles, acrescente no fim de DADOS_CHAVE "
                "e rode de novo. Se estão danificados, `python manage.py limpar_dados` os apaga."
            )
    if faltam:
        texto += (
            f" Não achei {len(faltam)}: {_lista(onde, faltam)}. Confira se este comando usa a mesma pasta ou o mesmo bucket do "
            "sistema."
        )
    if nao_abrem:
        texto += (
            f" {len(nao_abrem)} não abrem com DADOS_CHAVE: {_lista(onde, nao_abrem)}. Acrescente no fim da lista a chave com que "
            "foram gravados. Se estão danificados, ponha no lugar os de uma cópia de segurança ou troque o comprovante no pedido."
        )
    perdidos = len(faltam) + len(nao_abrem)
    if perdidos > aceitar_perdidos:
        return False, f"{texto} Só se eles se perderam de vez, rode com --aceitar-perdidos {perdidos}."
    return True, texto


def _lista(onde, nomes):
    return ", ".join(onde[nome] for nome in nomes[:20]) + (" e outros" if len(nomes) > 20 else "")


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        opcao_dos_perdidos(parser)

    def handle(self, *args, aceitar_perdidos, **options):
        if not settings.TEM_DADOS_CHAVE:
            raise CommandError(
                "DADOS_CHAVE não está definida: quem abre os dados é DJANGO_SECRET_KEY. "
                "Defina DADOS_CHAVE com a chave nova e, no fim, a atual. Nada foi mudado."
            )

        def trocar(texto):
            return protecao.cifrar(protecao.decifrar(texto))

        try:
            with transaction.atomic():
                totais = [
                    (modelo._meta.verbose_name_plural, protecao.regravar(modelo, campos, trocar))
                    for modelo, campos in (
                        (apps.get_model("intra", nome), campos) for nome, campos in protecao.CAMPOS.items()
                    )
                ]
        except protecao.ChaveErrada as erro:
            raise CommandError(f"{erro} Nada foi mudado.") from erro
        except DatabaseError as erro:
            raise CommandError(f"O banco recusou a troca ({erro}). Nada foi mudado. Tente de novo.") from erro
        for nome, total in totais:
            self.stdout.write(f"{nome}: {total}")
        deu, texto = regravar_arquivos(protecao.recifrar_arquivo, aceitar_perdidos)
        if not deu:
            raise CommandError(
                f"CPF, PIX e contas já estão com a primeira chave. {texto} Não tire nenhuma chave de DADOS_CHAVE. "
                "Resolva e rode de novo."
            )
        self.stdout.write(texto)
        self.stdout.write(
            "Pronto. Agora só a PRIMEIRA chave de DADOS_CHAVE abre estes dados e arquivos: não tire nem perca essa. "
            "As outras da lista já podem sair, mas guarde-as enquanto houver cópia de segurança feita com elas."
        )
