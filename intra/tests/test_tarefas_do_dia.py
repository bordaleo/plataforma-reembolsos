"""O comando que o servidor chama uma vez por dia."""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import timedelta
from io import StringIO
from smtplib import SMTPRecipientsRefused
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.utils import timezone

from intra import assinaturas, copia, decisoes, docusign_integration, emails, lembretes, privacidade
from intra.enderecos import SemTela
from intra.management.commands import tarefas_do_dia
from intra.models import HistoricoReembolso, ItemReembolso, RegraUsuario

from .base import BaseReembolso, S

CHAVE = "chave de copia usada so nos testes, sem valor"
SEM_COPIA = {"COPIA_CHAVES_SECRETAS": [], "COPIA_DESTINO": ""}


def ha(dias):
    return timezone.now() - timedelta(days=dias)


@override_settings(CSRF_TRUSTED_ORIGINS=["https://*.exemplo.test", "https://reembolsos.example.test/"])
class ComTarefas(TransactionTestCase):
    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.pasta, True)
        ajustes = override_settings(COPIA_CHAVES_SECRETAS=[CHAVE], COPIA_DESTINO=self.pasta)
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        self.dono = self.pessoa("dono")
        self.chefe = self.pessoa("chefe", RegraUsuario.ROLE_GESTOR)

    def rodar(self, erro=None, **opcoes):
        self.saida = StringIO()
        if erro is None:
            call_command("tarefas_do_dia", stdout=self.saida, stderr=self.saida, **opcoes)
        else:
            with self.assertRaisesMessage(CommandError, erro):
                call_command("tarefas_do_dia", stdout=self.saida, stderr=self.saida, **opcoes)
        return self.saida.getvalue()

    def agendada(self, **campos):
        return self.aprovada(
            aprovado_por_gestor=self.chefe, status=S.STATUS_PAGAMENTO_AGENDADO,
            data_pagamento_programada=timezone.localdate(), **campos,
        )

    def sem_assinar(self, **campos):
        return self.aprovada(
            aprovado_por_gestor=self.chefe, pago=True, pago_em=ha(8), status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, **campos,
        )

    def vencida(self):
        return self.sem_assinar_ha_muito()

    def sem_assinar_ha_muito(self):
        sol = self.sem_assinar()
        S.objects.filter(pk=sol.pk).update(pago_em=ha(365 * 6))
        HistoricoReembolso.objects.filter(solicitacao=sol).delete()
        return sol


class TarefasTest(ComTarefas):
    def test_faz_tudo_e_a_segunda_vez_nao_repete_nada(self):
        agendadas = [self.agendada() for _ in range(12)]  # mais do que cabe numa abertura de tela
        amanha = self.agendada()
        S.objects.filter(pk=amanha.pk).update(data_pagamento_programada=timezone.localdate() + timedelta(days=1))
        self.sem_assinar()
        self.solicitacao(status=S.STATUS_RASCUNHO, rascunho_em=ha(400))
        Session.objects.create(session_key="velha", expire_date=ha(1))
        Session.objects.create(session_key="nova", expire_date=ha(-1))
        saida = self.rodar()
        self.assertIn("Pagamentos programados: 12 marcado(s)", saida)
        self.assertIn("Lembretes: 2 pedido(s) com e-mail enviado", saida)
        self.assertEqual(S.objects.filter(pk__in=[s.pk for s in agendadas], pago=True).count(), 12)
        self.assertFalse(S.objects.get(pk=amanha.pk).pago)
        self.assertEqual(len(mail.outbox), 12 * 2 + 2 + 1)
        for carta in mail.outbox:
            self.assertIn("https://reembolsos.example.test/reembolso/", carta.body)
        self.assertEqual(len(copia.listar(copia.destino())), 1)
        self.assertEqual(list(Session.objects.values_list("session_key", flat=True)), ["nova"])

        registros = HistoricoReembolso.objects.count()
        saida = self.rodar()
        self.assertIn("Cópia feita e conferida", saida)
        self.assertEqual(len(mail.outbox), 27)
        self.assertEqual(HistoricoReembolso.objects.count(), registros)
        self.assertEqual(len(copia.listar(copia.destino())), 2)  # a do dia pode ser de outro banco: faz sempre a sua

    def test_a_tela_continua_fazendo_poucos_por_vez(self):
        for _ in range(12):
            self.agendada()
        cache.clear()
        for _ in range(2):
            decisoes.processar_pagamentos_programados(SemTela())
        self.assertEqual(S.objects.filter(pago=True).count(), 10)

    def test_agendado_que_nao_coube_no_tempo_continua_agendado(self):
        pedidos = [self.agendada() for _ in range(3)]
        cache.clear()
        with patch.object(decisoes, "SEGUNDOS_PARA_COMECAR", -1):
            decisoes.processar_pagamentos_programados(tela := SemTela())
            um, *outros = [S.objects.get(pk=sol.pk) for sol in pedidos]
            self.assertEqual([um.pago, *[sol.status for sol in outros]], [True] + [S.STATUS_PAGAMENTO_AGENDADO] * 2)
            self.assertIn(f"o tempo acabou antes de #{outros[0].pk}, #{outros[1].pk}. Nada mudou neles, e o sistema", tela.recados[0])
            self.assertIn("2 marcado(s)", self.rodar())  # a rotina do dia não tem pressa

    def test_quem_abre_a_lista_sabe_o_que_falhou(self):
        sol = self.agendada()
        cache.clear()
        with patch("intra.assinaturas.gerar_pdf", side_effect=OSError):
            decisoes.processar_pagamentos_programados(tela := SemTela())
        self.assertIn(f"#{sol.pk} já consta como pago, mas o pedido de assinatura falhou. Use Pedir assinatura", tela.recados[0])
        dois = [self.agendada().pk, self.agendada().pk]
        cache.clear()
        with patch("intra.assinaturas.gerar_pdf", side_effect=OSError):
            decisoes.processar_pagamentos_programados(tela := SemTela())
        self.assertIn(f"#{dois[0]}, #{dois[1]} já constam como pagos, mas", tela.recados[0])
        sol = self.agendada()
        cache.clear()
        with patch("intra.decisoes._marcar_paga", side_effect=RuntimeError):
            decisoes.processar_pagamentos_programados(tela := SemTela())
        self.assertEqual(tela.recados, [f"Pagamentos programados: não foi possível pagar #{sol.pk}. Abra cada um para ver."])

    def test_rotina_do_dia_diz_quantos_recados_faltam(self):
        tela = SemTela()
        tela.recados = [f"aviso {n}." for n in range(23)]
        self.assertTrue(tarefas_do_dia._recados(tela).endswith("aviso 19. Mais 3 aviso(s) no histórico dos pedidos."))
        tela.recados = tela.recados[:20]
        self.assertTrue(tarefas_do_dia._recados(tela).endswith("aviso 19."))

    def test_rotina_do_dia_diz_o_comprovante_que_nao_aparece(self):
        sol, outra = self.agendada(), self.sem_assinar()
        S.objects.filter(pk=outra.pk).update(pago_em=ha(2))
        for um in (sol, outra):
            um.itens.get().anexo.save("x.docx", ContentFile(b"PK\x03\x04"))
        saida = self.rodar()
        for um in (sol, outra):
            self.assertIn(f"#{um.pk}: No documento não aparece o comprovante do item 1.", saida)

    def test_a_falha_de_uma_nao_impede_as_outras(self):
        alvos = {
            "Pagamentos programados": (decisoes, "pagar_programados"),
            "Assinaturas não pedidas": (decisoes, "pedir_assinaturas_que_faltam"),
            "Lembretes": (lembretes, "_enviar"),
            "Cópia de segurança": (copia, "copiar"),
            "Prazo de guarda": (privacidade, "pedidos_vencidos"),
            "Sessões vencidas": (tarefas_do_dia.Command, "sessoes"),
        }
        for nome, (onde, funcao) in alvos.items():
            with self.subTest(nome):
                for antiga in os.listdir(self.pasta):
                    os.remove(os.path.join(self.pasta, antiga))
                with patch.object(onde, funcao, side_effect=RuntimeError("dono@example.test")):
                    saida = self.rodar(f"Com problema: {nome}. As outras")
                self.assertNotIn("dono@", saida)
                for outra in alvos:
                    self.assertIn(f"{outra}: ", saida)
                self.assertEqual(saida.count("deu erro") + saida.count("A cópia não foi feita"), 1)

    def test_um_pagamento_que_falha_nao_segura_os_outros(self):
        ruim, bom = self.agendada(), self.agendada()
        marcar = decisoes._marcar_paga

        def as_vezes(sol, *args):
            if sol.pk == ruim.pk:
                raise RuntimeError("x")
            marcar(sol, *args)

        with patch.object(decisoes, "_marcar_paga", as_vezes), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Pagamentos programados.")
        self.assertIn(f"1 marcado(s) como pago(s). Falhou o pagamento ou o pedido de assinatura de #{ruim.pk}.", saida)
        self.assertTrue(S.objects.get(pk=bom.pk).pago)

    def test_pago_sem_o_pedido_de_assinatura_aparece(self):
        sol = self.agendada()
        with patch("intra.assinaturas.preparar", side_effect=RuntimeError("x")), self.assertLogs("intra", "ERROR"):
            self.assertIn(f"de #{sol.pk}.", self.rodar("Pagamentos programados"))
        self.assertTrue(S.objects.get(pk=sol.pk).pago)
        self.assertTrue(HistoricoReembolso.objects.filter(acao="Pedido de assinatura falhou", usuario=None).exists())

    def test_pedido_de_quem_aprovou_e_saiu_aparece(self):
        sol, bom = self.agendada(), self.agendada()
        saiu = self.pessoa("saiu", RegraUsuario.ROLE_GESTOR)
        S.objects.filter(pk=sol.pk).update(aprovado_por_gestor=saiu)
        type(saiu).objects.filter(pk=saiu.pk).update(is_active=False, username=f"excluido-{saiu.pk}")
        self.assertIn(f"1 marcado(s) como pago(s). Quem aprovou saiu, e não podem ser pagos: #{sol.pk}.", self.rodar("Pagamentos"))
        self.assertEqual([S.objects.get(pk=s.pk).pago for s in (sol, bom)], [False, True])

    def passa(self, **tempo):
        """Adianta o relógio e tira a cópia de hoje do caminho."""
        ajuste = patch("django.utils.timezone.now", return_value=timezone.now() + timedelta(**tempo))
        ajuste.start()
        self.addCleanup(ajuste.stop)

    @override_settings(ASSINATURA_PROVEDOR="docusign", **SEM_COPIA)
    def test_docusign_fora_do_ar_paga_e_aponta_sem_mandar_outro_envelope(self):
        pedidos = [self.agendada() for _ in range(tarefas_do_dia.FALHAS_SEGUIDAS + 2)]
        com_documento, trocado = self.sem_assinar(), self.sem_assinar()
        for sol in (com_documento, trocado):
            assinaturas.preparar(sol)
        trocado.documentos_assinatura.update(substituido_em=ha(8))
        with patch("intra.pedido_assinatura.enviar_documento_para_assinatura", side_effect=OSError("fora")) as enviar, \
                self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Pagamentos programados, Assinaturas não pedidas.")
            self.assertIn(f"Continuam sem, peça na tela: #{trocado.pk}.", saida)
            self.assertEqual(enviar.call_count, tarefas_do_dia.FALHAS_SEGUIDAS)  # os outros são pagos sem esperar
            self.assertEqual(S.objects.filter(pago=True).count(), len(pedidos) + 2)
            self.passa(days=1)
            saida = self.rodar("Com problema: Assinaturas não pedidas.")
            self.assertEqual(enviar.call_count, tarefas_do_dia.FALHAS_SEGUIDAS)
        for sol in pedidos:
            self.assertIn(f"#{sol.pk}", saida)
        self.assertNotIn(f"#{com_documento.pk}", saida)

    @override_settings(**SEM_COPIA)
    def test_pago_de_novo_sem_documento_e_pedido_no_dia_seguinte(self):
        sol = self.agendada()
        S.objects.filter(pk=sol.pk).update(assinatura_pedida_em=ha(1))  # do pagamento que foi desfeito
        with patch("intra.assinaturas.preparar", side_effect=RuntimeError("x")), self.assertLogs("intra", "ERROR"):
            self.rodar("Pagamentos programados.")
            self.passa(days=1)
            self.assertIn(f"Continuam sem, peça na tela: #{sol.pk}.", self.rodar("Assinaturas não pedidas."))
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(email="")
        self.assertIn("1 pedida(s) agora.", self.rodar())  # não ter e-mail não é falha
        self.assertIn("0 pedida(s) agora.", self.rodar())
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(**SEM_COPIA)
    def test_programado_para_hoje_fica_com_a_hora_do_registro(self):
        sol, antes = self.agendada(), timezone.now()
        self.rodar()
        self.assertTrue(antes <= S.objects.get(pk=sol.pk).pago_em <= timezone.now())

    @override_settings(**SEM_COPIA)
    def test_pago_de_novo_conta_do_ultimo_registro(self):
        sol = self.sem_assinar()
        for dias in (30, 1):
            registro = HistoricoReembolso.objects.create(solicitacao=sol, acao="PAGAMENTO_REALIZADO")
            HistoricoReembolso.objects.filter(pk=registro.pk).update(criado_em=ha(dias))
        self.assertIn("1 pedida(s) agora.", self.rodar())

    @override_settings(**SEM_COPIA)
    def test_prazos_da_assinatura_contam_do_registro_do_pagamento(self):
        """O pagamento que o sistema registrou com atraso fica com a data programada, de meses atrás."""
        sol, dia = self.agendada(), timezone.localdate() - timedelta(days=70)
        S.objects.filter(pk=sol.pk).update(data_pagamento_programada=dia)
        with patch("intra.assinaturas.preparar", side_effect=RuntimeError("x")), self.assertLogs("intra", "ERROR"):
            self.rodar("Pagamentos programados.")
        self.assertEqual(timezone.localdate(S.objects.get(pk=sol.pk).pago_em), dia)
        self.rodar()
        self.assertEqual(mail.outbox, [])  # pago há pouco: nem pede de novo, nem lembra
        self.passa(days=1)
        self.assertIn("1 pedida(s) agora.", self.rodar())
        self.assertEqual(len(mail.outbox), 2)
        self.passa(days=8)
        self.rodar()
        self.assertEqual(len([m for m in mail.outbox if "Lembrete" in m.subject]), 2)

    @override_settings(**SEM_COPIA)
    def test_quem_pede_pela_tela_durante_a_fila_nao_gera_outro_email(self):
        um, dois = self.sem_assinar(), self.sem_assinar()
        S.objects.update(pago_em=ha(1))
        pedir = decisoes._pedir_assinaturas

        def no_meio(sol, request):
            if sol.pk == um.pk:
                pedir(dois, request)
            return pedir(sol, request)

        with patch.object(decisoes, "_pedir_assinaturas", no_meio):
            self.rodar()
        self.assertEqual(len(mail.outbox), 4)

    @override_settings(**SEM_COPIA)
    def test_parado_no_meio_do_pagamento_pede_no_dia_seguinte(self):
        for onde in ((decisoes, "_pedir_assinaturas"), (assinaturas, "avisar")):  # antes e depois de guardar o documento
            self.agendada()
            with patch.object(*onde, side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                self.rodar()
        self.rodar()
        self.assertEqual(mail.outbox, [])  # pago há pouco: pode ser alguém pagando agora
        self.passa(days=1)
        self.rodar()
        self.rodar()
        self.assertEqual(len(mail.outbox), 4)
        self.assertNotIn("Lembrete", mail.outbox[0].subject)

    @override_settings(**SEM_COPIA)
    def test_parado_entre_os_emails_lembra_no_dia_seguinte_e_uma_vez_por_dia(self):
        """Ao pagar e no lembrete, antes do primeiro e-mail e entre os dois."""
        for criar, sairam in ((self.agendada, 0), (self.agendada, 1), (self.sem_assinar, 0), (self.sem_assinar, 1)):
            with self.subTest(criar.__name__, sairam=sairam):
                S.objects.all().delete()
                mail.outbox.clear()
                agora = timezone.now()
                with patch("django.utils.timezone.now", return_value=agora) as relogio:
                    sol = criar()
                    if criar == self.sem_assinar:
                        assinaturas.preparar(sol)
                    enviar = [assinaturas.send_mail] * sairam + [KeyboardInterrupt]
                    with patch("intra.assinaturas.send_mail", side_effect=lambda *a: self.ou_para(enviar.pop(0), *a)), \
                            self.assertRaises(KeyboardInterrupt):
                        self.rodar()
                    self.assertEqual(len(mail.outbox), sairam)
                    for horas, total in ((1, 0), (20, 0), (24, 2), (25, 2), (24 * 7, 2), (24 * 8, 4)):
                        relogio.return_value = agora + timedelta(hours=horas)
                        self.rodar()
                        self.assertEqual(len(mail.outbox), sairam + total, f"{horas} horas depois")

    def ou_para(self, enviar, *args):
        if enviar is KeyboardInterrupt:
            raise enviar
        return enviar(*args)

    def test_dois_servidores_nao_mandam_o_mesmo_lembrete(self):
        """O outro chega depois de este pegar o pedido e antes de o e-mail sair."""
        sol, tela, ler = self.sem_assinar(), SemTela(), assinaturas.signatarios

        def no_meio(pedido):
            with patch.object(assinaturas, "signatarios", ler):
                self.assertEqual(lembretes._lembrar_assinatura(sol.pk, tela), (False, set()))
            return ler(pedido)

        with patch.object(assinaturas, "signatarios", no_meio):
            self.assertEqual(lembretes._lembrar_assinatura(sol.pk, tela), (True, set()))
        self.assertEqual(len(mail.outbox), 2)

    def test_lembrete_parado_antes_de_avisar_volta_no_dia_seguinte(self):
        sol = self.sem_assinar()
        with patch.object(assinaturas, "avisar", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            lembretes._lembrar_assinatura(sol.pk, SemTela())
        self.assertFalse(lembretes._sem_assinar().exists())
        self.passa(days=1)
        self.assertTrue(lembretes._sem_assinar().exists())

    def test_sem_ninguem_para_assinar_espera_os_sete_dias(self):
        sol = self.sem_assinar()
        with patch.object(assinaturas, "signatarios", return_value=[]):
            assinaturas.avisar(sol, SemTela())
        self.passa(days=6)
        self.assertFalse(lembretes._sem_assinar().exists())

    @override_settings(**SEM_COPIA)
    def test_email_que_falhou_ao_pagar_sai_no_dia_seguinte(self):
        self.agendada()
        with patch("intra.assinaturas.send_mail", side_effect=OSError("fora")), self.assertLogs("intra", "ERROR"):
            self.rodar("Pagamentos programados.")
        self.passa(hours=23, minutes=59)
        self.rodar()
        self.assertEqual(len(mail.outbox), 2)

    @override_settings(EMAIL_BACKEND="intra.correio.Correio", **SEM_COPIA)
    def test_servidor_de_email_parado_e_tentado_uma_vez_por_tarefa(self):
        for _ in range(4):
            self.agendada()
            self.sem_assinar()
        with patch("django.core.mail.backends.smtp.EmailBackend.open", side_effect=TimeoutError) as abrir, \
                self.assertLogs("intra", "ERROR"):
            self.rodar("Com problema: Pagamentos programados, Lembretes.")
        self.assertEqual(abrir.call_count, 3)  # e uma no teste do servidor, no fim
        self.assertEqual(S.objects.filter(pago=True).count(), 8)

    def test_email_que_falha_so_para_um(self):
        sol = self.sem_assinar()

        def um_so(assunto, texto, de, para):
            if para == [self.chefe.email]:
                raise SMTPRecipientsRefused({para[0]: (550, b"nao")})

        with patch("intra.assinaturas.send_mail", um_so), self.assertLogs("intra", "ERROR") as log:
            self.assertIn(f"1 pedido(s) com e-mail enviado. Algum e-mail não saiu em #{sol.pk}.", self.rodar("Lembretes."))
        self.assertNotIn(self.chefe.email, "".join(log.output))

    def test_email_fora_do_ar(self):
        for n in range(tarefas_do_dia.FALHAS_SEGUIDAS + 2):
            S.objects.filter(pk=self.sem_assinar().pk).update(
                user=get_user_model().objects.create_user(f"p{n}", f"p{n}@example.test")
            )
        with patch("intra.assinaturas.send_mail", side_effect=OSError("fora")) as enviar, self.assertLogs("intra", "ERROR"):
            self.assertIn("0 pedido(s) com e-mail enviado. Algum e-mail não saiu em", self.rodar("Com problema: Lembretes."))
        # Na décima pessoa ele desiste: nove donos, uma vez cada, e o mesmo gestor, três vezes.
        self.assertEqual(enviar.call_count, tarefas_do_dia.FALHAS_SEGUIDAS - 1 + 3)

    def test_quem_nao_tem_como_receber_nao_e_erro(self):
        self.sem_assinar()
        type(self.dono).objects.update(email="")
        self.assertIn("Lembretes: 0 pedido(s)", self.rodar())

    def test_sem_endereco_nao_manda_link_errado_nem_paga(self):
        sol = self.agendada()
        self.sem_assinar()
        for enderecos in ([], ["https://*.exemplo.test"], ["http://localhost:8000"], ["https://localhost.", "https://127.0.0.1", "https://::1", "https://127.1"]):
            with override_settings(CSRF_TRUSTED_ORIGINS=enderecos):
                self.assertIn("DJANGO_CSRF_TRUSTED_ORIGINS", self.rodar("Pagamentos programados, Assinaturas não pedidas, Lembretes."))
        self.assertFalse(S.objects.get(pk=sol.pk).pago)
        self.assertEqual(mail.outbox, [])
        with self.assertRaises(ValueError), override_settings(CSRF_TRUSTED_ORIGINS=[]):
            SemTela()

    def test_o_nome_vem_antes_do_numero(self):
        for enderecos, certo in (
            (["https://localhost", "https://10.0.0.5", "https://certo.example.test"], "https://certo.example.test"),
            (["https://localhost", "https://10.0.0.5"], "https://10.0.0.5"),
            (["https://certo.example.test:8443/login/?a=1"], "https://certo.example.test:8443"),
        ):
            with override_settings(CSRF_TRUSTED_ORIGINS=enderecos):
                self.assertEqual(SemTela().endereco, certo)

    def test_na_demonstracao_nao_roda(self):
        sol = self.agendada()
        with override_settings(DEMO=True):
            self.rodar("Na demonstração")
        self.assertFalse(S.objects.get(pk=sol.pk).pago)

    def test_copia_sem_configurar_ou_pela_metade(self):
        with override_settings(**SEM_COPIA):
            self.assertIn("não está configurada", self.rodar())
        for falta in SEM_COPIA:
            with override_settings(**{falta: SEM_COPIA[falta]}):
                self.assertIn("Defina COPIA_", self.rodar("Com problema: Cópia de segurança."))

    def anexar(self, sol=None, dias=0):
        """Guarda um comprovante. Sem pedido, ele fica sem dono."""
        guarda = ItemReembolso._meta.get_field("anexo").storage
        nome = guarda.save("reembolsos/anexos/nome-da-pessoa.pdf", ContentFile(b"%PDF-1.4"))
        self.addCleanup(FileSystemStorage.delete, guarda, nome)
        os.utime(guarda.path(nome), (time.time() - dias * 86400,) * 2)
        if sol:
            ItemReembolso.objects.filter(solicitacao=sol).update(anexo=nome)
        return guarda, nome

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_arquivo_sem_dono_fica_para_a_limpeza_a_mao(self):
        guarda, solto = self.anexar(dias=3)
        dela = self.anexar(self.vencida())[1]
        self.assertIn("1 arquivo(s) que nenhum pedido usa ficaram", self.rodar())
        self.assertEqual([guarda.exists(nome) for nome in (solto, dela)], [True, False])
        call_command("limpar_dados", confirmar=True, stdout=StringIO())
        self.assertFalse(guarda.exists(solto))

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_arquivo_que_nao_sai_e_erro_sem_o_nome_dele(self):
        guarda, nome = self.anexar(self.vencida())
        with patch.object(type(guarda), "delete", side_effect=PermissionError(nome)), self.assertLogs("intra", "ERROR") as log:
            saida = self.rodar("Com problema: Prazo de guarda.")
        self.assertIn("1 arquivo(s) não foram apagados", saida)
        self.assertNotIn("nome-da-pessoa", saida + "".join(log.output))

    def test_arquivo_do_pedido_que_nao_saiu_conta_uma_vez(self):
        apagar = FileSystemStorage.delete
        for dias, saem_na_segunda in ((3, False), (0, False), (3, True)):  # o de hoje ainda não é visto como sem dono
            with self.subTest(dias=dias, saem_na_segunda=saem_na_segunda):
                (guarda, um), dois = self.anexar(self.vencida(), dias), self.anexar(self.vencida(), dias)[1]
                tentativas = []

                def tirar(armazenamento, nome):
                    tentativas.append(nome)
                    if not saem_na_segunda or tentativas.count(nome) == 1:
                        raise PermissionError(nome)
                    apagar(armazenamento, nome)

                with patch.object(type(guarda), "delete", tirar), self.assertLogs("intra", "ERROR"):
                    if saem_na_segunda:
                        call_command("limpar_dados", confirmar=True, stdout=StringIO())
                    else:
                        with self.assertRaisesMessage(CommandError, "mas 2 arquivo(s) não foram apagados"):
                            call_command("limpar_dados", confirmar=True, stdout=StringIO())
                self.assertEqual(sorted(tentativas), sorted([um, dois] * (2 if dias else 1)))
                self.assertEqual([guarda.exists(nome) for nome in (um, dois)], [not saem_na_segunda] * 2)
                for nome in (um, dois):
                    apagar(guarda, nome)

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_copia_boa_feita_antes_nao_libera_a_limpeza(self):
        call_command("copiar_dados", stdout=StringIO())  # a de outro banco, no mesmo destino, tem a mesma cara
        sol = self.vencida()
        with patch.object(copia, "copiar", side_effect=OSError(28, "cheio")):
            self.rodar("Com problema: Cópia de segurança, Prazo de guarda.")
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_copia_incompleta_nao_libera_a_limpeza(self):
        sol, perdida = self.vencida(), self.sem_assinar()
        ItemReembolso.objects.filter(solicitacao=perdida).update(anexo="reembolsos/anexos/perdido.pdf")
        self.rodar("Com problema: Cópia de segurança, Prazo de guarda.")
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())
        self.rodar(aceitar_faltando=1)
        self.assertFalse(S.objects.filter(pk=sol.pk).exists())

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_banco_sem_conta_nao_apaga_nada(self):
        call_command("copiar_dados", stdout=StringIO())
        guarda, solto = self.anexar(dias=3)
        type(self.dono).objects.all().delete()
        self.rodar("Com problema: Cópia de segurança, Prazo de guarda.")
        self.assertTrue(guarda.exists(solto))
        self.assertEqual(len(copia.listar(copia.destino())), 1)

    @override_settings(**SEM_COPIA)
    def test_quem_nao_tem_como_ser_avisado_aparece_sem_ser_erro(self):
        pago_agora, pago_ontem = self.agendada(), self.sem_assinar()
        S.objects.filter(pk=pago_ontem.pk).update(pago_em=ha(1))
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(email="")
        saida = self.rodar()
        for inicio, sol in (("1 marcado(s) como pago(s).", pago_agora), ("1 pedida(s) agora.", pago_ontem)):
            self.assertIn(
                f"{inicio} Falta assinar, mas alguém está sem conta ativa ou sem e-mail, avise por outro meio: #{sol.pk}.", saida
            )
        self.assertEqual(saida.count("avise por outro meio"), 2)

    @override_settings(**SEM_COPIA)
    def test_um_sem_email_e_a_falha_do_outro_aparecem_juntos(self):
        pago_agora, pago_ontem = self.agendada(), self.sem_assinar()
        S.objects.filter(pk=pago_ontem.pk).update(pago_em=ha(1))
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(email="")
        with patch("intra.assinaturas.send_mail", side_effect=OSError("fora")), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Pagamentos programados, Assinaturas não pedidas.")
        for sol, falha in (
            (pago_agora, "1 marcado(s) como pago(s). Algum e-mail não saiu em"), (pago_ontem, "1 pedida(s) agora. Algum e-mail não saiu em"),
        ):
            self.assertIn(
                f"{falha} #{sol.pk}. Falta assinar, mas alguém está sem conta ativa ou sem e-mail, avise por outro meio: #{sol.pk}.", saida
            )

    @override_settings(**SEM_COPIA)
    def test_assinatura_pedida_sem_o_email_sair_e_erro(self):
        sol = self.sem_assinar()
        S.objects.filter(pk=sol.pk).update(pago_em=ha(1))
        with patch("intra.assinaturas.send_mail", side_effect=OSError("fora")), self.assertLogs("intra", "ERROR"):
            saida = self.rodar("Com problema: Assinaturas não pedidas.")
        self.assertIn(f"1 pedida(s) agora. Algum e-mail não saiu em #{sol.pk}.", saida)
        self.assertNotIn("avise por outro meio", saida)

    @override_settings(**SEM_COPIA)
    def test_uma_sem_email_e_outra_que_recebe_espera_os_sete_dias(self):
        type(self.chefe).objects.filter(pk=self.chefe.pk).update(email="")
        self.sem_assinar()
        self.rodar()
        self.assertEqual(len(mail.outbox), 1)
        self.passa(days=1)
        self.rodar()
        self.assertEqual(len(mail.outbox), 1)

    def test_aviso_que_nao_saiu_vai_para_o_log_sem_o_endereco(self):
        erro = SMTPRecipientsRefused({"dono@example.test": (550, b"nao")})
        with patch("intra.emails.send_mail", side_effect=erro), self.assertLogs("intra", "ERROR") as log:
            self.assertFalse(emails._enviar_texto("Assunto", "texto", ["dono@example.test"]))
        self.assertNotIn("dono@", "".join(log.output))

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_envelope_ja_assinado_so_basta_quando_o_pedido_e_apagado(self):
        sol = self.vencida()
        S.objects.filter(pk=sol.pk).update(envelope_id_docusign="env-9", status_docusign="sent")
        base = "intra.docusign_integration."
        with patch(base + "gerar_token", return_value="t"), patch(base + "_url_envelope", return_value="u"), \
                patch(base + "requests.put", return_value=SimpleNamespace(status_code=400)), \
                patch(base + "consultar_status_envelope", return_value={"status": "completed"}), self.assertLogs("intra"):
            self.assertFalse(assinaturas.cancelar_no_docusign(sol.pk, "env-9"))  # o pedido só mudou: alguém precisa saber
            self.rodar()
        self.assertFalse(S.objects.filter(pk=sol.pk).exists())

    def test_erro_inteiro_so_com_traceback(self):
        with patch.object(lembretes, "_enviar", side_effect=RuntimeError("detalhe")):
            self.assertNotIn("detalhe", self.rodar("Lembretes."))
            self.assertIn("RuntimeError: detalhe", self.rodar("Lembretes.", traceback=True))

    def test_muitos_numeros_dizem_o_total(self):
        self.assertEqual(tarefas_do_dia._numeros([7] * 20).count("#7"), 20)
        self.assertTrue(tarefas_do_dia._numeros([7] * 23).endswith("#7 e outros, 23 no total"))

    @override_settings(LIMPEZA_AUTOMATICA=True, COPIA_DIAS=30)
    def test_copia_vencida_que_nao_sai_avisa_sempre_e_nao_segura_a_limpeza(self):
        velha = f"copia-{timezone.localtime(ha(40)).strftime(copia.DATA_NO_NOME)}-abc123.reeflua"
        open(os.path.join(self.pasta, velha), "wb").close()
        for _ in range(2):
            sol = self.vencida()
            with patch.object(FileSystemStorage, "delete", side_effect=PermissionError), self.assertLogs("intra.copia", "ERROR"):
                self.assertIn("não consegui apagar as vencidas", self.rodar("Com problema: Cópia de segurança. As"))
            self.assertFalse(S.objects.filter(pk=sol.pk).exists())
        self.rodar()
        self.assertNotIn(velha, os.listdir(self.pasta))

    @override_settings(LIMPEZA_AUTOMATICA=True)
    def test_envelope_aberto_que_ficou_no_docusign_e_erro(self):
        sol = self.vencida()
        S.objects.filter(pk=sol.pk).update(envelope_id_docusign="env-9", status_docusign="sent")
        with patch("intra.assinaturas.cancelar_envelope", return_value=False):
            self.assertIn("env-9", self.rodar("Com problema: Prazo de guarda."))

    def test_envelope_que_ja_venceu_no_docusign_nao_e_problema(self):
        base = "intra.docusign_integration."
        for estado, fechou in (("voided", True), ("sent", False), (None, False)):
            with patch(base + "gerar_token", return_value="t"), patch(base + "_url_envelope", return_value="u"), \
                    patch(base + "requests.put", return_value=SimpleNamespace(status_code=400)), \
                    patch(base + "consultar_status_envelope", return_value={"status": estado}), self.assertLogs("intra"):
                self.assertEqual(docusign_integration.cancelar_envelope("env-9"), fechou)

    def test_o_valor_da_variavel_da_limpeza(self):
        for valor, sai in (("", "False"), ("False", "False"), ("True", "True"), ("sim", "ImproperlyConfigured")):
            ambiente = {**os.environ, "LIMPEZA_AUTOMATICA": valor, "DJANGO_DEBUG": "True", "DATABASE_URL": "sqlite:///:memory:"}
            feito = subprocess.run(
                [sys.executable, "-c", "from base import settings; print(settings.LIMPEZA_AUTOMATICA)"],
                env=ambiente, capture_output=True, text=True, cwd=settings.BASE_DIR,
            )
            self.assertIn(sai, feito.stdout + feito.stderr, valor)

    @skipUnlessDBFeature("has_select_for_update")
    def test_conexao_que_cai_nao_leva_as_outras_tarefas(self):
        def cai(*args):
            connection.connection.close()
            raise RuntimeError("caiu")

        with patch.object(lembretes, "_enviar", cai):
            saida = self.rodar("Com problema: Lembretes. As outras")
        self.assertIn("Cópia feita e conferida", saida)
        with patch.object(tarefas_do_dia.Command, "sessoes", cai):  # a última: sobra só soltar a trava
            self.rodar("Com problema: Sessões vencidas. As outras")

    def test_prazo_de_guarda_so_avisa(self):
        sol = self.vencida()
        self.assertIn("1 pedido(s) passaram do prazo", self.rodar())
        self.assertTrue(S.objects.filter(pk=sol.pk).exists())

    def test_diz_quantos_arquivos_nenhum_pedido_usa(self):
        self.assertNotIn("nenhum pedido usa", self.rodar())
        with patch.object(privacidade, "arquivos_sem_dono", return_value=[(None, "a.pdf"), (None, "b.pdf")]):
            saida = self.rodar()
        self.assertIn("nenhum pedido passou do prazo. 2 arquivo(s) que nenhum pedido usa", saida)

    def test_limpeza_ligada_so_apaga_com_copia_feita_agora(self):
        sol = self.vencida()
        with override_settings(LIMPEZA_AUTOMATICA=True):
            with override_settings(**SEM_COPIA):
                self.assertIn("esta execução não fez uma cópia de segurança completa", self.rodar("Com problema: Prazo de guarda."))
            with patch.object(copia, "copiar", side_effect=OSError(28, "cheio")):
                self.rodar("Com problema: Cópia de segurança, Prazo de guarda.")
            self.assertTrue(S.objects.filter(pk=sol.pk).exists())
            self.rodar()
        self.assertFalse(S.objects.filter(pk=sol.pk).exists())

    @skipUnlessDBFeature("has_select_for_update")
    def test_dois_ao_mesmo_tempo_so_um_trabalha(self):
        self.agendada()
        saidas, pagar = [], decisoes.pagar_programados

        def outro():
            try:
                saida = StringIO()
                call_command("tarefas_do_dia", stdout=saida, stderr=saida)
                saidas.append(saida.getvalue())
            finally:
                connection.close()

        def no_meio(*args, **opcoes):
            if not saidas:
                linha = threading.Thread(target=outro)
                linha.start()
                linha.join(30)
            return pagar(*args, **opcoes)

        with patch.object(decisoes, "pagar_programados", no_meio):
            self.rodar()
        self.assertEqual(saidas, ["Outro tarefas_do_dia está rodando. Este não fez nada.\n"])
        self.assertEqual(len(mail.outbox), 2)
        linha = threading.Thread(target=outro)  # em outra conexão, para ver que a trava foi solta
        linha.start()
        linha.join(30)
        self.assertIn("nenhum pedido", saidas[1])
