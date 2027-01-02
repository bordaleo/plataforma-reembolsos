"""Cópia de segurança cifrada e a volta dela."""
import os
import shutil
import tarfile
import tempfile
import threading
from datetime import timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from unittest.mock import patch

from botocore.exceptions import NoCredentialsError
from django.conf import settings
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage, InMemoryStorage
from django.core.management import CommandError, call_command
from django.db import DEFAULT_DB_ALIAS, DatabaseError, OperationalError, connection, connections, models
from django.test import Client, SimpleTestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from base import settings as configuracao_do_projeto
from intra import arquivos, assinaturas, copia, decisoes, privacidade, protecao
from intra.models import (
    AssinaturaReembolso,
    CentroCusto,
    Configuracao,
    PoliticaReembolso,
    EnvioNoMes,
    GestorAutorizado,
    ItemReembolso,
    PerfilSolicitante,
    RegraUsuario,
    TentativaAcesso,
    TipoDespesa,
    get_media_storage,
)

from .base import PDF, SENHA, BaseReembolso, S, User

CHAVE = "chave de copia usada so nos testes, sem valor"
OUTRA = "outra chave de copia usada so nos testes, sem valor"


def retrato():
    """Tudo o que está gravado, lido direto do banco, menos as sessões."""
    tudo = {}
    with connection.cursor() as cursor:
        for modelo in copia._modelos():
            tabela, chave = modelo._meta.db_table, modelo._meta.pk.column
            cursor.execute(f'SELECT * FROM "{tabela}" ORDER BY "{chave}"')
            nomes = [c[0] for c in cursor.description]
            tudo[tabela] = [
                {n: bytes(v) if isinstance(v, memoryview) else v for n, v in zip(nomes, linha)} for linha in cursor.fetchall()
            ]
    return tudo


class ComCopia(TransactionTestCase):
    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        self.pasta, self.media = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, True)
        self.addCleanup(shutil.rmtree, self.media, True)
        ajustes = override_settings(COPIA_CHAVES_SECRETAS=[CHAVE], COPIA_DESTINO=self.pasta, COPIA_DIAS=30, MEDIA_ROOT=self.media)
        ajustes.enable()
        self.addCleanup(ajustes.disable)

        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", RegraUsuario.ROLE_GESTOR)
        self.financeiro = self.pessoa("financeiro", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.pago = self.aprovada(
            pago=True, pago_em=timezone.now(), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.chefe,
            valor_total=Decimal("1234.56"),
        )
        self.item = self.pago.itens.get()
        self.item.anexo.save("recibo ção.pdf", ContentFile(PDF))
        doc = assinaturas.preparar(self.pago)
        assinaturas.assinar(self.pago, self.dono, doc.sha256, "192.0.2.1", "Navegador")
        Configuracao.objects.create(nome="Acme", logo=b"\x89PNG\x00\xff", valor_km="1.35")
        PoliticaReembolso.objects.create(pk=1, arquivo=b"%PDF-\x00\xff", nome_arquivo="política.pdf", paginas=1)
        TipoDespesa.objects.create(codigo="COPIA", nome="Tipo do teste")
        EnvioNoMes.objects.create(pessoa=self.dono, mes="2026-12-01")
        EnvioNoMes.objects.create(pessoa=None, mes="2026-12-01")

    def comando(self, nome, *args, **opcoes):
        saida, erro = StringIO(), StringIO()
        self.avisos = erro
        call_command(nome, *args, stdout=saida, stderr=erro, **opcoes)
        return saida.getvalue() + erro.getvalue()

    def copiar(self):
        antes = set(copia.listar(copia.destino()))
        self.comando("copiar_dados")
        (nova,) = set(copia.listar(copia.destino())) - antes
        return nova

    def esvaziar(self, arquivos=True):
        call_command("flush", interactive=False, verbosity=0)
        if arquivos:
            shutil.rmtree(self.media)
            os.mkdir(self.media)

    def arquivos(self):
        return {
            os.path.relpath(os.path.join(pasta, nome), self.media): open(os.path.join(pasta, nome), "rb").read()
            for pasta, _, nomes in os.walk(self.media) for nome in nomes
        }

    def recusa(self, texto, *args, **opcoes):
        antes = retrato(), self.arquivos()
        with self.assertRaisesMessage(CommandError, texto):
            self.comando(*args, **opcoes)
        self.assertEqual((retrato(), self.arquivos()), antes)


class VoltaTest(ComCopia):
    def test_volta_igual_e_o_sistema_continua(self):
        self.assertTrue(all(retrato()[t] for t in ("intra_solicitacaoreembolso", "intra_documentoassinatura", "auth_permission")))
        sai = self.solicitacao()
        sai_pk = sai.pk
        privacidade.apagar_pedido(sai, por=self.financeiro)
        sem_anexo = ItemReembolso.objects.create(solicitacao=self.pago, tipo_despesa="X", descricao="antigo", valor=1)
        ItemReembolso.objects.filter(pk=sem_anexo.pk).update(anexo=None)
        antes, arquivos = retrato(), self.arquivos()
        self.assertEqual(len(arquivos), 2)
        nome = self.copiar()
        self.esvaziar()
        self.assertNotEqual(retrato(), antes)

        self.assertIn("Restaurada", self.comando("restaurar_dados", nome, confirmar=True))
        self.assertEqual(retrato(), antes)
        voltaram = self.arquivos()
        self.assertTrue(all(dados.startswith(protecao.MARCA_ARQUIVO) for dados in [*arquivos.values(), *voltaram.values()]))
        self.assertEqual(
            {n: protecao.decifrar_arquivo(d) for n, d in voltaram.items()},
            {n: protecao.decifrar_arquivo(d) for n, d in arquivos.items()},
        )
        self.assertEqual(S.objects.get(pk=self.pago.pk).pix_chave, "PIX-SECRETA")
        self.assertEqual(AssinaturaReembolso.objects.get().documento.sha256, assinaturas.documento_atual(self.pago).sha256)
        # O número do pedido excluído não volta em outro.
        self.assertGreater(self.solicitacao(user=User.objects.get(username="dono")).pk, sai_pk)
        cliente = Client()
        self.assertTrue(cliente.login(username="dono", password=SENHA))
        self.assertEqual(b"".join(cliente.get(reverse("intra:item_anexo", args=[self.item.pk])).streaming_content), PDF)

    def test_datas_com_microssegundos(self):
        quando = timezone.now().replace(microsecond=123456)
        S.objects.filter(pk=self.pago.pk).update(criado_em=quando)
        nome = self.copiar()
        self.esvaziar()
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertEqual(S.objects.get(pk=self.pago.pk).criado_em, quando)

    def test_muitas_linhas_e_arquivo_maior_que_um_bloco(self):
        grande = os.urandom(copia.BLOCO * 2 + 7)
        item = ItemReembolso.objects.create(solicitacao=self.pago, tipo_despesa="X", descricao="b", valor=1)
        item.anexo.save("grande.pdf", ContentFile(grande))
        EnvioNoMes.objects.bulk_create([EnvioNoMes(pessoa=None, mes="2026-01-01") for _ in range(copia.LINHAS_POR_PARTE * 2 + 1)])
        antes = retrato()
        nome = self.copiar()
        self.esvaziar()
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertEqual(retrato(), antes)
        item.refresh_from_db()
        self.assertEqual(item.anexo.read(), grande)
        item.anexo.close()

    def test_entradas_e_senhas_erradas_nao_voltam(self):
        Client().force_login(self.dono)
        TentativaAcesso.objects.create(tipo="senha", chave="x")
        self.assertTrue(Session.objects.exists())
        nome = self.copiar()
        self.esvaziar()
        Session.objects.create(session_key="do-banco-novo", expire_date=timezone.now())
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertFalse(Session.objects.exists() or TentativaAcesso.objects.exists())

    def test_nenhuma_tabela_fica_de_fora_sem_querer(self):
        with connection.cursor() as cursor:
            tabelas = set(connection.introspection.table_names(cursor))
        copiadas = {modelo._meta.db_table for modelo in copia._modelos()}
        self.assertEqual(tabelas - copiadas, {
            "django_session", "intra_tentativaacesso", "django_migrations", "intra_sinaldosistema", "intra_errodosistema",
        })

    def test_restaurar_nao_manda_email_nem_muda_o_que_conta(self):
        nome = self.copiar()
        self.esvaziar()
        mail.outbox.clear()
        self.comando("restaurar_dados", nome, confirmar=True)
        antes = retrato()
        cache.clear()
        cliente = Client()
        cliente.force_login(User.objects.get(username="dono"))
        for tela in ("home", "reembolso"):  # a inicial envia os lembretes vencidos
            self.assertEqual(cliente.get(reverse(f"intra:{tela}")).status_code, 200)
        self.assertEqual(mail.outbox, [])
        depois = retrato()
        for tudo in (antes, depois):
            for conta in tudo["auth_user"]:
                conta.pop("last_login")
        self.assertEqual(depois, antes)

    def test_sem_confirmar_so_confere(self):
        nome = self.copiar()
        self.esvaziar()
        antes = retrato()
        self.assertIn("A cópia abre e está inteira", self.comando("restaurar_dados", nome))
        self.assertEqual((retrato(), self.arquivos()), (antes, {}))
        self.assertIn(nome, self.comando("restaurar_dados"))
        self.assertIn("inteira", self.comando("restaurar_dados", os.path.join(self.pasta, nome)))

    def test_arquivo_que_ja_esta_la(self):
        nome = self.copiar()
        self.esvaziar(arquivos=False)
        antes = self.arquivos()
        self.recusa("já tem arquivos desta cópia", "restaurar_dados", nome, confirmar=True)
        self.comando("restaurar_dados", nome, confirmar=True, usar_arquivos_que_ja_estao=True)
        self.assertEqual(self.arquivos(), antes)
        self.esvaziar(arquivos=False)
        with open(os.path.join(self.media, *self.item.anexo.name.split("/")), "wb") as arquivo:
            arquivo.write(b"outro")
        self.recusa("Já existe outro arquivo", "restaurar_dados", nome, confirmar=True, usar_arquivos_que_ja_estao=True)


class RecusaTest(ComCopia):
    def setUp(self):
        super().setUp()
        self.nome = self.copiar()
        self.caminho = os.path.join(self.pasta, self.nome)

    def test_banco_com_dados(self):
        self.recusa("já tem dados", "restaurar_dados", self.nome, confirmar=True)
        self.recusa("Diga qual cópia", "restaurar_dados", confirmar=True)  # senão só listaria, e pareceria ter restaurado
        for criar in (
            lambda: Configuracao.objects.create(nome="Outra"),
            lambda: GestorAutorizado.objects.create(email="g@example.test"),
            lambda: CentroCusto.objects.create(DESCRICAO="Centro"),
            lambda: EnvioNoMes.objects.create(pessoa=None, mes="2026-12-01"),
        ):
            self.esvaziar()
            tabela = str(criar()._meta.verbose_name_plural)
            with self.subTest(tabela):
                self.recusa(f"já tem dados ({tabela})", "restaurar_dados", self.nome, confirmar=True)

    def test_chave_da_copia(self):
        self.esvaziar()
        with override_settings(COPIA_CHAVES_SECRETAS=[OUTRA]):
            self.recusa("COPIA_CHAVE não abre", "restaurar_dados", self.nome, confirmar=True)
        for comando in (("copiar_dados",), ("restaurar_dados", self.nome)):
            with override_settings(COPIA_CHAVES_SECRETAS=[]):
                self.recusa("Defina COPIA_CHAVE", *comando)
        with override_settings(COPIA_CHAVES_SECRETAS=[OUTRA, CHAVE]):
            self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertTrue(S.objects.exists())

    def test_chave_dos_dados(self):
        self.esvaziar()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            self.recusa("DADOS_CHAVE não abre", "restaurar_dados", self.nome, confirmar=True)
            self.comando("restaurar_dados", self.nome, confirmar=True, aceitar_ilegiveis=True)
            with self.assertRaises(protecao.ChaveErrada):
                list(PerfilSolicitante.objects.all())
        self.assertEqual(S.objects.get().pix_chave, "PIX-SECRETA")

    def test_arquivo_alterado_cortado_ou_com_sobra(self):
        self.esvaziar()
        with open(self.caminho, "rb") as arquivo:
            inteiro = arquivo.read()
        meio = len(inteiro) // 2
        estragos = {
            "vazio": b"", "outro arquivo": b"%PDF" + inteiro[4:], "sem o fim": inteiro[:-1], "metade": inteiro[:meio],
            "um byte trocado": inteiro[:meio] + bytes([inteiro[meio] ^ 1]) + inteiro[meio + 1:], "sobra": inteiro + b"x",
            "sem a marca de fim": inteiro[:36] + b"\x00" + inteiro[37:],
            "sal trocado": inteiro[:20] + bytes([inteiro[20] ^ 1]) + inteiro[21:],
            "marca da chave trocada": inteiro[:16] + bytes([inteiro[16] ^ 1]) + inteiro[17:],
        }
        for motivo, dados in estragos.items():
            with self.subTest(motivo):
                with open(self.caminho, "wb") as arquivo:
                    arquivo.write(dados)
                self.recusa("", "restaurar_dados", self.nome, confirmar=True)
                self.assertFalse(User.objects.exists())

    def test_disco_cheio_no_meio_de_um_comprovante(self):
        self.esvaziar()

        def pela_metade(guarda, nome, conteudo):
            os.makedirs(os.path.dirname(guarda.path(nome)), exist_ok=True)
            with open(guarda.path(nome), "wb") as arquivo:
                arquivo.write(conteudo.read()[:5])
            raise OSError(28, "disco cheio")

        with patch.object(FileSystemStorage, "_save", pela_metade):
            self.recusa("disco cheio", "restaurar_dados", self.nome, confirmar=True)
            self.assertEqual(self.arquivos(), {})
            with patch.object(FileSystemStorage, "delete", side_effect=OSError(13, "sem acesso", "recibo.pdf")):
                with self.assertLogs("intra.copia") as registro, self.assertRaises(CommandError) as recusa:
                    self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertNotIn("recibo", str(registro.output) + str(recusa.exception))
        self.assertIn("O banco ficou como estava. Pode ter ficado arquivo", str(recusa.exception))
        self.assertNotIn("Nada foi gravado", str(recusa.exception))

    def test_armazenamento_que_troca_o_nome(self):
        self.esvaziar()
        trocar = patch.object(FileSystemStorage, "get_available_name", lambda guarda, nome, max_length=None: f"{nome}_x")
        with trocar:
            self.recusa("com outro nome. Restaure num lugar vazio. Nada foi gravado.", "restaurar_dados", self.nome, confirmar=True)
        self.assertEqual(self.arquivos(), {})
        # E, se o que foi gravado não sai, a mensagem não pode dizer que nada foi gravado.
        with trocar, patch.object(FileSystemStorage, "delete", side_effect=OSError(13, "x")), self.assertLogs("intra.copia"):
            with self.assertRaises(CommandError) as recusa:
                self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertIn("O banco ficou como estava. Pode ter ficado arquivo", str(recusa.exception))
        self.assertNotIn("Nada foi gravado", str(recusa.exception))

    def test_nome_que_nao_existe(self):
        for nome in ("../nada.reeflua", self.pasta, "copia-20200101-000000-abc123.reeflua"):
            with self.subTest(nome):
                self.recusa("Não achei essa cópia", "restaurar_dados", nome)
        # Outra coisa que falta, como a pasta temporária do servidor, não é a cópia.
        with patch.object(copia, "conferir", side_effect=FileNotFoundError(2, "No usable temporary directory")):
            self.recusa("Deu erro (FileNotFoundError", "restaurar_dados", self.nome)

    def test_agendado_volta_sem_a_data_para_nao_ser_pago_sozinho(self):
        S.objects.filter(pk=self.pago.pk).update(
            pago=False, pago_em=None, status=S.STATUS_PAGAMENTO_AGENDADO, data_pagamento_programada="2020-01-15"
        )
        outro = self.aprovada(status=S.STATUS_CONCLUIDO, concluido=True, pago=True, data_pagamento_programada="2020-01-16")
        nome = self.copiar()
        self.esvaziar()
        saida = self.comando("restaurar_dados", nome, confirmar=True)
        self.assertIn(f"Pedido #{self.pago.pk}: tirei o agendamento de 15/01/2020", saida)
        self.assertNotIn(f"#{outro.pk}", saida)
        cache.clear()
        cliente = Client()
        cliente.force_login(User.objects.get(username="financeiro"))
        self.assertEqual(cliente.get(reverse("intra:aprovar_reembolsos"), {"como": "financeiro"}).status_code, 200)
        volta = S.objects.get(pk=self.pago.pk)
        self.assertEqual((volta.pago, volta.status), (False, S.STATUS_AGUARDANDO_PAGAMENTO))
        self.assertIn(volta, decisoes.fila_de_pagamento(User.objects.get(username="financeiro")))
        self.assertFalse(privacidade.ja_foi_pago(volta))  # ainda pode ser excluído
        self.assertEqual(str(S.objects.get(pk=outro.pk).data_pagamento_programada), "2020-01-16")

    def test_conexao_que_cai_ao_confirmar_nao_apaga_os_arquivos(self):
        self.esvaziar()
        banco = type(connections[DEFAULT_DB_ALIAS])
        confirmar = banco._commit

        def gravou_e_caiu(conexao):
            confirmar(conexao)
            raise OperationalError("caiu")

        with patch.object(banco, "_commit", gravou_e_caiu), self.assertRaises(CommandError) as recusa:
            self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertNotIn("Nada foi gravado", str(recusa.exception))
        self.assertEqual((S.objects.count(), len(self.arquivos())), (1, 2))

    def test_erro_depois_de_restaurar_diz_que_restaurou(self):
        self.esvaziar()
        with patch("intra.management.commands.restaurar_dados.timezone.localtime", side_effect=OSError(32, "fechado")):
            with self.assertRaisesMessage(CommandError, "a cópia FOI restaurada"):
                self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertTrue(S.objects.exists())

    def test_copia_que_abre_mas_nao_bate_com_a_contagem(self):
        guardar = copia._guardar
        for mexer in (
            lambda fim: fim["linhas"].update({"auth.User": 99}), lambda fim: fim.update(arquivos=1),
        ):
            def mexido(pacote, nome, dados):
                if nome == "fim.json":
                    dados = {**dados, "linhas": dict(dados["linhas"])}
                    mexer(dados)
                guardar(pacote, nome, dados)

            with patch.object(copia, "_guardar", mexido):
                self.recusa("incompleta ou danificada", "copiar_dados")

    def test_outra_versao(self):
        self.esvaziar()
        with patch.object(copia, "_migracoes", return_value=["intra.0001_initial"]):
            self.recusa("de outra versão", "restaurar_dados", self.nome, confirmar=True)

    def test_falha_no_meio_desfaz_banco_e_arquivos(self):
        self.esvaziar()
        with patch.object(copia, "_continuar_de", side_effect=OSError(28, "disco cheio", "comprovante-da-maria.pdf")):
            self.recusa("disco cheio", "restaurar_dados", self.nome, confirmar=True)
            self.assertEqual(self.arquivos(), {})
            with patch.object(FileSystemStorage, "delete", side_effect=OSError(13, "x")), self.assertLogs("intra.copia"):
                with self.assertRaisesMessage(CommandError, "O banco ficou como estava. Pode ter ficado arquivo"):
                    self.comando("restaurar_dados", self.nome, confirmar=True)
        shutil.rmtree(self.media)
        os.mkdir(self.media)
        self.comando("restaurar_dados", self.nome, confirmar=True)
        self.assertTrue(S.objects.exists())


class CopiarTest(ComCopia):
    def test_nada_pessoal_fica_aberto(self):
        with open(os.path.join(self.pasta, self.copiar()), "rb") as arquivo:
            dados = arquivo.read()
        for texto in (b"dono@example.test", b"PIX-SECRETA", b"%PDF", b"inicio.json"):
            self.assertNotIn(texto, dados)
        with open(os.path.join(self.pasta, self.nome_da_copia()), "rb") as arquivo:
            aberto = b"".join(dados for _, dados in copia._membros(arquivo))
        self.assertIn(b"dono@example.test", aberto)
        self.assertNotIn(b"PIX-SECRETA", aberto)  # continua cifrado com a outra chave

    def nome_da_copia(self):
        return copia.listar(copia.destino())[0]

    def test_vencidas_saem_so_quando_a_nova_da_certo(self):
        def antiga(dias):
            quando = timezone.localtime(timezone.now() - timedelta(days=dias)).strftime(copia.DATA_NO_NOME)
            nome = f"copia-{quando}-abc123.reeflua"
            open(os.path.join(self.pasta, nome), "wb").close()
            return nome

        velha, recente = antiga(31), antiga(29)
        resto = velha + copia.PARCIAL
        open(os.path.join(self.pasta, resto), "wb").close()
        open(os.path.join(self.pasta, "copia-antiga.txt"), "wb").close()
        for onde in ("conferir", "_escrever"):
            with patch.object(copia, onde, side_effect=OSError(28, "sem espaço")):
                self.recusa("sem espaço", "copiar_dados")
            self.assertEqual(copia.listar(copia.destino()), [recente, velha])
        nova = self.copiar()
        self.assertEqual(copia.listar(copia.destino()), [nova, recente])
        self.assertIn("copia-antiga.txt", os.listdir(self.pasta))
        self.assertNotIn(resto, os.listdir(self.pasta))

    def test_duas_no_mesmo_segundo_ficam_as_duas(self):
        agora = timezone.now()
        with patch.object(copia.timezone, "now", return_value=agora):
            self.comando("copiar_dados")
            self.comando("copiar_dados")
        self.assertEqual(len(copia.listar(copia.destino())), 2)

    def test_queda_no_meio_nao_deixa_meia_copia_na_lista(self):
        with patch.object(copia, "conferir", side_effect=SystemExit), patch.object(copia, "_desfazer"):
            with self.assertRaises(SystemExit):
                self.comando("copiar_dados")
        self.assertEqual((len(os.listdir(self.pasta)), copia.listar(copia.destino())), (1, []))

    def test_sem_pasta_temporaria_no_meio_a_copia_falha_em_vez_de_sair_sem_o_comprovante(self):
        da_copia = tempfile.TemporaryFile()
        self.addCleanup(da_copia.close)
        depois = FileNotFoundError(2, "No usable temporary directory")
        with patch.object(tempfile, "TemporaryFile", side_effect=[da_copia, depois]), patch.object(arquivos, "NA_MEMORIA", 10):
            self.recusa("SemPastaTemporaria", "copiar_dados", aceitar_faltando=9)
        self.assertEqual(os.listdir(self.pasta), [])

    def test_mais_arquivos_faltando_do_que_o_aceito(self):
        shutil.rmtree(self.media)
        os.mkdir(self.media)
        self.recusa("--aceitar-faltando 2", "copiar_dados", aceitar_faltando=1)

    def test_prazo_da_empresa_e_vencida_que_nao_sai(self):
        nome = f"copia-{timezone.localtime(timezone.now() - timedelta(days=8)).strftime(copia.DATA_NO_NOME)}-abc123.reeflua"
        open(os.path.join(self.pasta, nome), "wb").close()
        self.comando("copiar_dados")
        self.assertIn(nome, os.listdir(self.pasta))
        with override_settings(COPIA_DIAS=7):
            for onde in ("delete", "listdir"):
                falha = patch.object(FileSystemStorage, onde, side_effect=OSError(13, "sem acesso"))
                with falha, self.assertLogs("intra.copia"):
                    self.recusa("não consegui apagar as vencidas", "copiar_dados")
            self.comando("copiar_dados")
        self.assertNotIn(nome, os.listdir(self.pasta))

    def test_avisa_quando_a_chave_dos_dados_nao_e_a_do_sistema(self):
        self.assertNotIn("DADOS_CHAVE", self.comando("copiar_dados"))
        velha = os.path.join(self.pasta, "copia-20200101-000000-abc123.reeflua")
        open(velha, "wb").close()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            self.recusa("--aceitar-faltando 2", "copiar_dados")
        self.assertIn("DADOS_CHAVE não abre", self.avisos.getvalue())
        self.assertIn(f"{ItemReembolso._meta.verbose_name} {self.item.pk} (não abre com DADOS_CHAVE)", self.avisos.getvalue())
        self.assertNotIn("recibo", self.avisos.getvalue())
        self.assertTrue(os.path.exists(velha))  # nela o comprovante ainda pode abrir

    def test_comprovante_volta_mesmo_sem_a_chave_do_dia(self):
        """Entra aberto na cópia, que já é cifrada: a volta o cifra com a chave de agora."""
        nome = self.copiar()
        self.esvaziar()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            self.comando("restaurar_dados", nome, confirmar=True, aceitar_ilegiveis=True)
            self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), PDF)

    def test_copia_feita_pela_versao_anterior_com_arquivo_ja_cifrado(self):
        """Ela levava o arquivo como estava: o servidor da cópia pode ter ficado para trás."""
        guardar = copia._guardar

        def sem_o_aviso(pacote, nome, dados):
            if nome == "inicio.json":
                del dados["arquivos_abertos"]
            guardar(pacote, nome, dados)

        with patch.object(protecao, "decifrar_em", shutil.copyfileobj), \
                patch.object(copia, "_guardar", sem_o_aviso):
            nome = self.copiar()
        self.esvaziar()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            with copia.destino().open(nome) as aberta, patch.object(copia, "_nao_abrem", return_value=0):
                self.assertEqual(copia.conferir(aberta)["nao_abrem"], 2)  # o comprovante e o documento
            self.assertIn("dado(s) ou arquivo(s) desta cópia", self.comando("restaurar_dados", nome))
            self.recusa("não abre", "restaurar_dados", nome, confirmar=True)
            self.comando("restaurar_dados", nome, confirmar=True, aceitar_ilegiveis=True)
        self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), PDF)  # com a chave certa, abre
        self.esvaziar()
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), PDF)

    def test_comprovante_que_comeca_com_a_marca_nao_impede_a_volta(self):
        estranho = protecao.MARCA_ARQUIVO + PDF
        guarda = get_media_storage()
        guarda.substituir(self.item.anexo.name, protecao.cifrar_arquivo(estranho))
        nome = self.copiar()
        self.assertNotIn("DADOS_CHAVE", self.comando("restaurar_dados", nome))
        self.esvaziar()
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), estranho)

    def test_arquivo_que_ja_esta_vale_se_o_conteudo_aberto_e_o_mesmo(self):
        nome = self.copiar()
        guarda = get_media_storage()
        guarda.substituir(self.item.anexo.name, PDF)  # como a versão anterior gravava
        self.esvaziar(arquivos=False)
        self.comando("restaurar_dados", nome, confirmar=True, usar_arquivos_que_ja_estao=True)
        self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), PDF)

    def test_arquivo_que_ja_esta_e_nao_abre_impede_a_volta(self):
        nome = self.copiar()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            get_media_storage().substituir(self.item.anexo.name, protecao.cifrar_arquivo(PDF))
        self.esvaziar(arquivos=False)
        self.recusa("1 arquivo(s) que já estão no lugar não abrem", "restaurar_dados", nome, confirmar=True, usar_arquivos_que_ja_estao=True)
        get_media_storage().substituir(self.item.anexo.name, b"")
        self.recusa("O que está vazio ou danificado, tire de lá", "restaurar_dados", nome, confirmar=True, usar_arquivos_que_ja_estao=True)
        self.assertFalse(S.objects.exists())

    def test_lista_todos_os_que_nao_abrem_sem_mexer_em_nada(self):
        guarda, nomes = get_media_storage(), [self.item.anexo.name]
        for i in range(4):
            item = ItemReembolso.objects.create(solicitacao=self.pago, tipo_despesa="TAXI", descricao="t", valor=1)
            item.anexo.save(f"nota{i}.pdf", ContentFile(PDF + b"%d" % i))
            nomes.append(item.anexo.name)
        copiada = self.copiar()
        cortado, vazio, outra_chave, falta, bom = nomes
        guarda.substituir(cortado, guarda.gravado(cortado)[:-20])
        guarda.substituir(vazio, b"")
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            guarda.substituir(outra_chave, protecao.cifrar_arquivo(PDF))
        guarda.delete(falta)
        self.esvaziar(arquivos=False)
        antes = retrato(), self.arquivos()
        with self.assertNoLogs(), patch.object(type(guarda), "save") as gravar, \
                self.assertRaises(CommandError) as recusa:
            self.comando("restaurar_dados", copiada, confirmar=True, usar_arquivos_que_ja_estao=True)
        self.assertEqual((retrato(), self.arquivos()), antes)
        linhas = str(recusa.exception).splitlines()
        self.assertIn("3 arquivo(s)", linhas[0])
        self.assertCountEqual(linhas[1:-1], [cortado, vazio, outra_chave])
        self.assertIn("Nada foi gravado.", linhas[-1])
        gravar.assert_not_called()  # não adianta gravar os outros para apagar em seguida
        for nome in (cortado, vazio, outra_chave):
            guarda.delete(nome)
        self.comando("restaurar_dados", copiada, confirmar=True, usar_arquivos_que_ja_estao=True)
        self.assertEqual(ItemReembolso.objects.get(pk=self.item.pk).anexo.read(), PDF)

    def test_marca_da_chave_que_falta(self):
        antiga = settings.DADOS_CHAVES_SECRETAS[0]
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA, antiga]):  # antes de rodar trocar_chave
            nome = self.copiar()
        self.esvaziar()
        with override_settings(DADOS_CHAVES_SECRETAS=[OUTRA]):
            self.recusa(f"de marca {copia.marca(antiga).hex()}.", "restaurar_dados", nome, confirmar=True)

    def test_nome_do_comprovante_nao_vai_para_o_log(self):
        for biblioteca in ("boto3", "storages"):
            self.assertEqual(configuracao_do_projeto.LOGGING["loggers"][biblioteca]["level"], "WARNING")

    def test_exclusoes_ficam_no_log_so_com_o_numero(self):
        outra = self.pessoa("outra")
        pedido = self.solicitacao(user=outra)
        S.objects.filter(pk=pedido.pk).update(status=S.STATUS_REJEITADO)
        numeros = outra.pk, pedido.pk
        with self.assertLogs("intra.privacidade", "INFO") as registro:
            privacidade.excluir(outra, por=self.financeiro)
        texto = " ".join(registro.output)
        self.assertIn(f"Excluído: conta {numeros[0]}", texto)
        self.assertIn(f"Excluído: pedido {numeros[1]}", texto)
        self.assertNotIn("outra", texto)

    def test_erro_do_s3_vira_mensagem(self):
        for comando in ("copiar_dados", "restaurar_dados"):
            with patch.object(copia, "destino", side_effect=NoCredentialsError()):
                self.recusa("NoCredentialsError", comando)

    def test_copia_gravada_errada_nao_fica(self):
        with patch.object(copia, "conferir", return_value={"fim": {}}):
            self.recusa("não é igual", "copiar_dados")
            self.assertEqual(os.listdir(self.pasta), [])
            with patch.object(FileSystemStorage, "delete", side_effect=OSError(13, "x")), self.assertLogs("intra.copia"):
                self.recusa("Pode ter ficado uma cópia ruim em COPIA_DESTINO: apague copia-", "copiar_dados")
        # O mesmo quando o erro não é um dos previstos.
        with patch.object(copia, "conferir", side_effect=OSError(5, "x")), self.assertLogs("intra.copia"):
            with patch.object(FileSystemStorage, "delete", side_effect=OSError(13, "x")):
                self.recusa("Pode ter ficado uma cópia ruim em COPIA_DESTINO: apague copia-", "copiar_dados")

    def test_no_s3_a_copia_reprovada_tambem_sai(self):
        """Lá não há o nome provisório: o arquivo já nasce com nome de cópia."""
        balde = InMemoryStorage()
        with patch.object(copia, "destino", return_value=balde):
            self.comando("copiar_dados")
            boa = copia.listar(balde)
            self.assertEqual(len(boa), 1)
            with patch.object(copia, "conferir", side_effect=copia.NaoDeu(copia.DANIFICADA)):
                self.recusa("incompleta ou danificada", "copiar_dados")
            self.assertEqual(balde.listdir("")[1], boa)

    def test_banco_sem_conta_nao_apaga_a_copia_boa(self):
        boa = self.copiar()
        velha = f"copia-{timezone.localtime(timezone.now() - timedelta(days=31)).strftime(copia.DATA_NO_NOME)}-abc123.reeflua"
        os.rename(os.path.join(self.pasta, boa), os.path.join(self.pasta, velha))
        self.esvaziar()
        self.recusa("não tem nenhuma conta", "copiar_dados")
        self.assertEqual(os.listdir(self.pasta), [velha])
        self.comando("restaurar_dados", velha, confirmar=True)
        self.assertTrue(S.objects.exists())

    def test_destino_dentro_da_pasta_dos_comprovantes(self):
        for onde in (self.media, os.path.join(self.media, "reembolsos", "..", "x"), str(settings.STATIC_ROOT / "copias")):
            with self.subTest(onde), override_settings(COPIA_DESTINO=onde):
                self.recusa("dentro da pasta dos comprovantes", "copiar_dados")
        irma, atalho = f"{self.media}-copias", os.path.join(self.pasta, "atalho")
        self.addCleanup(shutil.rmtree, irma, True)
        with override_settings(COPIA_DESTINO=irma):  # só o começo do nome é igual
            self.comando("copiar_dados")
            self.assertEqual(len(copia.listar(copia.destino())), 1)
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(self.media, atalho)
        else:
            os.symlink(self.media, atalho)
        self.addCleanup(os.rmdir if os.name == "nt" else os.remove, atalho)
        with override_settings(COPIA_DESTINO=os.path.join(atalho, "copias")):
            self.recusa("dentro da pasta dos comprovantes", "copiar_dados")

    def test_exclusoes_vao_para_o_log_antes_de_remover_arquivos(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        cliente = Client()
        cliente.force_login(raiz)

        def gente():
            pessoa = self.pessoa(f"sai{User.objects.count()}")
            for _ in range(2):
                self.solicitacao(user=pessoa, status=S.STATUS_REJEITADO).itens.get().anexo.save("r.pdf", ContentFile(PDF))
            return pessoa

        def no_painel(modelo, pks, acao="delete_selected"):
            cliente.post(reverse(f"admin:{modelo}_changelist"), {"action": acao, "_selected_action": pks, "post": "yes"})

        um, dois, tres, quatro, cinco = (gente() for _ in range(5))
        casos = (
            (3, lambda: privacidade.excluir(um, por=self.financeiro)),
            (3, lambda: cliente.post(reverse("admin:auth_user_delete", args=[dois.pk]), {"post": "yes"})),
            (6, lambda: no_painel("auth_user", [tres.pk, quatro.pk])),
            (2, lambda: no_painel("intra_solicitacaoreembolso", list(cinco.solicitacoes_reembolso.values_list("pk", flat=True)))),
        )
        for linhas, apagar in casos:
            ordem = []
            with patch.object(privacidade.logger, "info", side_effect=lambda *a: ordem.append("log")), \
                    patch.object(FileSystemStorage, "delete", side_effect=lambda *a: ordem.append("arquivo")):
                apagar()
            self.assertEqual(ordem, ["log"] * linhas + ["arquivo"] * (linhas // 3 * 2 or 2))

    def test_arquivo_perdido_nao_impede_a_copia(self):
        os.remove(self.item.anexo.path)
        velha = os.path.join(self.pasta, "copia-20200101-000000-abc123.reeflua")
        open(velha, "wb").close()
        self.recusa("--aceitar-faltando 1", "copiar_dados")
        self.assertIn(f"{ItemReembolso._meta.verbose_name} {self.item.pk}", self.avisos.getvalue())
        self.assertTrue(os.path.exists(velha))  # o arquivo pode estar só nela
        os.remove(os.path.join(self.pasta, self.nome_da_copia()))
        aviso = self.comando("copiar_dados", aceitar_faltando=1)
        self.assertIn("1 arquivo(s) não foram achados", aviso)
        self.assertNotIn("recibo", aviso)
        self.assertFalse(os.path.exists(velha))
        nome = self.nome_da_copia()
        self.esvaziar()
        self.assertIn("1 arquivo(s) já faltavam", self.comando("restaurar_dados", nome, confirmar=True))

    def test_arquivo_vazio_ou_cortado_conta_como_perdido(self):
        velha = os.path.join(self.pasta, "copia-20200101-000000-abc123.reeflua")
        open(velha, "wb").close()
        for dados in (b"", protecao.MARCA_ARQUIVO[:7]):
            get_media_storage().substituir(self.item.anexo.name, dados)
            with self.subTest(dados):
                self.recusa("--aceitar-faltando 1", "copiar_dados")
                self.assertTrue(os.path.exists(velha))  # nela o arquivo pode estar bom

    def test_armazenamento_fora_do_ar_impede(self):
        with patch.object(copia, "get_media_storage") as guarda:
            guarda.return_value.open.side_effect = ConnectionError(1, "fora do ar")
            self.recusa("fora do ar", "copiar_dados")
        self.assertEqual(copia.listar(copia.destino()), [])

    def test_dado_que_nao_abre_entra_como_esta(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(
            chave_pix=models.Value(protecao.INICIO + "estragado", output_field=models.TextField())
        )
        antes = retrato()
        nome = self.copiar()
        self.esvaziar()
        self.recusa("não abre 1 dado", "restaurar_dados", nome, confirmar=True)
        self.comando("restaurar_dados", nome, confirmar=True, aceitar_ilegiveis=True)
        self.assertEqual(retrato(), antes)

    def test_erro_do_banco_nao_mostra_o_dado(self):
        with patch.object(copia, "_escrever", side_effect=DatabaseError("não deu\nDETAIL: (email)=(dono@example.test)")):
            with self.assertRaises(CommandError) as recusa:
                self.comando("copiar_dados")
        self.assertIn("DatabaseError", str(recusa.exception))
        self.assertNotIn("dono@", str(recusa.exception))

    @skipUnlessDBFeature("has_select_for_update")
    def test_quem_grava_durante_a_copia_nao_a_deixa_pela_metade(self):
        guardar, linhas = copia._guardar, []

        def gravar():
            try:
                self.solicitacao(user=User.objects.create_user("no-meio", "meio@example.test"))
            finally:
                connection.close()

        def no_meio(pacote, nome, dados):
            guardar(pacote, nome, dados)
            if nome.startswith("banco/auth.User/"):  # as contas já saíram, os pedidos ainda não
                linhas.append(threading.Thread(target=gravar))
                linhas[-1].start()
                linhas[-1].join(20)

        with patch.object(copia, "_guardar", no_meio):
            nome = self.copiar()
        self.assertEqual((len(linhas), S.objects.count()), (1, 2))
        self.esvaziar()
        self.comando("restaurar_dados", nome, confirmar=True)
        self.assertEqual((S.objects.count(), User.objects.filter(username="no-meio").exists()), (1, False))

    def test_destino(self):
        for onde, texto in (("", "Defina COPIA_DESTINO"), ("pasta", "caminho inteiro"), ("s3://", "bucket só"), ("s3://anexos/x", "bucket só")):
            with self.subTest(onde), override_settings(COPIA_DESTINO=onde, AWS_STORAGE_BUCKET_NAME="anexos"):
                self.recusa(texto, "copiar_dados")
        guarda = copia.destino()  # só quem roda o sistema lê a pasta
        self.assertEqual((guarda.file_permissions_mode, guarda.directory_permissions_mode), (0o600, 0o700))
        with override_settings(COPIA_DESTINO="s3://copias/acme/", AWS_STORAGE_BUCKET_NAME="anexos"):
            guarda = copia.destino()
        self.assertEqual((guarda.bucket_name, guarda.location), ("copias", "acme"))
        self.assertTrue(guarda.max_memory_size)
        self.assertFalse(guarda.file_overwrite)

    def test_o_aviso_de_privacidade_fala_das_copias(self):
        self.assertContains(self.client.get("/privacidade/"), "saem depois de 30 dias")
        with override_settings(COPIA_CHAVES_SECRETAS=[]):
            self.assertNotContains(self.client.get("/privacidade/"), "cópias de segurança")


class CifraTest(SimpleTestCase):
    def test_blocos_no_limite(self):
        with override_settings(COPIA_CHAVES_SECRETAS=[CHAVE]):
            for tamanho in (0, 1, copia.BLOCO - 1, copia.BLOCO, copia.BLOCO + 1, copia.BLOCO * 2):
                dados, saida = os.urandom(tamanho), BytesIO()
                cifrar = copia._Cifrar(saida)
                cifrar.write(dados)
                cifrar.terminar()
                aberto = copia._Decifrar(BytesIO(saida.getvalue()))
                self.assertEqual(aberto.read(tamanho + 1), dados)

    def cifrada(self, dados):
        saida = BytesIO()
        cifrar = copia._Cifrar(saida)
        cifrar.write(dados)
        cifrar.terminar()
        return saida.getvalue()

    @override_settings(COPIA_CHAVES_SECRETAS=[CHAVE])
    def test_cortar_num_bloco_e_dizer_que_e_o_fim_nao_engana(self):
        inteira = self.cifrada(bytes(copia.BLOCO * 2))
        primeiro = copia.TAMANHO_DO_INICIO + 5 + copia.BLOCO + 16
        self.assertEqual(inteira[36], 0)
        with self.assertRaises(copia.NaoDeu):
            copia._Decifrar(BytesIO(inteira[:36] + b"\x01" + inteira[37:primeiro]))

    @override_settings(COPIA_CHAVES_SECRETAS=[CHAVE])
    def test_corte_depois_do_ultimo_dado_tambem_e_visto(self):
        pacote = BytesIO()
        with tarfile.open(fileobj=pacote, mode="w|") as tar:
            copia._guardar(tar, "fim.json", {})
        inteira = self.cifrada(pacote.getvalue() + bytes(copia.BLOCO * 3))
        self.assertEqual([nome for nome, _ in copia._membros(BytesIO(inteira))], ["fim.json"])
        with self.assertRaises(copia.NaoDeu):
            list(copia._membros(BytesIO(inteira[:-1])))

    def test_todo_arquivo_do_sistema_fica_no_mesmo_lugar(self):
        for modelo in copia._modelos():
            for campo in copia._campos(modelo):
                if isinstance(campo, models.FileField):
                    self.assertEqual(type(campo.storage), type(get_media_storage()), campo)
