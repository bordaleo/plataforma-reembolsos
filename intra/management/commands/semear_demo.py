"""Preenche a demonstração com uma empresa fictícia.

Só roda com DEMO=True e em banco sem usuários, para nunca tocar em dados reais.
"""
import os
from datetime import timedelta
from io import BytesIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.timezone import localtime
from reportlab.pdfgen import canvas

from intra import assinaturas
from intra.models import (
    AssinaturaReembolso,
    CentroCusto,
    EnvioNoMes,
    ItemReembolso,
    PerfilSolicitante,
    Programa,
    RegraUsuario,
    SolicitacaoReembolso as S,
    TipoDespesa,
)

CPF = "123.456.789-09"  # fictício, com dígitos que conferem
CPF_ANTIGO = "000.000.000-00"  # o formulário não aceita mais
PROGRAMAS = ["Comercial", "Operações", "Recursos Humanos"]
CODIGOS = [
    ("2.1.01", "Alimentação"),
    ("2.1.02", "Transporte"),
    ("2.1.03", "Material de escritório"),
    ("2.1.04", "Hospedagem"),
]
# dias atrás, quem pediu, programa, tipo, código, descrição, valor, etapa
PEDIDOS = [
    (1, "ana", 0, "REFEICAO", 0, "Almoço com cliente", "86.40", "gestor"),
    (2, "diego", 1, "ESTACIONAMENTO", 1, "Estacionamento em visita", "32.00", "gestor"),
    (4, "ana", 0, "LOCOMACAO", 1, "Táxi para reunião", "58.70", "financeiro"),
    (6, "diego", 1, "OUTROS_MATERIAIS", 2, "Material para treinamento", "143.90", "pagar"),
    (9, "ana", 0, "HOSPEDAGEM", 3, "Hotel em feira do setor", "412.00", "assinar"),
    (12, "diego", 1, "PEDAGIO", 1, "Pedágio de ida e volta", "27.80", "rejeitado"),
    (35, "ana", 0, "REFEICAO", 0, "Jantar em viagem", "94.50", "concluido"),
    (48, "diego", 2, "OUTROS_MATERIAIS", 2, "Impressão de apostilas", "210.00", "concluido"),
    (70, "ana", 0, "LOCOMACAO", 1, "Aplicativo de transporte", "41.30", "concluido"),
    (95, "diego", 1, "HOSPEDAGEM", 3, "Hotel em visita técnica", "365.00", "concluido"),
]


def _recibo(descricao, valor):
    saida = BytesIO()
    folha = canvas.Canvas(saida, pagesize=(300, 200))
    folha.drawString(30, 160, "RECIBO DE EXEMPLO")
    folha.drawString(30, 130, descricao)
    folha.drawString(30, 110, "R$ " + valor.replace(".", ","))
    folha.drawString(30, 60, "Documento fictício, sem valor.")
    folha.save()
    return ContentFile(saida.getvalue(), "recibo-exemplo.pdf")


class Command(BaseCommand):
    help = "Cria os dados fictícios da demonstração."

    def handle(self, *args, **options):
        senha = os.environ.get("DEMO_SENHA", "")
        if not settings.DEMO:
            raise CommandError("Defina DEMO=True para usar este comando.")
        if len(senha) < 12:
            raise CommandError("Defina DEMO_SENHA com pelo menos 12 caracteres.")
        if get_user_model().objects.exists():
            self._trocar_cpf_antigo()
            self.stdout.write("O banco já tem usuários. Nada foi criado.")
            return
        with transaction.atomic():
            self._criar(senha)
        self.stdout.write("Demonstração pronta.")

    def _trocar_cpf_antigo(self):
        """Numa demonstração criada antes da conferência dos dígitos, ninguém conseguiria enviar pedido."""
        # Pedido pago fica como está: o documento dele já foi gerado.
        lugares = ((PerfilSolicitante.objects.all(), "cpf_pix"), (S.objects.filter(pago=False), "pix_cpf"))
        for registros, campo in lugares:
            for registro in registros:  # cifrado no banco: não dá para buscar pelo valor
                if getattr(registro, campo) == CPF_ANTIGO:
                    type(registro).objects.filter(pk=registro.pk).update(**{campo: CPF})

    def _pessoa(self, login, nome, senha, papel=None):
        email = f"{login}@empresa.example"
        user = get_user_model().objects.create_user(login, email, senha)
        PerfilSolicitante.objects.create(
            user=user,
            nome_solicitante=nome,
            tipo_pessoa="PF",
            forma_pagamento="PIX",
            chave_pix=email,
            banco_pix="Banco Exemplo",
            cpf_pix=CPF,
        )
        if papel:
            RegraUsuario.objects.create(user=user, role=papel)
        return user

    def _criar(self, senha):
        TipoDespesa.objects.get_or_create(codigo="HOSPEDAGEM", defaults={"nome": "Hospedagem", "ordem": 99})
        Programa.objects.all().delete()
        CentroCusto.objects.all().delete()
        for ordem, nome in enumerate(PROGRAMAS):
            Programa.objects.create(nome=nome, ordem=ordem)
            for codigo, descricao in CODIGOS:
                CentroCusto.objects.create(PROGRAMA=nome, CODIGO=codigo, DESCRICAO=descricao)

        pessoas = {
            "ana": self._pessoa("ana", "Ana Exemplo", senha),
            "diego": self._pessoa("diego", "Diego Amostra", senha),
        }
        gestor = self._pessoa("bruno", "Bruno Modelo", senha, RegraUsuario.ROLE_GESTOR)
        financeiro = self._pessoa(
            "carla", "Carla Teste", senha, RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO
        )
        for pedido in PEDIDOS:
            self._pedido(pessoas, gestor, financeiro, *pedido)

    def _pedido(
        self, pessoas, gestor, financeiro, dias, quem, programa, tipo, codigo, desc, valor, etapa
    ):
        dono, data = pessoas[quem], timezone.now() - timedelta(days=dias)
        campos = {}
        if etapa == "rejeitado":
            campos = {
                "status": S.STATUS_REJEITADO,
                "status_gestor": S.STATUS_REJEITADO,
                "motivo_rejeicao_gestor": "O comprovante está ilegível.",
            }
        elif etapa != "gestor":
            campos = {"status_gestor": S.STATUS_APROVADO}
        if campos:
            campos.update(aprovado_por_gestor=gestor, aprovado_em_gestor=data)
        if etapa in ("pagar", "assinar", "concluido"):
            campos.update(
                status=S.STATUS_AGUARDANDO_PAGAMENTO,
                status_gestor_admin=S.STATUS_APROVADO,
                aprovado_por_gestor_admin=financeiro,
                aprovado_em_gestor_admin=data,
            )
        if etapa in ("assinar", "concluido"):
            campos.update(status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, pago=True, pago_em=data)
        sol = S.objects.create(
            user=dono,
            centro_custo=PROGRAMAS[programa],
            cod_despesa="",
            valor_total=valor,
            forma_pagamento="PIX",
            pix_chave=dono.email,
            pix_banco="Banco Exemplo",
            pix_cpf=CPF,
            nome_gestor=gestor.email,
            **campos,
        )
        ItemReembolso.objects.create(
            solicitacao=sol,
            tipo_despesa=tipo,
            cod_despesa=CODIGOS[codigo][0],
            data_despesa=localtime(data).date(),
            descricao=desc,
            valor=valor,
            anexo=_recibo(desc, valor),
        )
        S.objects.filter(pk=sol.pk).update(criado_em=data)
        EnvioNoMes.objects.get_or_create(pessoa=dono, mes=localtime(data).date().replace(day=1))
        if etapa in ("assinar", "concluido"):
            sol.refresh_from_db()
            doc = assinaturas.preparar(sol)
        if etapa == "concluido":
            for user in (dono, gestor):
                assinaturas.assinar(sol, user, doc.sha256, "192.0.2.1", "Demonstração")
            AssinaturaReembolso.objects.filter(documento=doc).update(assinado_em=data)
            S.objects.filter(pk=sol.pk).update(concluido_em=data)
        # Estas datas nascem com o dia de hoje.
        sol.historico.update(criado_em=data)
        sol.documentos_assinatura.update(criado_em=data)
