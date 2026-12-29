"""Cifra de novo CPF, PIX, agência, conta, comprovantes e documentos com a primeira chave de DADOS_CHAVE."""
from django.apps import apps
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction

from intra import copia, protecao
from intra.arquivos import regravar
from intra.models import get_media_storage
from intra.registro import motivo


def regravar_arquivos(mudar):
    """Passa por todos os arquivos em uso. Devolve se deu certo e o que contar a quem rodou. Repetir continua de onde parou."""
    onde = copia.arquivos_em_uso()
    try:
        trocados, nao_abrem, faltam = regravar(get_media_storage(), sorted(onde), mudar)
    except Exception as erro:  # o texto do erro traz o nome do arquivo, que pode ter o de uma pessoa
        return False, f"Os comprovantes e documentos pararam no meio ({motivo(erro)}). Parte já mudou."
    texto = f"Comprovantes e documentos: {trocados}."
    if faltam:
        texto += f" Não achei {len(faltam)}: {_lista(onde, faltam)}."
    if nao_abrem:
        texto += f" {len(nao_abrem)} não abrem com DADOS_CHAVE: {_lista(onde, nao_abrem)}."
    return not nao_abrem, texto


def _lista(onde, nomes):
    return ", ".join(onde[nome] for nome in nomes[:20]) + (" e outros" if len(nomes) > 20 else "")


class Command(BaseCommand):
    help = __doc__

    def handle(self, *args, **options):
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
        deu, texto = regravar_arquivos(protecao.recifrar_arquivo)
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
