"""CPF, PIX e conta cifrados no banco, e registro de quem viu os de outra pessoa."""
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from io import StringIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import FieldError, ValidationError
from django.core.management import CommandError, call_command
from django.db import DataError, OperationalError, connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from .. import assinaturas, consultas, privacidade, protecao
from ..models import ConsultaDados as C, PerfilSolicitante, SolicitacaoReembolso
from intra import situacao
from .base import SENHA, S, BaseReembolso

User = get_user_model()
NOVA = "outro texto fixo dos testes, também sem valor"
ANTIGA = settings.DADOS_CHAVES_SECRETAS[0]


def gravado(modelo, campo, pk):
    """O que está no banco de verdade, sem passar pelo campo."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {campo} FROM {modelo._meta.db_table} WHERE id = %s", [pk])
        return cursor.fetchone()[0]


class CampoTest(BaseReembolso):
    def test_banco_guarda_cifrado_e_o_sistema_le_aberto(self):
        sol = self.solicitacao(pix_cpf="", transf_cpf=None)
        no_banco = gravado(S, "pix_chave", sol.pk)
        self.assertTrue(no_banco.startswith("c1:"))
        self.assertNotIn("PIX-SECRETA", no_banco)
        self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "PIX-SECRETA")
        self.assertEqual(S.objects.values_list("pix_chave", flat=True).get(pk=sol.pk), "PIX-SECRETA")
        self.assertEqual((gravado(S, "pix_cpf", sol.pk), gravado(S, "transf_cpf", sol.pk)), ("", None))

    def test_todo_jeito_de_gravar_cifra(self):
        sol = self.solicitacao()
        S.objects.filter(pk=sol.pk).update(pix_chave="Ação 1")
        self.assertTrue(gravado(S, "pix_chave", sol.pk).startswith("c1:"))
        sol.pix_chave = "Ação 2"
        S.objects.bulk_update([sol], ["pix_chave"])
        self.assertTrue(gravado(S, "pix_chave", sol.pk).startswith("c1:"))
        sol.refresh_from_db()
        self.assertEqual(sol.pix_chave, "Ação 2")

    def test_lista_de_campos_confere_com_os_modelos(self):
        for modelo in (PerfilSolicitante, SolicitacaoReembolso):
            campos = {f.name for f in modelo._meta.fields if isinstance(f, protecao.CampoProtegido)}
            self.assertEqual(campos, set(protecao.CAMPOS[modelo.__name__]))

    def test_tamanho_vale_para_o_texto_digitado(self):
        perfil = self.dono.perfil_solicitante
        perfil.cpf_pix = "1" * 18
        perfil.clean_fields()
        perfil.cpf_pix = "1" * 19
        with self.assertRaises(ValidationError):
            perfil.clean_fields()

    def test_nenhum_caminho_guarda_caractere_nulo(self):
        sol = self.solicitacao()
        sol.transf_cpf = "1\x002"
        for gravar in (sol.save, lambda: S.objects.filter(pk=sol.pk).update(pix_cpf="1\x002"),
                       lambda: S.objects.bulk_update([sol], ["transf_cpf"])):
            with self.assertRaisesMessage(ValueError, "caractere nulo"):
                gravar()

    def test_dado_antigo_com_caractere_nulo_abre_sem_ele(self):
        """O SQLite aceitava o nulo em texto aberto: o pedido precisa seguir."""
        sol = self.solicitacao()
        with connection.cursor() as cursor:
            cursor.execute(f"UPDATE {S._meta.db_table} SET pix_chave = %s WHERE id = %s", [protecao.cifrar("a\x00b"), sol.pk])
        sol = S.objects.get(pk=sol.pk)
        sol.save()
        self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "ab")

    def test_busca_pelo_campo_da_erro(self):
        self.assertEqual(S.objects.filter(pix_chave__isnull=True).count(), 0)
        for busca in ({"pix_chave": "x"}, {"pix_chave__icontains": "x"}, {"pix_chave__in": ["x"]},
                      {"user__perfil_solicitante__cpf_pix": "x"}):
            with self.subTest(busca), self.assertRaises(FieldError):
                S.objects.filter(**busca).count()

    def test_chave_errada_da_erro_sem_mostrar_o_dado(self):
        sol = self.solicitacao()
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]):
            with self.assertRaises(protecao.ChaveErrada) as erro:
                S.objects.get(pk=sol.pk)
        self.assertNotIn(protecao.PREFIXO, str(erro.exception))


class TrocarChaveTest(BaseReembolso):
    def trocar(self, *chaves):
        saida = StringIO()
        with tempfile.TemporaryDirectory() as vazia:  # a pasta dos testes tem arquivos de outros
            with override_settings(DADOS_CHAVES_SECRETAS=list(chaves), MEDIA_ROOT=vazia):
                call_command("trocar_chave", stdout=saida)
        return saida.getvalue()

    def test_troca_tudo_e_a_antiga_pode_sair(self):
        sol = self.solicitacao()
        saida = self.trocar(NOVA, ANTIGA)
        self.assertIn("Solicitações de reembolso: 1", saida)
        self.assertIn("Perfis dos solicitantes: 5", saida)
        self.assertNotIn("PIX-SECRETA", saida)
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]):
            self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "PIX-SECRETA")
            self.assertEqual(PerfilSolicitante.objects.get(user=self.dono).cpf_pix, "000")

    def test_definir_a_chave_depois_de_ja_ter_dados(self):
        """O banco foi usado com a chave de reserva: sem ela na lista, erro claro; com ela, abre."""
        sol = self.solicitacao()
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]), self.assertRaisesMessage(
            protecao.ChaveErrada, "Confira DADOS_CHAVE"
        ):
            S.objects.get(pk=sol.pk)
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA, ANTIGA]):
            self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "PIX-SECRETA")

    def test_trocar_a_chave_nao_invalida_a_assinatura(self):
        sol = self.solicitacao()
        antes = assinaturas.retrato(sol)
        self.assertIn("PIX-SECRETA", antes[0])
        self.trocar(NOVA, ANTIGA)
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]):
            self.assertEqual(assinaturas.retrato(sol), antes)

    def test_sem_a_antiga_nada_muda(self):
        # O primeiro lote abre com a chave nova e o segundo não: a troca inteira volta atrás.
        sol = self.solicitacao()
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]):
            for campo in protecao.CAMPOS["PerfilSolicitante"]:
                PerfilSolicitante.objects.update(**{campo: "x"})
        antes = gravado(PerfilSolicitante, "cpf_pix", self.dono.perfil_solicitante.pk)
        with self.assertRaisesMessage(CommandError, "Nada foi mudado") as erro:
            self.trocar(NOVA)
        self.assertIn(f"SolicitacaoReembolso nº {sol.pk}, campo pix_chave", str(erro.exception))
        self.assertEqual(gravado(PerfilSolicitante, "cpf_pix", self.dono.perfil_solicitante.pk), antes)
        self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "PIX-SECRETA")


    def test_lista_invertida_diz_qual_chave_nao_pode_sair(self):
        self.solicitacao()
        saida = self.trocar(ANTIGA, NOVA)  # a nova deveria vir na frente
        self.assertNotIn("antiga", saida)
        self.assertIn("só a PRIMEIRA chave de DADOS_CHAVE abre estes dados e arquivos: não tire", saida)

    def test_banco_ocupado_diz_que_nada_mudou(self):
        with patch.object(protecao, "regravar", side_effect=OperationalError("database is locked")):
            with self.assertRaisesMessage(CommandError, "(database is locked). Nada foi mudado."):
                self.trocar(NOVA, ANTIGA)

    def test_cifra_o_que_a_versao_anterior_gravou_aberto(self):
        """Ela ainda atende enquanto a migração roda."""
        sol = self.solicitacao()
        for texto in ("aberta", "c1:loja"):
            with self.subTest(texto):
                with connection.cursor() as cursor:
                    cursor.execute(f"UPDATE {S._meta.db_table} SET pix_chave = %s WHERE id = %s", [texto, sol.pk])
                self.trocar(ANTIGA)
                self.assertTrue(gravado(S, "pix_chave", sol.pk).startswith("c1:gAAAA"))
                sol.refresh_from_db()
                self.assertEqual(sol.pix_chave, texto)

    def test_dado_danificado_avisa_e_nao_e_cifrado_de_novo(self):
        sol = self.solicitacao()
        inteiro = gravado(S, "pix_chave", sol.pk)
        for estragado in (inteiro[:60], inteiro[:50] + " " + inteiro[50:], inteiro + "\n"):
            with self.subTest(estragado):
                with connection.cursor() as cursor:
                    cursor.execute(f"UPDATE {S._meta.db_table} SET pix_chave = %s WHERE id = %s", [estragado, sol.pk])
                with self.assertRaisesMessage(protecao.ChaveErrada, "danificado"):
                    S.objects.get(pk=sol.pk)
                with self.assertRaisesMessage(CommandError, f"nº {sol.pk}, campo pix_chave") as erro:
                    self.trocar(NOVA, ANTIGA)
                self.assertIn("Nada foi mudado", str(erro.exception))
                self.assertEqual(gravado(S, "pix_chave", sol.pk), estragado)

    @override_settings(TEM_DADOS_CHAVE=False)
    def test_sem_dados_chave_nao_ha_o_que_trocar(self):
        with self.assertRaisesMessage(CommandError, "quem abre os dados é DJANGO_SECRET_KEY"):
            self.trocar(ANTIGA)


@skipUnlessDBFeature("has_select_for_update")
class TrocaAoMesmoTempoTest(TransactionTestCase):
    """Duas conexões de verdade."""

    pessoa, solicitacao = BaseReembolso.pessoa, BaseReembolso.solicitacao

    def test_o_que_a_pessoa_salva_durante_a_troca_fica(self):
        self.dono, self.chefe = self.pessoa("dono"), self.pessoa("chefe")
        sol = self.solicitacao()
        cifrar, principal = protecao.cifrar, threading.current_thread()

        def salvar():
            try:
                S.objects.filter(pk=sol.pk).update(pix_chave="nova")
            finally:
                connections.close_all()

        linha = threading.Thread(target=salvar)

        def no_meio(texto):
            # A troca já leu o pedido e ainda não gravou.
            if threading.current_thread() is principal and protecao.decifrar(cifrar(texto)) == "PIX-SECRETA":
                linha.start()
                linha.join(1)
            return cifrar(texto)

        with tempfile.TemporaryDirectory() as vazia, patch.object(protecao, "cifrar", no_meio), \
                override_settings(TEM_DADOS_CHAVE=True, MEDIA_ROOT=vazia):
            call_command("trocar_chave", stdout=StringIO())
        linha.join(20)
        self.assertEqual(S.objects.get(pk=sol.pk).pix_chave, "nova")


class MigracaoTest(TransactionTestCase):
    """Dados antigos em texto puro: ida, repetição e volta."""

    def migrar(self, *alvos):
        executor = MigrationExecutor(connection)
        executor.migrate(list(alvos) or executor.loader.graph.leaf_nodes())
        return MigrationExecutor(connection).loader.project_state(list(alvos)).apps if alvos else None

    def setUp(self):
        self.addCleanup(self.migrar)

    def test_ida_e_volta(self):
        antigo = self.migrar(("intra", "0034_pedido_exclusao"))
        user = antigo.get_model("auth", "User").objects.create(username="antiga")
        perfil = antigo.get_model("intra", "PerfilSolicitante").objects.create(
            user=user, chave_pix="ação@example.test", cpf_pix="", cnpj="11.222.333/0001-81"
        )
        Pedido = antigo.get_model("intra", "SolicitacaoReembolso")
        with patch.object(protecao, "LOTE", 2):
            pedidos = [
                Pedido.objects.create(user=user, cod_despesa="1", pix_chave=f"chave {n}", pix_cpf=None)
                for n in range(5)
            ]
            novo = self.migrar(("intra", "0036_cifrar_dados_antigos"))
            Pedido = novo.get_model("intra", "SolicitacaoReembolso")
            for n, pedido in enumerate(pedidos):
                self.assertTrue(gravado(S, "pix_chave", pedido.pk).startswith("c1:"))
                self.assertIsNone(gravado(S, "pix_cpf", pedido.pk))
                lido = Pedido.objects.get(pk=pedido.pk)
                self.assertEqual((lido.pix_chave, lido.criado_em), (f"chave {n}", pedido.criado_em))
            self.assertTrue(gravado(PerfilSolicitante, "chave_pix", perfil.pk).startswith("c1:"))
            self.assertEqual(gravado(PerfilSolicitante, "cpf_pix", perfil.pk), "")
            self.assertEqual(gravado(PerfilSolicitante, "cnpj", perfil.pk), "11.222.333/0001-81")

            self.migrar(("intra", "0034_pedido_exclusao"))
        self.assertEqual(
            [gravado(S, "pix_chave", p.pk) for p in pedidos], [f"chave {n}" for n in range(5)]
        )
        self.assertEqual(gravado(PerfilSolicitante, "chave_pix", perfil.pk), "ação@example.test")


    def pedidos_antigos(self, *chaves):
        antigo = self.migrar(("intra", "0034_pedido_exclusao"))
        user = antigo.get_model("auth", "User").objects.create(username="antiga")
        Pedido = antigo.get_model("intra", "SolicitacaoReembolso")
        return [Pedido.objects.create(user=user, cod_despesa="1", pix_chave=c).pk for c in chaves]

    def lidas(self, pks):
        return [S.objects.values_list("pix_chave", flat=True).get(pk=pk) for pk in pks]

    def test_nao_cifra_duas_vezes_nem_se_engana_com_o_prefixo(self):
        pks = self.pedidos_antigos("antiga", "c1:minha chave", "nova")
        self.migrar(("intra", "0035_protecao_dados"))
        S.objects.filter(pk=pks[2]).update(pix_chave="nova")  # gravada pelo sistema novo
        cifrada = gravado(S, "pix_chave", pks[2])
        self.migrar(("intra", "0036_cifrar_dados_antigos"))
        self.assertEqual(self.lidas(pks), ["antiga", "c1:minha chave", "nova"])
        self.assertEqual(gravado(S, "pix_chave", pks[2]), cifrada)
        self.assertTrue(gravado(S, "pix_chave", pks[1]).startswith("c1:gAAAA"))

    def test_parada_no_meio_nao_deixa_pela_metade(self):
        pks = self.pedidos_antigos("a", "b", "c")
        certa, chamadas = protecao.cifrar, []

        def cai_na_terceira(texto):
            chamadas.append(texto)
            if len(chamadas) == 3:
                raise RuntimeError("servidor caiu")
            return certa(texto)

        with patch.object(protecao, "LOTE", 1), patch.object(protecao, "cifrar", cai_na_terceira):
            with self.assertRaisesMessage(RuntimeError, "servidor caiu"):
                self.migrar(("intra", "0036_cifrar_dados_antigos"))
        self.assertEqual([gravado(S, "pix_chave", pk) for pk in pks], ["a", "b", "c"])
        self.migrar(("intra", "0036_cifrar_dados_antigos"))
        self.assertEqual(self.lidas(pks), ["a", "b", "c"])

    @skipUnlessDBFeature("has_select_for_update")
    def test_volta_interrompida_por_uma_gravacao_termina_como_o_manual_ensina(self):
        pks = self.pedidos_antigos("a", "b")
        self.migrar(("intra", "0036_cifrar_dados_antigos"))
        self.migrar(("intra", "0035_protecao_dados"))
        S.objects.filter(pk=pks[0]).update(pix_cpf="52998224725")  # alguém salvou no meio da volta
        for _ in range(2):  # repetir não resolve
            with self.assertRaisesMessage(DataError, "18"):
                self.migrar(("intra", "0034_pedido_exclusao"))
        self.migrar(("intra", "0036_cifrar_dados_antigos"))
        self.migrar(("intra", "0034_pedido_exclusao"))
        self.assertEqual([gravado(S, "pix_chave", pk) for pk in pks], ["a", "b"])
        self.assertEqual(gravado(S, "pix_cpf", pks[0]), "52998224725")

    def test_chave_comprida_da_carteira_continua_inteira_na_ida_e_na_volta(self):
        antes, depois = ("intra", "0057_nota_em_nome_de"), ("intra", "0058_chave_da_carteira")
        antigo = self.migrar(antes)
        user = antigo.get_model("auth", "User").objects.create(username="antiga")
        perfil = antigo.get_model("intra", "PerfilSolicitante").objects.create(user=user, conta_numero="1" * 30)
        sol = antigo.get_model("intra", "SolicitacaoReembolso").objects.create(user=user, cod_despesa="1", transf_conta_numero="2" * 30)
        onde = (("PerfilSolicitante", "conta_numero", perfil.pk), ("SolicitacaoReembolso", "transf_conta_numero", sol.pk))

        def lidos(estado):
            return [estado.get_model("intra", m).objects.values_list(campo, flat=True).get(pk=pk) for m, campo, pk in onde]

        novo = self.migrar(depois)
        self.assertEqual(lidos(novo), ["1" * 30, "2" * 30])
        for modelo, campo, pk in onde:
            self.assertEqual(novo.get_model("intra", modelo)._meta.get_field(campo).max_length, 100)
            novo.get_model("intra", modelo).objects.filter(pk=pk).update(**{campo: "x" * 100})
        for alvo in (antes, depois):
            self.assertEqual(lidos(self.migrar(alvo)), ["x" * 100] * 2)

    @skipUnlessDBFeature("has_select_for_update")
    def test_volta_a_versao_sem_cifra_pede_chaves_de_ate_30_letras(self):
        user = User.objects.create(username="antiga")
        pk = S.objects.create(user=user, cod_despesa="1", transf_conta_numero="x" * 31).pk
        with self.assertRaisesMessage(DataError, "30"):
            self.migrar(("intra", "0034_pedido_exclusao"))
        self.migrar()
        self.assertEqual(S.objects.get(pk=pk).transf_conta_numero, "x" * 31)
        S.objects.filter(pk=pk).update(transf_conta_numero="x" * 30)
        self.migrar(("intra", "0034_pedido_exclusao"))
        self.assertEqual(gravado(S, "transf_conta_numero", pk), "x" * 30)

    def test_pedido_antigo_fica_so_com_a_forma_de_pagamento_escolhida(self):
        antigo = self.migrar(("intra", "0042_aviso_do_novo_gestor"))
        user = antigo.get_model("auth", "User").objects.create(username="antiga")
        campos = ("pix_chave", "pix_banco", "pix_cpf", "transf_banco", "transf_agencia", "transf_conta_tipo",
                  "transf_conta_numero", "transf_cpf")
        cheio = dict(zip(campos, ("chave", "BancoP", "1", "BancoT", "2", "CORRENTE", "3", "4")))
        Pedido = antigo.get_model("intra", "SolicitacaoReembolso")
        criar = lambda **c: Pedido.objects.create(user=user, cod_despesa="1", **{**cheio, **c}).pk
        pix, banco, carteira, sem_forma = (
            criar(forma_pagamento="PIX"), criar(forma_pagamento="TRANSFERENCIA"),
            criar(forma_pagamento="TRANSFERENCIA", transf_banco="Carteira Digital"), criar(forma_pagamento=None),
        )
        novo = self.migrar(("intra", "0043_uma_forma_de_pagamento")).get_model("intra", "SolicitacaoReembolso")
        ficou = {pk: {c for c in campos if getattr(novo.objects.get(pk=pk), c)} for pk in (pix, banco, carteira, sem_forma)}
        self.assertEqual(ficou, {
            pix: set(campos[:3]), banco: set(campos[3:]),
            carteira: {"transf_banco", "transf_conta_numero", "transf_cpf"}, sem_forma: set(campos),
        })
        self.assertEqual(novo.objects.get(pk=pix).pix_chave, "chave")

    def test_volta_com_a_chave_errada_nao_muda_nada(self):
        pks = self.pedidos_antigos("a", "b")
        self.migrar(("intra", "0036_cifrar_dados_antigos"))
        antes = [gravado(S, "pix_chave", pk) for pk in pks]
        with override_settings(DADOS_CHAVES_SECRETAS=[NOVA]), self.assertRaises(protecao.ChaveErrada):
            self.migrar(("intra", "0035_protecao_dados"))
        self.assertEqual([gravado(S, "pix_chave", pk) for pk in pks], antes)


class ChaveNoAmbienteTest(SimpleTestCase):
    PUBLICADO = {
        "DJANGO_SECRET_KEY": "x" * 40, "DATABASE_URL": "sqlite:///x.sqlite3", "ARQUIVOS_PASTA": os.path.abspath(os.sep + "arquivos"),
    }

    def ler(self, mostrar="len(s.DADOS_CHAVES_SECRETAS)", **ambiente):
        limpo = {c: v for c, v in os.environ.items() if not c.startswith(("DADOS_", "DJANGO_", "DEMO", "DATABASE_"))}
        return subprocess.run(
            [sys.executable, "-c", f"from base import settings as s; print({mostrar})"],
            env={**limpo, **ambiente},
            cwd=settings.BASE_DIR, capture_output=True, text=True,
        )

    def test_chave_da_copia_nao_pode_ser_a_que_esta_no_codigo(self):
        ambiente = {"DJANGO_DEBUG": "True", "DJANGO_SECRET_KEY": "s" * 50}
        for chave, sai in ((settings.SECRET_KEY_DE_TESTE, "da chave de teste"), ("c" * 32, "")):
            self.assertIn(sai, self.ler(**ambiente, COPIA_CHAVE=chave).stderr)
            self.assertEqual(bool(self.ler(**ambiente, COPIA_CHAVE=chave).stderr), bool(sai))

    def test_prazo_de_guarda_e_de_pelo_menos_um_ano(self):
        local = {"DJANGO_DEBUG": "True", "mostrar": "s.PRAZO_GUARDA_ANOS"}
        for prazo, anos in (("", "5"), (" 7 ", "7"), ("1", "1")):
            with self.subTest(prazo):
                self.assertEqual(self.ler(**local, PRAZO_GUARDA_ANOS=prazo).stdout.strip(), anos)
        for prazo in ("0", "-1", "00", "0.5", "cinco", "5000"):
            with self.subTest(prazo):
                self.assertIn("PRAZO_GUARDA_ANOS precisa ser", self.ler(**local, PRAZO_GUARDA_ANOS=prazo).stderr)

    def test_teto_de_contas_novas_e_de_pelo_menos_uma(self):
        local = {"DJANGO_DEBUG": "True", "mostrar": "s.CADASTROS_POR_HORA"}
        for teto, vale in (("", "100"), ("1", "1")):
            self.assertEqual(self.ler(**local, CADASTROS_POR_HORA=teto).stdout.strip(), vale)
        for teto in ("0", "-1", "dez", "100000"):
            with self.subTest(teto):
                self.assertIn("CADASTROS_POR_HORA precisa ser", self.ler(**local, CADASTROS_POR_HORA=teto).stderr)

    def test_conexao_segura_obrigatoria_quando_publicado(self):
        real = {**self.PUBLICADO, "DJANGO_DEBUG": "False", "DADOS_CHAVE": "a" * 40, "ATRAS_DE_PROXY": "",
                "RENDER_EXTERNAL_HOSTNAME": "", "HSTS_SEGUNDOS": "", "mostrar": "s.SECURE_HSTS_SECONDS"}
        for valor, vale in (("", "2592000"), ("60", "60"), ("0", "0")):
            self.assertEqual(self.ler(**{**real, "HSTS_SEGUNDOS": valor}).stdout.strip(), vale)
        self.assertIn("HSTS_SEGUNDOS precisa ser", self.ler(**{**real, "HSTS_SEGUNDOS": "-1"}).stderr)
        real["mostrar"] = "getattr(s, 'SECURE_PROXY_SSL_HEADER', None)"
        self.assertEqual(self.ler(**real).stdout.strip(), "None")  # sem servidor à frente, quem acessa escreveria
        for texto in ("False", " false ", ""):
            self.assertEqual(self.ler(**{**real, "ATRAS_DE_PROXY": texto}).stdout.strip(), "None")
        self.assertIn("ATRAS_DE_PROXY precisa ser", self.ler(**{**real, "ATRAS_DE_PROXY": "sim"}).stderr)
        for ambiente in ({"ATRAS_DE_PROXY": "True"}, {"ATRAS_DE_PROXY": "True "}, {"RENDER_EXTERNAL_HOSTNAME": "sistema.example"}):
            self.assertIn("HTTP_X_FORWARDED_PROTO", self.ler(**{**real, **ambiente}).stdout)

    def test_producao_exige_chave_longa(self):
        real = {**self.PUBLICADO, "DJANGO_DEBUG": "False"}
        for chave in ("", " , ", "curta"):
            with self.subTest(chave):
                resposta = self.ler(**real, DADOS_CHAVE=chave)
                self.assertNotEqual(resposta.returncode, 0)
                self.assertIn("DADOS_CHAVE", resposta.stderr)
        self.assertEqual(self.ler(**real, DADOS_CHAVE=f"{'a' * 40}, {'b' * 40}").stdout.strip(), "2")
        self.assertEqual(self.ler(**real, DEMO="True").stdout.strip(), "1")

    def test_producao_recusa_a_chave_que_esta_no_codigo(self):
        real = self.PUBLICADO
        publica = settings.SECRET_KEY_DE_TESTE
        self.assertIn("Defina DADOS_CHAVE", self.ler(**real, DADOS_CHAVE=publica).stderr)
        # No fim da lista ela só abre o que foi gravado antes, para a troca. No computador, vale a lista toda.
        self.assertEqual(self.ler(**real, DADOS_CHAVE=f"{'a' * 40},{publica}").stdout.strip(), "2")
        self.assertEqual(self.ler(**real, DADOS_CHAVE=f"{'a' * 40},curta e antiga").stdout.strip(), "2")
        local = {"DJANGO_DEBUG": "True", "DADOS_CHAVE": f"{publica},{'a' * 40}"}
        self.assertEqual(self.ler(**local).stdout.strip(), "2")

    def test_chave_padrao_so_vale_num_banco_desta_maquina(self):
        longe, perto = "postgres://u@banco.example/r", "postgres://u@127.0.0.1/r"
        recusa = (
            {},  # servidor sem nenhuma variável
            {"DEMO": "True"},
            {"DJANGO_DEBUG": "sim"},
            {"DJANGO_DEBUG": "True", "DATABASE_URL": longe},
            {"DJANGO_SECRET_KEY": "x" * 40, "DEMO": "True", "DATABASE_URL": longe},
            {"DJANGO_DEBUG": "True", "DATABASE_URL": "postgres:///r?host=/nuvem/banco"},
            {"DJANGO_DEBUG": "True", "DATABASE_URL": f"{perto}?hostaddr=203.0.113.9"},
            {"DJANGO_DEBUG": "True", "DATABASE_URL": f"{perto}?%68ostaddr=203.0.113.9"},
        )
        for ambiente in recusa:
            with self.subTest(ambiente):
                resposta = self.ler(**ambiente)
                self.assertNotEqual(resposta.returncode, 0)
                self.assertIn("ImproperlyConfigured", resposta.stderr)
        for ambiente in ({}, {"DATABASE_URL": perto}, {"DATABASE_URL": f"{perto}?application_name=hosting"},
                         {"DATABASE_URL": "sqlite:///x.sqlite3"}):
            with self.subTest(ambiente):
                self.assertEqual(self.ler(DJANGO_DEBUG="True", **ambiente).stdout.strip(), "1")


class TamanhoNoCadastroTest(BaseReembolso):
    def test_chave_da_carteira_digital_grande_demais(self):
        """Vai para `conta_numero`; antes o PostgreSQL barrava, agora quem confere é o formulário."""
        dados = {
            "forma_pagamento": "TRANSFERENCIA", "banco_transf_select": "Carteira Digital", "banco": "Carteira Digital",
            "cpf_transferencia": "529.982.247-25", "conta_numero": "1", "agencia": "1", "conta_tipo": "CORRENTE",
            "editar_pagamento": "1",
        }
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        self.entrar(self.financeiro)
        r = self.client.post(url, {**dados, "carteira_digital": "x" * 101})
        self.assertContains(r, "Chave da carteira digital: use até 100 caracteres.")
        r = self.client.post(url, {**dados, "carteira_digital": "x" * 100})
        self.assertEqual(r.status_code, 302, r.context and r.context["form"].errors)
        self.assertEqual(PerfilSolicitante.objects.get(user=self.dono).conta_numero, "x" * 100)


class RegistroTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.sol = self.solicitacao()

    def registros(self):
        return list(C.objects.order_by("pk").values_list("quem", "pessoa", "onde", "pedido"))

    def test_cada_lugar_que_mostra_registra(self):
        admin = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        perfil, sol = self.dono.perfil_solicitante, self.sol
        casos = [
            (self.chefe, f"/reembolso/{sol.pk}/pdf/", C.PDF, sol.pk),
            (self.chefe, reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk]), C.DETALHE, sol.pk),
            (self.financeiro, reverse("intra:reembolso_admin_editar", args=[sol.pk]), C.EDICAO, sol.pk),
            (self.financeiro, reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]), C.CADASTRO, None),
            (admin, reverse("admin:intra_perfilsolicitante_change", args=[perfil.pk]), C.PAINEL, None),
            (admin, reverse("admin:intra_solicitacaoreembolso_change", args=[sol.pk]), C.PAINEL, sol.pk),
        ]
        for quem, url, onde, pedido in casos:
            with self.subTest(url):
                C.objects.all().delete()
                self.entrar(quem)
                for _ in range(2):  # repetir em seguida não repete o registro
                    self.assertEqual(self.client.get(url).status_code, 200)
                self.assertEqual(self.registros(), [(quem.pk, self.dono.pk, onde, pedido)])

    def test_copia_pelo_financeiro_registra_e_a_propria_nao(self):
        self.entrar(self.dono).post(reverse("intra:meus_dados_baixar"))
        self.assertEqual(self.registros(), [])
        self.entrar(self.financeiro).post(
            reverse("intra:cadastro_dados", args=[self.dono.pk]), {"acao": "baixar"}
        )
        self.assertEqual(self.registros(), [(self.financeiro.pk, self.dono.pk, C.COPIA, None)])

    def test_documento_no_docusign_registra_so_quem_abriu(self):
        S.objects.filter(pk=self.sol.pk).update(envelope_id_docusign="env-1", pago=True)
        url, abrir = reverse("intra:reembolso_assinar", args=[self.sol.pk]), "intra.views.pagamento.criar_url_assinatura"
        with patch(abrir, side_effect=RuntimeError("Você não assina este documento.")):
            self.entrar(self.colega).get(url)
        self.assertEqual(self.registros(), [])
        with patch(abrir, return_value="https://docusign.invalid/x"):
            self.entrar(self.chefe).get(url)
        self.assertEqual(self.registros(), [(self.chefe.pk, self.dono.pk, C.PDF, self.sol.pk)])

    def test_formulario_recusado_tambem_mostra_os_dados(self):
        self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_editar", args=[self.sol.pk]), {"versao": situacao.versao(self.sol.pk)})
        self.assertEqual(self.registros(), [(self.financeiro.pk, self.dono.pk, C.EDICAO, self.sol.pk)])

    def test_painel_registra_a_dona_gravada_e_nao_a_digitada(self):
        self.entrar(User.objects.create_superuser("raiz", "raiz@example.test", SENHA))
        self.client.post(
            reverse("admin:intra_solicitacaoreembolso_change", args=[self.sol.pk]),
            {"user": self.colega.pk, "pix_chave": ""},
        )
        self.assertEqual([r[1] for r in self.registros()], [self.dono.pk])

    def test_sem_permissao_sem_dados_ou_proprio_nao_registra(self):
        pdf, detalhe = f"/reembolso/{self.sol.pk}/pdf/", reverse(
            "intra:reembolso_detalhe_gestor_json", args=[self.sol.pk]
        )
        for quem, status in ((self.colega, 403), (self.outro_gestor, 403), (self.dono, 200)):
            self.entrar(quem)
            for url in (pdf, detalhe):
                self.assertEqual(self.client.get(url).status_code, status)
        PerfilSolicitante.objects.filter(user=self.colega).update(chave_pix="", cpf_pix="")
        self.entrar(self.financeiro).get(reverse("intra:gestao_cadastro_editar", args=[self.colega.pk]))
        self.assertEqual(self.registros(), [])

    def test_depois_de_dez_minutos_registra_de_novo(self):
        consultas.registrar(self.chefe, self.dono, C.PDF, 1)
        consultas.registrar(self.chefe, self.dono, C.PDF, 2)
        self.assertEqual(C.objects.count(), 2)
        C.objects.update(criado_em=timezone.now() - timedelta(minutes=11))
        consultas.registrar(self.chefe, self.dono, C.PDF, 1)
        self.assertEqual(C.objects.count(), 3)

    def test_sem_registro_os_dados_nao_saem(self):
        self.client.raise_request_exception = False
        urls = [
            f"/reembolso/{self.sol.pk}/pdf/",
            reverse("intra:reembolso_detalhe_gestor_json", args=[self.sol.pk]),
            reverse("intra:reembolso_admin_editar", args=[self.sol.pk]),
            reverse("intra:gestao_cadastro_editar", args=[self.dono.pk]),
        ]
        self.entrar(self.financeiro)
        with patch.object(C.objects, "create", side_effect=RuntimeError("banco fora")):
            for url in urls:
                with self.subTest(url):
                    resposta = self.client.get(url)
                    self.assertEqual(resposta.status_code, 500)
                    self.assertNotIn(b"PIX-SECRETA", resposta.content)

    def test_financeiro_ve_quem_consultou(self):
        consultas.registrar(self.chefe, self.dono, C.PDF, self.sol.pk)
        excluida = self.pessoa("passageira")
        consultas.registrar(excluida, self.dono, C.DETALHE, self.sol.pk)
        excluida.delete()
        resposta = self.entrar(self.financeiro).get(
            reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        )
        for texto in ("Quem consultou", "Chefe", "PDF do pedido", "Conta excluída", f"#{self.sol.pk}"):
            self.assertContains(resposta, texto)
        self.assertEqual(len(resposta.context["consultas"]), 3)

    def test_painel_nao_muda_nem_apaga_o_registro(self):
        consultas.registrar(self.chefe, self.dono, C.PDF, 1)
        self.entrar(User.objects.create_superuser("raiz", "raiz@example.test", SENHA))
        url = reverse("admin:intra_consultadados_changelist")
        self.assertContains(self.client.get(url), "PDF do pedido</td>")
        registro = C.objects.get()
        self.assertEqual(self.client.get(reverse("admin:intra_consultadados_add")).status_code, 403)
        for acao in ("change", "delete"):
            url = reverse(f"admin:intra_consultadados_{acao}", args=[registro.pk])
            self.assertEqual(self.client.post(url, {"post": "yes"}).status_code, 403)
        self.assertTrue(C.objects.filter(pk=registro.pk).exists())

    @override_settings(PRAZO_GUARDA_ANOS=5)
    def test_registro_vencido_sai_na_limpeza(self):
        consultas.registrar(self.chefe, self.dono, C.PDF, 1)
        consultas.registrar(self.chefe, self.dono, C.PDF, 2)
        C.objects.filter(pedido=1).update(criado_em=timezone.now() - timedelta(days=365 * 5 + 10))
        saida = StringIO()
        call_command("limpar_dados", stdout=saida)
        self.assertEqual(C.objects.count(), 2)
        call_command("limpar_dados", "--confirmar", stdout=saida)
        self.assertEqual(saida.getvalue().count("1 registro(s) de consulta"), 2)
        self.assertEqual(list(C.objects.values_list("pedido", flat=True)), [2])

    def test_excluir_a_pessoa_leva_o_registro_junto(self):
        consultas.registrar(self.financeiro, self.colega, C.CADASTRO)
        privacidade.excluir(self.colega, self.financeiro)
        self.assertEqual(self.registros(), [])

    def test_excluir_quem_tem_pedido_pago_mantem_o_registro_ate_o_prazo(self):
        S.objects.filter(pk=self.sol.pk).update(pago=True, concluido=True, concluido_em=timezone.now())
        consultas.registrar(self.chefe, self.dono, C.PDF, self.sol.pk)
        privacidade.excluir(self.dono, self.financeiro)
        self.assertEqual(self.registros(), [(self.chefe.pk, self.dono.pk, C.PDF, self.sol.pk)])

    def test_aviso_diz_a_verdade_sobre_quem_so_aprovou_pedido_de_colega(self):
        """A gestora excluída não tem pedidos, mas aprovou um: a conta e o registro ficam."""
        S.objects.filter(pk=self.sol.pk).update(
            pago=True, concluido=True, concluido_em=timezone.now(), aprovado_por_gestor=self.chefe
        )
        consultas.registrar(self.financeiro, self.chefe, C.CADASTRO)
        privacidade.excluir(self.chefe, self.financeiro)
        self.assertEqual(self.registros(), [(self.financeiro.pk, self.chefe.pk, C.CADASTRO, None)])
        aviso = self.client.get("/privacidade/").content.decode()
        self.assertNotIn("Se a conta não tiver pedidos pagos", aviso)
        self.assertIn("nem pedido de colega em que ela tenha participado", aviso)

    def test_limpeza_conta_o_registro_que_sai_com_a_conta(self):
        """Pedido vencido, registro de hoje: a conta excluída perde o último pedido e leva o registro."""
        S.objects.filter(pk=self.sol.pk).update(
            pago=True, concluido=True, concluido_em=timezone.now() - timedelta(days=2200)
        )
        consultas.registrar(self.chefe, self.dono, C.PDF, self.sol.pk)
        consultas.registrar(self.financeiro, self.dono, C.CADASTRO)
        consultas.registrar(self.financeiro, self.colega, C.CADASTRO)  # continua
        C.objects.filter(quem=self.chefe).update(criado_em=timezone.now() - timedelta(days=2200))
        privacidade.excluir(self.dono, self.financeiro)
        frases = []
        for opcoes in ([], ["--confirmar"]):
            saida = StringIO()
            call_command("limpar_dados", *opcoes, stdout=saida)
            frases.append(saida.getvalue().splitlines()[1].split(": ", 1)[1])
        self.assertEqual(frases[0], frases[1])
        self.assertIn("1 pedido(s)", frases[0])
        self.assertIn("1 nome(s) sem uso, 2 registro(s) de consulta", frases[0])
        self.assertEqual([r[1] for r in self.registros()], [self.colega.pk])

    def test_painel_apaga_a_pessoa_mas_nunca_so_o_registro(self):
        self.entrar(User.objects.create_superuser("raiz", "raiz@example.test", SENHA))
        consultas.registrar(self.financeiro, self.colega, C.CADASTRO)
        registro = C.objects.get()
        apagar = reverse("admin:intra_consultadados_delete", args=[registro.pk])
        self.assertEqual(self.client.post(apagar, {"post": "yes"}).status_code, 403)
        self.assertTrue(C.objects.exists())
        self.client.post(reverse("admin:auth_user_delete", args=[self.colega.pk]), {"post": "yes"})
        self.assertFalse(User.objects.filter(pk=self.colega.pk).exists())
        self.assertFalse(C.objects.exists())

    def test_financeiro_alcanca_o_registro_inteiro(self):
        for n in range(25):
            C.objects.create(quem=self.chefe, pessoa=self.dono, onde=C.PDF, pedido=1000 + n)
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        poucas, todas = (self.entrar(self.financeiro).get(url + q) for q in ("", "?consultas=todas"))
        self.assertEqual(len(poucas.context["consultas"]), 20)
        self.assertContains(poucas, "Ver todas (26)")  # a própria abertura também conta
        self.assertEqual(len(todas.context["consultas"]), 26)
        self.assertNotContains(todas, "Ver todas")

    def test_pdf_guardado_e_pdf_do_docusign_registram(self):
        url = f"/reembolso/{self.sol.pk}/pdf/"
        self.sol.pago = True
        self.sol.save()
        assinaturas.preparar(self.sol)
        with patch("intra.views.consulta.gerar_pdf", side_effect=AssertionError("não é o guardado")):
            self.assertEqual(self.entrar(self.chefe).get(url).status_code, 200)
        self.assertEqual(self.registros(), [(self.chefe.pk, self.dono.pk, C.PDF, self.sol.pk)])
        C.objects.all().delete()
        S.objects.filter(pk=self.sol.pk).update(envelope_id_docusign="env-1")
        with patch("intra.views.consulta.baixar_pdf_assinado", return_value=b"%PDF-1.4"):
            self.assertEqual(self.client.get(url).content, b"%PDF-1.4")
        self.assertEqual(self.registros(), [(self.chefe.pk, self.dono.pk, C.PDF, self.sol.pk)])

    def test_nome_do_pdf_tem_o_dia_de_brasilia(self):
        url = f"/reembolso/{self.sol.pk}/pdf/"
        self.entrar(self.dono)
        for hora in ((20, 50), (21, 10)):
            with self.subTest(hora):
                S.objects.filter(pk=self.sol.pk).update(
                    criado_em=timezone.make_aware(datetime(2027, 1, 1, *hora)), envelope_id_docusign=""
                )
                self.assertIn(f'"reembolso_{self.sol.pk}_20270101.pdf"', self.client.get(url)["Content-Disposition"])
                S.objects.filter(pk=self.sol.pk).update(envelope_id_docusign="env-1", status_docusign="completed")
                with patch("intra.views.consulta.baixar_pdf_assinado", return_value=b"%PDF-1.4"):
                    nome = self.client.get(url)["Content-Disposition"]
                self.assertIn(f'"reembolso_{self.sol.pk}_20270101_assinado.pdf"', nome)

    def test_dados_que_vem_so_do_cadastro_tambem_registram(self):
        S.objects.filter(pk=self.sol.pk).update(pix_chave=None)
        self.entrar(self.chefe).get(reverse("intra:reembolso_detalhe_gestor_json", args=[self.sol.pk]))
        self.assertEqual(self.registros(), [(self.chefe.pk, self.dono.pk, C.DETALHE, self.sol.pk)])

    def test_cadastro_recusado_registra_o_que_estava_gravado(self):
        url = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        r = self.entrar(self.financeiro).post(url, {"editar_pagamento": "1", "cpf_pix": "x" * 19})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["form"].errors)
        self.assertEqual(self.registros(), [(self.financeiro.pk, self.dono.pk, C.CADASTRO, None)])
