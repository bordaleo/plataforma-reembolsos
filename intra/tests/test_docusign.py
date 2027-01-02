"""Pedidos que são assinados no DocuSign. Aqui ele é um dublê: nada sai do computador."""
import itertools
import json
import re
import tempfile
import threading
import time
from concurrent.futures import Future
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import requests
from django.core import mail
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection, connections, transaction
from django.test import Client, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from intra import assinaturas, docusign_integration, emails, exportacao, pedido_assinatura, saude
from intra.enderecos import SemTela
from intra.models import HistoricoReembolso, RegraUsuario
from intra.views import consulta

from .base import BaseReembolso, S
from .test_edicao_do_financeiro import Edicao

CHAVE_CONFIGURADA = docusign_integration._obter_private_key


class Resposta:
    def __init__(self, codigo=200, corpo=None):
        self.status_code = codigo
        self.content = corpo if isinstance(corpo, bytes) else json.dumps(corpo).encode()
        self.text = self.content.decode("latin-1")

    def json(self):
        return json.loads(self.content)


class DocusignFalso:
    """Responde como o DocuSign. `regra(verbo, caminho)` troca uma resposta ou levanta um erro."""

    def __init__(self):
        self.envelopes, self.chamadas, self.esperas, self.regra = {}, [], [], None
        self.numeros, self.tokens = itertools.count(1), itertools.count(1)
        self.validade, self.valido = None, None

    def chamar(self, verbo, url, headers=None, json=None, data=None, timeout=None):
        caminho = url.split("/envelopes", 1)[-1].split("?")[0] if "/envelopes" in url else "conta" if "/accounts/" in url else "token"
        self.chamadas.append(f"{verbo} {caminho}")
        self.esperas.append(timeout)
        trocada = self.regra and self.regra(verbo, caminho)
        if trocada:
            return trocada
        if caminho == "token":
            self.valido = f"t{next(self.tokens)}"
            return Resposta(200, {"access_token": self.valido, **({"expires_in": self.validade} if self.validade else {})})
        if headers["Authorization"] != f"Bearer {self.valido}":
            return Resposta(401, {})
        if verbo == "post" and not caminho:
            envelope = f"env-{next(self.numeros)}"
            self.envelopes[envelope] = {"status": "sent", "signers": [
                {c: s[c] for c in ("email", "name", "recipientId", "routingOrder", "clientUserId")}
                | {"status": "sent" if s["routingOrder"] == "1" else "created"}
                for s in json["recipients"]["signers"]
            ]}
            return Resposta(201, {"envelopeId": envelope, "status": "sent"})
        if caminho == "conta":
            return Resposta(200, {"accountName": "Empresa"})
        envelope = self.envelopes.get(re.match(r"/([\w-]+)", caminho)[1])
        if not envelope:
            return Resposta(404, {"errorCode": "ENVELOPE_DOES_NOT_EXIST"})
        if "/documents/" in caminho:
            return Resposta(200, b"%PDF-1.4 do docusign")
        if "/views/" in caminho:
            return Resposta(201, {"url": f"https://docusign.invalid/{json['recipientId']}"})
        if verbo == "put":
            if json.get("status") == "voided":
                envelope["status"] = "voided"
            return Resposta(200, {})
        return Resposta(200, {
            "status": envelope["status"], "signers": envelope["signers"],
            "recipients": {"signers": envelope["signers"]}, "completedDateTime": envelope.get("completedDateTime"),
        })


class EmSequencia:
    """No lugar das linhas de execução da lista: o SQLite dos testes é um por conexão."""

    def __init__(self, **opcoes):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *erro):
        pass

    def submit(self, funcao, *args):
        feito = Future()
        feito.set_result(funcao(*args))
        return feito


class ComDocusign:
    """Para juntar a uma classe de teste: liga o provedor e o dublê."""

    def ligar_docusign(self):
        self.docusign = falso = DocusignFalso()
        ajustes = override_settings(
            ASSINATURA_PROVEDOR="docusign", DOCUSIGN_INTEGRATION_KEY="chave", DOCUSIGN_ACCOUNT_ID="conta",
            CSRF_TRUSTED_ORIGINS=["https://x.example.test"],
        )
        ajustes.enable()
        self.addCleanup(ajustes.disable)
        modulo = docusign_integration
        for troca in (
            *(patch.object(modulo.requests, v, lambda url, _v=v, **o: falso.chamar(_v, url, **o)) for v in ("get", "post", "put")),
            patch.object(modulo, "_obter_private_key", return_value="x"), patch.object(modulo.jwt, "encode", return_value="j"),
            patch.object(pedido_assinatura, "ThreadPoolExecutor", EmSequencia), patch.object(pedido_assinatura, "connection"),
        ):
            troca.start()
            self.addCleanup(troca.stop)

    def enviada(self, **campos):
        """Um pedido pago, com o envelope já no DocuSign."""
        campos = {"pago": True, "status": S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, "gestor": self.chefe,
                  "aprovado_por_gestor": self.chefe, **campos}
        sol = self.aprovada(**campos)
        self.assertEqual(pedido_assinatura._enviar_docusign_para_solicitacao(sol), ("ok", None))
        return sol

    def envelope(self, sol):
        return self.docusign.envelopes[sol.envelope_id_docusign]

    def trocar_email(self, pessoa, email):
        type(pessoa).objects.filter(pk=pessoa.pk).update(email=email)
        pessoa.refresh_from_db()


class BaseDocusign(Edicao, ComDocusign, BaseReembolso):
    def setUp(self):
        super().setUp()
        self.ligar_docusign()

    def ir(self, quem, rota, sol, **opcoes):
        """Abre, ou envia com `post`, uma rota do pedido. `dados`: o que vai no formulário. Os avisos ficam em `avisos`."""
        self.entrar(quem)
        self.client.cookies.pop("messages", None)  # só os avisos desta vez
        verbo = self.client.post if opcoes.pop("post", False) else self.client.get
        with self.captureOnCommitCallbacks(execute=True):
            resposta = verbo(reverse(f"intra:{rota}", args=[sol.pk]), opcoes.get("dados"))
        resposta.avisos = " ".join(str(m) for m in resposta.wsgi_request._messages)
        sol.refresh_from_db()
        return resposta

    def assinar(self, quem, sol):
        return self.ir(quem, "reembolso_assinar", sol)

    def pedir(self, sol, **dados):
        return self.ir(self.financeiro, "reembolso_enviar_docusign", sol, post=True, dados=dados)

    def desfazer_pagamento(self, sol):
        """Outra pessoa do financeiro, pela tela de modificar."""
        outra = Client()
        outra.force_login(self.financeiro)
        outra.post(self.url(sol), self.tela(sol, status_admin="aguardando_pagamento"))
        sol.refresh_from_db()
        self.assertEqual((sol.pago, sol.envelope_id_docusign), (False, ""))

    def vivos(self):
        return [e for e, dados in self.docusign.envelopes.items() if dados["status"] != "voided"]

    def lista(self, quem, endereco="/ultimos-reembolsos/", guardado=False):
        if not guardado:
            cache.clear()
        return self.entrar(quem).get(endereco).content.decode()


class QuemAssinaTest(BaseDocusign):
    def test_so_abre_a_assinatura_quem_e_parte_do_pedido(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "dono.novo@example.test")
        self.trocar_email(self.colega, "dono@example.test")
        self.docusign.chamadas.clear()
        self.assertEqual(self.assinar(self.colega, sol).status_code, 403)
        self.assertEqual(self.docusign.chamadas, [])

    def test_gestor_indicado_so_pelo_email_continua_assinando(self):
        sol = self.enviada()
        S.objects.filter(pk=sol.pk).update(gestor=None, aprovado_por_gestor=None)
        self.assertEqual(self.assinar(self.chefe, sol)["Location"], "https://docusign.invalid/2")
        self.assertEqual(self.assinar(self.outro_gestor, sol).status_code, 403)

    def test_outra_conta_com_o_email_do_gestor_do_pedido_nao_assina_por_ele(self):
        sol = self.enviada()
        self.trocar_email(self.colega, self.chefe.email)
        self.docusign.chamadas.clear()
        self.assertEqual(self.assinar(self.colega, sol).status_code, 403)
        self.assertEqual(self.docusign.chamadas, [])

    def test_quem_pediu_nao_ocupa_o_lugar_do_gestor(self):
        sol = self.enviada(gestor=None, aprovado_por_gestor=None, nome_gestor="chefia@example.test")
        self.envelope(sol)["signers"][0]["status"] = "completed"
        self.trocar_email(self.dono, "chefia@example.test")
        self.assertNotIn("docusign.invalid", self.assinar(self.dono, sol)["Location"])

    def test_com_um_email_so_os_dois_abrem_o_mesmo_lugar(self):
        self.trocar_email(self.chefe, self.dono.email)
        sol = self.enviada()
        for quem in (self.dono, self.chefe):
            self.assertEqual(self.assinar(quem, sol)["Location"], "https://docusign.invalid/1")

    def test_cada_um_abre_a_propria_assinatura(self):
        sol = self.enviada()
        self.assertEqual(self.assinar(self.dono, sol)["Location"], "https://docusign.invalid/1")
        self.assertEqual(self.assinar(self.chefe, sol)["Location"], "https://docusign.invalid/2")


class TrocaDeEmailTest(BaseDocusign):
    def test_envelope_com_email_antigo_sai_e_vai_outro_sem_mexer_no_pagamento(self):
        for quem, numero in ((self.dono, 1), (self.chefe, 2)):
            for envelope_antigo in (False, True):
                with self.subTest(quem.username, envelope_antigo=envelope_antigo):
                    pago_em = timezone.now() - timedelta(days=3)
                    sol = self.enviada(pago_em=pago_em)
                    velho = sol.envelope_id_docusign
                    if envelope_antigo:  # os primeiros não levavam o código que abre a assinatura aqui
                        for signer in self.envelope(sol)["signers"]:
                            signer["clientUserId"] = ""
                    self.trocar_email(quem, f"{quem.username}{velho}@example.test")
                    aviso = f"O e-mail de {quem.username.title()} mudou depois do envio ao DocuSign."

                    self.assertIn(aviso, self.assinar(quem, sol).avisos)
                    lista = self.lista(self.financeiro)
                    self.assertIn(aviso, lista)
                    self.assertIn(reverse("intra:reembolso_enviar_docusign", args=[sol.pk]), lista)
                    self.assertIn(aviso, self.lista(self.dono, "/meus-reembolsos/"))
                    self.assertNotIn(f"/reembolso/{sol.pk}/assinar/", self.lista(self.dono, "/meus-reembolsos/"))
                    detalhe = self.ir(self.financeiro, "reembolso_detalhe_gestor_json", sol).json()
                    self.assertIn(aviso, detalhe["status_docusign"]["aviso"])

                    self.assertIn("foi avisado", self.pedir(sol).avisos)
                    self.assertNotEqual(sol.envelope_id_docusign, velho)
                    self.assertEqual(self.docusign.envelopes[velho]["status"], "voided")
                    self.assertEqual((sol.pago, sol.pago_em, sol.status), (True, pago_em, S.STATUS_PAGO_AGUARDANDO_ASSINATURAS))
                    registro = sol.historico.get(acao="Documento substituído")
                    self.assertIn(aviso, registro.descricao)
                    self.assertEqual(self.assinar(quem, sol)["Location"], f"https://docusign.invalid/{numero}")
                    self.assertNotIn("mudou depois do envio", self.lista(self.financeiro))
                    sol.delete()  # a próxima troca de e-mail não é com este pedido

    def test_quem_ja_assinou_e_avisado_de_que_assina_de_novo(self):
        sol = self.enviada()
        self.envelope(sol)["signers"][0]["status"] = "completed"
        self.trocar_email(self.chefe, "nova@example.test")
        self.assertIn("Já assinou e precisará assinar de novo: Dono.", self.lista(self.financeiro))
        self.assertIn("precisa assinar de novo: Dono.", self.pedir(sol).avisos)
        self.assertEqual([s["status"] for s in self.envelope(sol)["signers"]], ["sent", "created"])

    def test_troca_de_quem_ja_assinou_nao_pede_nada(self):
        sol = self.enviada()
        self.envelope(sol)["signers"][0]["status"] = "completed"
        self.trocar_email(self.dono, "novo@example.test")
        self.assertNotIn("mudou depois do envio", self.lista(self.financeiro))
        self.assertIn("já possui", self.pedir(sol).avisos)
        self.assertEqual(self.assinar(self.chefe, sol)["Location"], "https://docusign.invalid/2")

    def test_duas_pessoas_que_eram_um_email_so_ganham_um_lugar_cada(self):
        self.trocar_email(self.chefe, self.dono.email)
        sol = self.enviada()
        self.assertEqual(len(self.envelope(sol)["signers"]), 1)
        self.assertNotIn("mudou depois do envio", self.lista(self.financeiro))
        self.trocar_email(self.chefe, "chefe@example.test")
        self.assertIn("O e-mail de Chefe mudou", self.assinar(self.dono, sol).avisos)
        self.pedir(sol)
        self.assertEqual(len(self.envelope(sol)["signers"]), 2)

    def test_o_aviso_cita_so_quem_mudou(self):
        self.trocar_email(self.chefe, self.dono.email)
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.assertIn("O e-mail de Dono mudou", self.assinar(self.dono, sol).avisos)

    def test_o_aviso_diz_o_nome_repetido_uma_vez(self):
        for conta in (self.dono, self.chefe):
            type(conta.perfil_solicitante).objects.filter(user=conta).update(nome_solicitante="Ana Lima")
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.trocar_email(self.chefe, "nova@example.test")
        self.assertIn("O e-mail de Ana Lima mudou", self.assinar(self.dono, sol).avisos)

    def test_troca_concluida_por_outra_pessoa_durante_a_consulta_fica_como_esta(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)

        def trocar(verbo, caminho):
            if (verbo, caminho) == ("get", "/env-1"):
                self.docusign.regra = None
                pessoa = Client()
                pessoa.force_login(outra)
                pessoa.post(reverse("intra:reembolso_enviar_docusign", args=[sol.pk]))

        self.docusign.regra = trocar
        self.assertIn("já possui", self.pedir(sol).avisos)
        self.assertEqual((sol.envelope_id_docusign, self.vivos()), ("env-2", ["env-2"]))
        self.assertEqual(sol.historico.get(acao="Documento substituído").usuario, outra)

    def test_sem_a_confirmacao_do_cancelamento_nao_vai_outro(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.docusign.regra = lambda verbo, caminho: Resposta(500, {}) if verbo == "put" else None
        self.assertIn("não confirmou o cancelamento", self.pedir(sol).avisos)
        self.assertEqual((sol.envelope_id_docusign, list(self.docusign.envelopes)), ("env-1", ["env-1"]))
        self.assertFalse(sol.historico.exists())
        self.docusign.regra = None
        self.pedir(sol)
        self.assertEqual(sol.envelope_id_docusign, "env-2")

    def test_sem_resposta_do_docusign_nada_muda(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.docusign.regra = lambda verbo, caminho: Resposta(503, {})
        self.assertIn("não respondeu", self.pedir(sol).avisos)
        self.assertEqual(sol.envelope_id_docusign, "env-1")

    def test_sem_email_de_quem_pediu_o_envelope_fica(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "")
        self.trocar_email(self.chefe, "nova@example.test")
        self.pedir(sol)
        self.assertEqual((sol.envelope_id_docusign, self.envelope(sol)["status"]), ("env-1", "sent"))

    def test_envelope_que_todos_acabaram_de_assinar_conclui_em_vez_de_sair(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.envelope(sol)["status"] = "completed"
        self.assertIn("foi concluída", self.pedir(sol).avisos)
        self.assertEqual((sol.concluido, sol.envelope_id_docusign), (True, "env-1"))

    def test_pagamento_desfeito_durante_a_consulta_avisa_e_nao_manda_outro(self):
        for situacao, dados in (("sent", {}), ("declined", {}), ("sumiu", {}), ("sumiu", {"envelope": True})):
            with self.subTest(situacao, **dados):
                sol = self.enviada()
                velho = sol.envelope_id_docusign
                self.trocar_email(self.dono, f"novo{velho}@example.test")
                if situacao == "sumiu":
                    del self.docusign.envelopes[velho]
                else:
                    self.docusign.envelopes[velho]["status"] = situacao
                numeros = set(self.docusign.envelopes)

                def desfazer(verbo, caminho):
                    if (verbo, caminho) == ("get", "conta" if situacao == "sumiu" else f"/{velho}"):
                        self.docusign.regra = None
                        self.desfazer_pagamento(sol)

                self.docusign.regra = desfazer
                resposta = self.pedir(sol, **({"envelope": velho} if dados else {}))
                self.assertEqual(resposta.status_code, 302)
                self.assertEqual(
                    resposta.avisos, f"O pagamento da solicitação #{sol.pk} foi desfeito. Nenhum documento novo foi enviado.",
                )
                self.assertEqual((sol.pago, sol.envelope_id_docusign, set(self.docusign.envelopes)), (False, "", numeros))

    def test_reenviar_depois_de_todos_assinarem_diz_que_ja_assinaram(self):
        sol = self.enviada()
        self.lista(self.financeiro)  # deixa guardada a resposta de antes
        self.envelope(sol)["status"] = "completed"
        avisos = self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True).avisos
        self.assertEqual(avisos, f"Todos já assinaram a solicitação #{sol.pk}. Não há o que reenviar.")
        self.assertTrue(sol.concluido)
        self.assertFalse([c for c in self.docusign.chamadas if c.startswith("put")])

    def test_reenviar_confere_o_pedido_de_novo_depois_da_consulta(self):
        for situacao in ("sent", "completed"):
            for muda in (self.desfazer_pagamento, lambda sol: S.objects.filter(pk=sol.pk).update(envelope_id_docusign="outro")):
                with self.subTest(situacao, muda=muda):
                    sol = self.enviada()
                    self.envelope(sol)["status"] = situacao

                    def no_meio(verbo, caminho):
                        if verbo == "get":
                            self.docusign.regra = None
                            muda(sol)

                    self.docusign.regra = no_meio
                    with patch("intra.views.pagamento.reenviar_envelope_docusign") as reenviar:
                        avisos = self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True).avisos
                    self.assertIn("Nada foi reenviado", avisos)
                    reenviar.assert_not_called()

    def test_reenviar_diz_que_o_email_mudou_em_vez_de_mandar_ao_antigo(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.assertIn("mudou depois do envio", self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True).avisos)
        self.assertFalse([c for c in self.docusign.chamadas if c.startswith("put")])

    def test_reenviar_sem_resposta_do_docusign_nao_reenvia(self):
        for situacao in ("sent", None):
            for guardada in (False, True):
                with self.subTest(situacao, guardada=guardada):
                    sol = self.enviada()
                    cache.clear()
                    if guardada:
                        pedido_assinatura._get_status_assinatura_docusign(sol)
                    S.objects.filter(pk=sol.pk).update(status_docusign=situacao)
                    self.docusign.chamadas.clear()
                    self.docusign.regra = lambda verbo, caminho: Resposta(503, {}) if verbo == "get" else None
                    avisos = self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True).avisos
                    self.docusign.regra = None
                    self.assertEqual(
                        avisos, "O DocuSign não respondeu agora. Nada foi reenviado. Tente de novo em alguns minutos.",
                    )
                    self.assertEqual([c for c in self.docusign.chamadas if "token" not in c], [f"get /{sol.envelope_id_docusign}"])

    def test_reenviar_sem_resposta_diz_antes_o_que_ja_se_sabe_do_pedido(self):
        for codigo, campos, aviso in (
            (503, {"concluido": True}, "Todos já assinaram"), (404, {}, "O DocuSign não encontrou o documento"),
        ):
            with self.subTest(codigo):
                sol = self.enviada()
                S.objects.filter(pk=sol.pk).update(**campos)
                self.docusign.regra = lambda verbo, caminho: Resposta(codigo, {}) if verbo == "get" else None
                avisos = self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True).avisos
                self.docusign.regra = None
                self.assertIn(aviso, avisos)
                self.assertNotIn("não respondeu", avisos)

    def test_so_o_financeiro_pede_outro(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        for quem in (self.dono, self.chefe, self.colega):
            self.assertEqual(self.ir(quem, "reembolso_enviar_docusign", sol, post=True).status_code, 403)
        self.assertEqual(sol.envelope_id_docusign, "env-1")


class TempoTest(BaseDocusign):
    def relogio(self, por_chamada):
        """Cada resposta do dublê adianta o relógio do módulo."""
        agora = [1000.0]
        troca = patch.object(docusign_integration.time, "monotonic", lambda: agora[0])
        troca.start()
        self.addCleanup(troca.stop)
        self.addCleanup(docusign_integration._token.clear)

        def passar(verbo, caminho):
            agora[0] += por_chamada
            return self.outra_regra(verbo, caminho)

        self.outra_regra = lambda verbo, caminho: None
        self.docusign.regra = passar
        return agora

    def test_as_esperas_de_uma_pagina_cabem_num_prazo_so(self):
        sol = self.enviada()
        agora = self.relogio(9)
        self.docusign.esperas.clear()
        aviso = self.assinar(self.chefe, sol).avisos
        self.assertIn("Não foi possível abrir a assinatura agora. Tente de novo em alguns minutos.", aviso)
        self.assertEqual(self.docusign.esperas, [(5, 20), (5, 16), (5, 7)])
        self.assertEqual(agora[0], 1027)

    def test_pedir_de_novo_divide_o_prazo_e_o_envio_fica_com_a_espera_inteira(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        self.relogio(4)
        self.docusign.esperas.clear()
        self.docusign.chamadas.clear()
        self.pedir(sol)
        self.assertEqual(
            list(zip(self.docusign.chamadas, self.docusign.esperas)),
            [("post token", (5, 20)), ("get /env-1", (5, 20)), ("post token", (5, 17)), ("put /env-1", (5, 13)),
             ("post token", (5, 10)), ("post ", 20)],
        )

    def test_reenviar_divide_o_prazo_com_a_consulta(self):
        sol = self.enviada()
        self.relogio(6)
        cache.clear()
        self.docusign.esperas.clear()
        self.ir(self.financeiro, "reembolso_reenviar_docusign", sol, post=True)
        self.assertEqual(self.docusign.esperas, [(5, 20), (5, 19), (5, 13), (5, 7)])

    def test_documento_feito_na_hora_conta_o_tempo_do_docusign(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        for modulo, fazer in (
            (consulta, lambda: self.ir(self.dono, "reembolso_pdf", sol)), (pedido_assinatura, lambda: self.pedir(sol)),
        ):
            with self.subTest(modulo.__name__):
                agora = self.relogio(4)
                comeco = agora[0]
                self.outra_regra = lambda verbo, caminho: Resposta(503, {}) if "/documents/" in caminho else None
                with patch.object(modulo, "gerar_pdf", wraps=modulo.gerar_pdf) as gerar:
                    fazer()
                self.assertGreater(agora[0], comeco)
                self.assertEqual(gerar.call_args.kwargs["comeco"], comeco)

    def test_token_serve_ate_perto_de_vencer(self):
        agora = self.relogio(0)
        self.docusign.validade = 3600
        gerar = docusign_integration.gerar_token
        self.assertEqual([gerar(), gerar()], ["t1", "t1"])
        agora[0] += 3299
        self.assertEqual(gerar(), "t1")
        agora[0] += 1
        self.assertEqual(gerar(), "t2")
        self.assertEqual(gerar(novo=True), "t3")
        with override_settings(DOCUSIGN_USER_ID="outra conta"):
            self.assertEqual(gerar(), "t4")

    def test_token_recusado_e_trocado(self):
        sol = self.enviada()
        self.relogio(0)
        self.docusign.validade = 3600
        docusign_integration.gerar_token()
        self.docusign.valido = "outro"  # o DocuSign deixou de aceitar o que está guardado
        self.assertEqual(self.assinar(self.dono, sol)["Location"], "https://docusign.invalid/1")
        self.assertEqual(docusign_integration.gerar_token(), self.docusign.valido)

    def test_envio_nao_se_repete_sozinho(self):
        for falha in (requests.ReadTimeout("x"), Resposta(401, {}), Resposta(500, {})):
            with self.subTest(falha):
                sol = self.aprovada(pago=True, aprovado_por_gestor=self.chefe)
                self.docusign.chamadas.clear()

                def falhar(verbo, caminho, falha=falha):
                    if (verbo, caminho) != ("post", ""):
                        return None
                    if isinstance(falha, Exception):
                        raise falha
                    return falha

                self.docusign.regra = falhar
                self.assertEqual(pedido_assinatura._enviar_docusign_para_solicitacao(sol)[0], "error")
                self.assertEqual(self.docusign.chamadas.count("post "), 1)


class RespostaEstranhaTest(BaseDocusign):
    def pagar(self, corpo):
        sol = self.aprovada(aprovado_por_gestor=self.chefe, gestor=self.chefe)
        self.docusign.regra = lambda verbo, caminho: Resposta(201, corpo) if (verbo, caminho) == ("post", "") else None
        self.entrar(self.financeiro)
        resposta = self.client.post(reverse("intra:reembolso_marcar_pago", args=[sol.pk]), {"versoes": self.versoes(sol)})
        sol.refresh_from_db()
        return sol, " ".join(str(m) for m in resposta.wsgi_request._messages)

    def test_sem_o_numero_do_envelope_o_pedido_de_assinatura_falhou(self):
        for corpo in ({"status": "sent"}, {"envelopeId": None}, {"envelopeId": " "}, {"envelopeId": 7}, [], b"<html>"):
            with self.subTest(corpo):
                sol, aviso = self.pagar(corpo)
                self.assertTrue(sol.pago)
                self.assertFalse(sol.envelope_id_docusign)
                self.assertIn("o pedido de assinatura falhou: o DocuSign respondeu sem o número do envelope", aviso)
                self.assertIn("confira lá antes de pedir de novo", aviso)
                self.assertIn("sem o número do envelope", sol.historico.get(acao="Pedido de assinatura falhou").descricao)

    def test_texto_tecnico_nao_vai_para_a_tela_nem_para_o_historico(self):
        with patch.object(pedido_assinatura, "gerar_pdf", side_effect=AttributeError("'list' object")):
            sol, aviso = self.pagar({})
        self.assertIn("não foi possível enviar o documento ao DocuSign", aviso)
        self.assertNotIn("object", aviso + sol.historico.get(acao="Pedido de assinatura falhou").descricao)


class DocumentoTest(BaseDocusign):
    def pdf(self, sol, resposta=None):
        self.docusign.regra = lambda verbo, caminho: resposta if "/documents/" in caminho else None
        return self.ir(self.dono, "reembolso_pdf", sol)

    def test_nome_de_assinado_so_com_todas_as_assinaturas(self):
        sol = self.enviada()
        self.assertNotIn("_assinado", self.pdf(sol)["Content-Disposition"])
        S.objects.filter(pk=sol.pk).update(status_docusign="completed", concluido=True, status=S.STATUS_CONCLUIDO)
        feito = self.pdf(sol)
        self.assertIn("_assinado", feito["Content-Disposition"])
        self.assertEqual(feito.content, b"%PDF-1.4 do docusign")

    def test_concluido_sem_o_documento_assinado_diz_para_tentar_depois(self):
        sol = self.enviada()
        estranhas = (Resposta(503, {}), Resposta(200, b"<html>manutencao"), Resposta(200, b""))
        for resposta in estranhas:
            with self.subTest("em andamento", corpo=resposta.content):
                feito = self.pdf(sol, resposta)
                self.assertTrue(feito.content.startswith(b"%PDF"))
                self.assertNotIn("_assinado", feito["Content-Disposition"])
        S.objects.filter(pk=sol.pk).update(status_docusign="completed", concluido=True, status=S.STATUS_CONCLUIDO)
        for resposta in estranhas:
            with self.subTest("concluído", corpo=resposta.content):
                feito = self.pdf(sol, resposta)
                self.assertEqual(feito.status_code, 503)
                self.assertIn("não abriu agora. Tente de novo em alguns minutos.", feito.content.decode())

    def test_concluido_que_nao_abre_por_aqui_diz_para_procurar_na_conta(self):
        sol = self.enviada()
        S.objects.filter(pk=sol.pk).update(status_docusign="completed", concluido=True, status=S.STATUS_CONCLUIDO)

        def conferir(resposta=None):
            feito = self.pdf(sol, resposta)
            self.assertEqual(feito.status_code, 503)
            self.assertIn("Procure na conta do DocuSign o envelope env-1.", feito.content.decode())
            self.assertNotIn("Tente de novo", feito.content.decode())

        for codigo in (400, 404):
            with self.subTest(codigo):
                conferir(Resposta(codigo, {}))
        with self.subTest("sem o número da integração"), override_settings(DOCUSIGN_INTEGRATION_KEY=""):
            conferir()
        with self.subTest("sem a chave privada"), patch.dict("os.environ", {"DOCUSIGN_PRIVATE_KEY": ""}), \
                patch.object(docusign_integration, "_obter_private_key", CHAVE_CONFIGURADA):
            conferir()


class ConsultasDaListaTest(BaseDocusign):
    def test_mais_pedidos_nao_leem_de_novo_quem_assina(self):
        """Só as consultas de contas e perfis: gravar a situação de cada envelope ainda é por pedido."""
        for quem, endereco in (
            (self.financeiro, "/ultimos-reembolsos/"), (self.chefe, "/ultimos-reembolsos-gestor/"), (self.dono, "/meus-reembolsos/"),
        ):
            S.objects.all().delete()  # a página mostra dez
            vezes = []
            for _ in range(2):
                self.enviada()
                self.enviada(aprovado_por_gestor=None) if quem != self.chefe else self.enviada()
                self.lista(quem, endereco)  # a primeira vez do dia grava o que não se repete
                with CaptureQueriesContext(connection) as feitas:
                    self.assertIn("Falta:", self.lista(quem, endereco))
                vezes.append(sum(
                    c["sql"].startswith("SELECT") and ('FROM "auth_user"' in c["sql"] or 'FROM "intra_perfilsolicitante"' in c["sql"])
                    for c in feitas
                ))
            with self.subTest(endereco):
                self.assertEqual(vezes[0], vezes[1])


class ExportacaoTest(ComDocusign, TransactionTestCase):
    """A exportação abre a própria transação."""

    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        BaseReembolso.setUp(self)
        self.ligar_docusign()

    def test_exportacao_leva_os_outros_quando_um_nao_e_pdf(self):
        pedidos = [self.enviada() for _ in range(6)]
        self.docusign.regra = lambda verbo, caminho: (
            Resposta(200, b"<html>") if "/documents/" in caminho and not caminho.startswith("/env-6/") else None
        )
        with tempfile.TemporaryDirectory() as pasta:
            destino = Path(pasta) / "saida"
            exportacao.exportar(destino)
            saiu = [p.name for p in (destino / "documentos").glob("*-docusign.pdf")]
        self.assertEqual(saiu, [f"pedido-{pedidos[-1].pk}-docusign.pdf"])


class InterrompidoTest(BaseDocusign):
    def rodar(self):
        mail.outbox.clear()
        saida = StringIO()
        try:
            call_command("tarefas_do_dia", stdout=saida, stderr=saida)
        except CommandError as erro:
            saida.write(str(erro))
        return [carta for carta in mail.outbox if "Falta assinar" in carta.subject], saida.getvalue()

    def test_historico_e_aviso_saem_uma_vez(self):
        for status, o_que_houve in (("declined", "foi recusado"), ("voided", "foi cancelado ou venceu")):
            with self.subTest(status):
                sol = self.enviada()
                self.envelope(sol)["status"] = status
                mail.outbox.clear()
                for quem, endereco in ((self.financeiro, "/ultimos-reembolsos/"), (self.dono, "/meus-reembolsos/")) * 2:
                    tela = self.lista(quem, endereco)
                    self.assertIn(f"O documento {o_que_houve} no DocuSign.", tela)
                    self.assertNotIn("Falta: ", tela)
                    self.assertNotIn(f"/reembolso/{sol.pk}/assinar/", tela)
                self.assertEqual(mail.outbox, [])  # abrir a lista não espera o servidor de e-mail
                self.assertIn("quem já tinha assinado o antigo precisará assinar de novo", self.lista(self.financeiro))
                registro = sol.historico.get(acao="Assinatura interrompida no DocuSign")
                self.assertIn(f"{sol.envelope_id_docusign} {o_que_houve}", registro.descricao)

                cartas, _ = self.rodar()
                self.assertEqual([c.to for c in cartas], [[self.financeiro.email]])
                self.assertIn(f"#{sol.pk}", cartas[0].subject)
                self.assertIn(o_que_houve, cartas[0].body)
                self.assertEqual(self.rodar()[0], [])

                self.pedir(sol)
                self.assertEqual(sol.status_docusign, "sent")
                self.assertEqual(self.rodar()[0], [])
                self.envelope(sol)["status"] = "declined"  # o novo também: é outra notícia
                self.assertEqual(len(self.rodar()[0]), 1)
                S.objects.filter(pk=sol.pk).update(pago=False)

    def test_aviso_que_nao_saiu_tenta_de_novo(self):
        sol = self.enviada()
        self.envelope(sol)["status"] = "declined"
        with patch("intra.emails.send_mail", side_effect=OSError), self.assertLogs("intra", "ERROR"):
            saida = self.rodar()[1]
        self.assertIn(f"o aviso ao financeiro não saiu: #{sol.pk}", saida)
        self.assertIn("Com problema: DocuSign.", saida)
        self.assertNotIn("DocuSign", saude.problemas())  # depende de alguém, e não do sistema
        self.assertEqual(len(self.rodar()[0]), 1)

    def test_cancelado_pelo_proprio_sistema_nao_avisa(self):
        sol = self.enviada()
        antes = S.objects.get(pk=sol.pk)
        self.trocar_email(self.dono, "novo@example.test")
        self.pedir(sol)
        # Uma lista aberta antes da troca recebe agora a resposta do envelope antigo.
        pedido_assinatura._get_status_assinatura_docusign(antes, use_cache=False)
        self.assertEqual(antes.status_docusign, "voided")
        sol.refresh_from_db()
        self.assertEqual(sol.status_docusign, "sent")
        self.assertFalse(sol.historico.filter(acao="Assinatura interrompida no DocuSign").exists())
        self.assertEqual(self.rodar()[0], [])

    def test_resposta_mais_antiga_nao_reabre_o_que_terminou(self):
        sol = self.enviada()
        velho = S.objects.get(pk=sol.pk)
        pedido_assinatura._guardar_status_docusign(S.objects.get(pk=sol.pk), "declined")
        pedido_assinatura._guardar_status_docusign(velho, "delivered")
        sol.refresh_from_db()
        self.assertEqual(sol.status_docusign, "declined")


class RespostaGuardadaTest(BaseDocusign):
    rodar = InterrompidoTest.rodar

    def consultar(self, sol, guardada=True, depois=0):
        """Uma consulta feita `depois` de tantos segundos."""
        with patch("time.time", return_value=self.agora + depois):
            return pedido_assinatura._get_status_assinatura_docusign(S.objects.get(pk=sol.pk), use_cache=guardada)

    def setUp(self):
        super().setUp()
        cache.clear()
        self.agora = time.time()

    def fora(self, codigo=503):
        self.docusign.regra = lambda verbo, caminho: Resposta(codigo, {}) if verbo == "get" else None

    def test_falha_passageira_nao_tira_a_resposta_boa_nem_aumenta_o_prazo_dela(self):
        sol = self.enviada()
        boa = self.consultar(sol)
        self.fora()
        for depois in (100, 200, 290):
            self.assertTrue(self.consultar(sol, guardada=False, depois=depois)["sem_resposta"])  # quem pergunta fica sabendo
            self.assertEqual(self.consultar(sol, depois=depois), boa)
        self.assertTrue(self.consultar(sol, depois=301)["sem_resposta"])

    def test_sem_resposta_boa_a_falha_fica_guardada_por_um_minuto(self):
        sol = self.enviada()
        self.fora()
        self.consultar(sol)
        self.docusign.regra = None
        self.assertTrue(self.consultar(sol, depois=59)["sem_resposta"])
        self.assertEqual(len(self.consultar(sol, depois=61)["signers"]), 2)

    def test_a_resposta_nova_entra_no_lugar_da_falha(self):
        sol = self.enviada()
        self.fora()
        self.consultar(sol)
        self.docusign.regra = None
        boa = self.consultar(sol, guardada=False)
        self.assertEqual((len(boa["signers"]), self.consultar(sol)), (2, boa))

    def test_nao_ser_encontrado_entra_no_lugar_da_resposta_boa(self):
        sol = self.enviada()
        self.consultar(sol)
        self.fora(404)
        self.consultar(sol, guardada=False)
        self.assertTrue(self.consultar(sol)["nao_achado"])

    def test_a_tarefa_do_dia_e_a_saude_nao_usam_a_resposta_guardada(self):
        for _ in range(3):
            pedido_assinatura._get_status_assinatura_docusign(self.enviada())
        self.fora()
        self.assertIn("os outros ficaram para a próxima vez", self.rodar()[1])
        self.assertIn("DocuSign", saude.problemas())


class NaoAchadoTest(BaseDocusign):
    """O DocuSign responde que o envelope do pedido não existe."""

    rodar, relogio = InterrompidoTest.rodar, TempoTest.relogio
    PERGUNTA = (
        "O DocuSign não encontrou o documento deste pedido. Confira se a conta é a mesma de quando ele foi enviado. "
        "Pedir de novo cria outro documento."
    )

    def sumida(self, **campos):
        sol = self.enviada(**campos)
        del self.docusign.envelopes[sol.envelope_id_docusign]
        self.docusign.chamadas.clear()
        return sol

    def conta_fechada(self, resposta):
        def regra(verbo, caminho):
            if caminho != "conta":
                return None
            if isinstance(resposta, Exception):
                raise resposta
            return resposta

        self.docusign.regra = regra

    def test_com_a_conta_certa_pergunta_antes_e_manda_outro_so_com_a_confirmacao(self):
        pago_em = timezone.now() - timedelta(days=3)
        sol = self.sumida(pago_em=pago_em)
        for _ in range(2):  # perguntar de novo não muda nada
            tela = self.pedir(sol)
            self.assertContains(tela, self.PERGUNTA)
            self.assertContains(tela, '<input type="hidden" name="envelope" value="env-1">')
            self.assertContains(tela, "Quem já tinha assinado o antigo precisará assinar de novo.")
            self.assertEqual((sol.envelope_id_docusign, self.docusign.envelopes), ("env-1", {}))
            self.assertFalse(sol.historico.exists())
        self.docusign.chamadas.clear()
        self.assertIn("foi avisado", self.pedir(sol, envelope="env-1").avisos)
        self.assertEqual((sol.envelope_id_docusign, sol.status_docusign), ("env-2", "sent"))
        self.assertEqual((sol.pago, sol.pago_em, sol.status), (True, pago_em, S.STATUS_PAGO_AGUARDANDO_ASSINATURAS))
        registro = sol.historico.get()  # nada sobre cancelar: lá não há o que cancelar
        self.assertEqual((registro.acao, registro.usuario), ("Documento substituído", self.financeiro))
        self.assertIn("o financeiro confirmou o pedido de outro documento", registro.descricao)
        self.assertIn("Envelope do DocuSign: env-1.", registro.descricao)
        self.assertFalse([c for c in self.docusign.chamadas if c.startswith("put")])

    def test_repetir_a_confirmacao_nao_troca_o_documento_novo(self):
        sol = self.sumida()
        self.pedir(sol, envelope="env-1")
        self.assertIn("mudou depois da sua confirmação", self.pedir(sol, envelope="env-1").avisos)
        self.assertEqual((sol.envelope_id_docusign, list(self.docusign.envelopes)), ("env-2", ["env-2"]))
        del self.docusign.envelopes["env-2"]  # o segundo também sumiu: é outra pergunta
        self.assertIn("mudou depois da sua confirmação", self.pedir(sol, envelope="env-1").avisos)
        self.assertEqual(sol.envelope_id_docusign, "env-2")

    def test_confirmacao_sem_envelope_no_pedido_nao_envia(self):
        sol = self.sumida()
        S.objects.filter(pk=sol.pk).update(envelope_id_docusign="")
        self.assertIn("mudou depois da sua confirmação", self.pedir(sol, envelope="env-1").avisos)
        self.assertEqual(self.docusign.envelopes, {})

    def test_sem_a_conta_confirmada_nada_muda(self):
        sol = self.sumida()
        sem_a_conta = (b"<html>Entrar</html>", {}, [], {"errorCode": "X", "accountName": "Empresa"})
        for resposta in (
            *(Resposta(codigo, {}) for codigo in (401, 403, 404, 503)), requests.ReadTimeout("x"),
            *(Resposta(200, corpo) for corpo in sem_a_conta),
        ):
            for dados in ({}, {"envelope": "env-1"}):
                with self.subTest(resposta, **dados):
                    self.conta_fechada(resposta)
                    aviso = self.pedir(sol, **dados).avisos
                    self.assertIn("nem confirmou a conta configurada aqui. Nada mudou.", aviso)
                    self.assertEqual((sol.envelope_id_docusign, self.docusign.envelopes), ("env-1", {}))
                    self.assertFalse(sol.historico.exists())
        self.docusign.regra = None
        with override_settings(DOCUSIGN_ACCOUNT_ID=""):
            self.assertIn("nem confirmou a conta", self.pedir(sol, envelope="env-1").avisos)
            self.assertEqual(sol.envelope_id_docusign, "env-1")

    def test_a_conta_vale_pelo_nome_ou_pelo_numero(self):
        for campo in ("accountName", "accountIdGuid"):
            with self.subTest(campo):
                self.conta_fechada(Resposta(200, {campo: "x"}))
                self.assertTrue(docusign_integration.conta_confere())

    def test_outro_erro_na_consulta_nao_pergunta_nem_troca(self):
        sol = self.enviada()
        for codigo in (400, 500):
            with self.subTest(codigo):
                self.docusign.regra = lambda verbo, caminho: Resposta(codigo, {}) if caminho == "/env-1" else None
                self.assertIn("não respondeu sobre ele", self.pedir(sol, envelope="env-1").avisos)
                self.assertEqual(sol.envelope_id_docusign, "env-1")

    def test_envelope_que_voltou_a_ser_achado_fica(self):
        sol = self.enviada()
        self.assertIn("já possui", self.pedir(sol, envelope="env-1").avisos)
        self.assertEqual((sol.envelope_id_docusign, self.envelope(sol)["status"]), ("env-1", "sent"))

    def test_o_que_mudou_durante_a_consulta_fica_como_esta(self):
        trocado = ({"envelope_id_docusign": "outro"}, {"envelope_id_docusign": ""})
        for campos in (*trocado, {"status_docusign": "completed"}, {"concluido": True}):
            with self.subTest(**campos):
                sol = self.sumida()
                velho, antes = sol.envelope_id_docusign, dict(self.docusign.envelopes)

                def mudar(verbo, caminho):
                    if caminho == "conta":
                        S.objects.filter(pk=sol.pk).update(**campos)

                self.docusign.regra = mudar
                self.assertEqual("mudou depois da sua confirmação" in self.pedir(sol, envelope=velho).avisos, campos in trocado)
                self.assertEqual(sol.envelope_id_docusign, campos.get("envelope_id_docusign", velho))
                self.assertEqual(self.docusign.envelopes, antes)
                self.assertFalse(sol.historico.filter(acao="Documento substituído").exists())

    def test_assinado_por_todos_nunca_sai(self):
        sol = self.sumida()
        S.objects.filter(pk=sol.pk).update(status_docusign="completed")
        for dados in ({}, {"envelope": "env-1"}):
            self.assertIn("não respondeu sobre ele", self.pedir(sol, **dados).avisos)
        self.assertEqual((sol.envelope_id_docusign, self.docusign.envelopes), ("env-1", {}))

    def test_so_o_financeiro_confirma(self):
        sol = self.sumida()
        for quem in (self.dono, self.chefe, self.outro_gestor, self.colega):
            resposta = self.ir(quem, "reembolso_enviar_docusign", sol, post=True, dados={"envelope": "env-1"})
            self.assertEqual(resposta.status_code, 403)
        self.client.logout()
        endereco = reverse("intra:reembolso_enviar_docusign", args=[sol.pk])
        self.assertEqual(self.client.post(endereco, {"envelope": "env-1"}).status_code, 302)
        self.entrar(self.financeiro).get(endereco, {"envelope": "env-1"})
        sol.refresh_from_db()
        self.assertEqual((sol.envelope_id_docusign, self.docusign.chamadas), ("env-1", []))

    def test_a_lista_oferece_pedir_de_novo_e_a_pergunta_vem_depois(self):
        sol = self.sumida()
        pedir = reverse("intra:reembolso_enviar_docusign", args=[sol.pk])
        tela = self.lista(self.financeiro)
        self.assertIn("O DocuSign não encontrou o documento deste pedido. O financeiro precisa conferir.", tela)
        self.assertIn(f'<form method="post" action="{pedir}">', tela)
        self.assertNotIn(reverse("intra:reembolso_reenviar_docusign", args=[sol.pk]), tela)
        self.assertNotIn("conta", self.docusign.chamadas)  # a lista não gasta outra consulta
        detalhe = self.ir(self.financeiro, "reembolso_detalhe_gestor_json", sol).json()
        self.assertIn("não encontrou", detalhe["status_docusign"]["aviso"])

    def test_detalhe_do_concluido_nao_pede_para_conferir(self):
        for campos in ({"concluido": True, "status": S.STATUS_CONCLUIDO}, {"status_docusign": "completed"}):
            with self.subTest(**campos):
                sol = self.sumida()
                S.objects.filter(pk=sol.pk).update(**campos)
                for quem, rota in ((self.financeiro, "reembolso_detalhe_gestor_json"), (self.dono, "reembolso_detalhe_json")):
                    detalhe = self.ir(quem, rota, sol).json()
                    self.assertEqual(detalhe["status_descritivo"], "concluido")
                    self.assertEqual(detalhe["status_docusign"]["aviso"], "")

    def test_envelope_antigo_sem_situacao_guardada_tambem_aparece(self):
        sol = self.sumida()
        S.objects.filter(pk=sol.pk).update(status_docusign=None)
        self.assertIn("O DocuSign não encontrou", self.lista(self.financeiro))
        self.assertContains(self.pedir(sol), self.PERGUNTA)

    def test_depois_de_confirmar_volta_para_a_lista_de_onde_veio(self):
        sol = self.sumida()
        endereco, origem = reverse("intra:reembolso_enviar_docusign", args=[sol.pk]), "/ultimos-reembolsos/?page=1&status=x"
        tela = self.entrar(self.financeiro).post(endereco, headers={"referer": f"http://testserver{origem}"}).content.decode()
        destino = re.search(r'<form method="post" action="(\?next=[^"]+)"', tela)[1]
        resposta = self.client.post(endereco + destino, {"envelope": "env-1"})
        self.assertEqual(resposta["Location"], f"http://testserver{origem}")

    def test_a_consulta_e_a_conta_dividem_o_prazo(self):
        sol = self.sumida()
        self.relogio(4)
        self.docusign.esperas.clear()
        self.pedir(sol)
        self.assertEqual(
            list(zip(self.docusign.chamadas, self.docusign.esperas)),
            [("post token", (5, 20)), ("get /env-1", (5, 20)), ("post token", (5, 17)), ("get conta", (5, 13))],
        )

    def test_a_tarefa_do_dia_conta_ao_financeiro_uma_vez_e_termina_bem(self):
        pedidos = [self.sumida() for _ in range(5)]
        cartas, saida = self.rodar()
        self.assertEqual([c.to for c in cartas], [[self.financeiro.email]] * 5)
        self.assertIn("não foi encontrado no DocuSign", cartas[0].body)
        self.assertIn("Confira se a conta é a mesma de quando ele foi enviado.", cartas[0].body)
        self.assertIn(f"não encontrado, peça a assinatura de novo na tela: #{pedidos[0].pk}", saida)
        self.assertEqual(self.docusign.chamadas.count("get conta"), 1)
        for _ in range(2):
            self.assertNotIn("Com problema", saida)
            cartas, saida = self.rodar()
            self.assertEqual(cartas, [])
        self.assertEqual(self.docusign.envelopes, {})  # nunca manda outro sozinha
        for sol in pedidos:
            self.assertEqual(sol.historico.get().descricao, f"O envelope {sol.envelope_id_docusign} não foi encontrado.")

    def test_recusado_depois_de_voltar_a_ser_achado_e_outra_noticia(self):
        sol = self.enviada()
        guardado = self.docusign.envelopes.pop("env-1")
        self.assertEqual(len(self.rodar()[0]), 1)
        self.docusign.envelopes["env-1"] = {**guardado, "status": "declined"}
        cartas, _ = self.rodar()
        self.assertEqual(len(cartas), 1)
        self.assertIn(f"solicitação #{sol.pk}", cartas[0].body)
        self.assertIn("foi recusado", cartas[0].body)
        self.assertNotIn("Confira se a conta", cartas[0].body)
        self.assertEqual(self.rodar()[0], [])

    def test_email_que_falha_tenta_no_dia_seguinte(self):
        sol = self.sumida()
        with patch("intra.emails.send_mail", side_effect=OSError), self.assertLogs("intra", "ERROR"):
            saida = self.rodar()[1]
        self.assertIn(f"o aviso ao financeiro não saiu: #{sol.pk}", saida)
        self.assertIn("Com problema: DocuSign.", saida)
        self.assertFalse(sol.historico.exists())
        self.assertEqual([len(self.rodar()[0]) for _ in range(2)], [1, 0])

    def test_sem_a_conta_confirmada_a_tarefa_nao_manda_email(self):
        sol = self.sumida()
        self.conta_fechada(Resposta(404, {}))
        cartas, saida = self.rodar()
        self.assertEqual(cartas, [])
        self.assertIn(f"Não consegui consultar #{sol.pk}.", saida)
        self.assertFalse(sol.historico.exists())


class ConclusaoTest(BaseDocusign):
    QUANDO = "2026-12-20T10:00:00.1234567Z"

    rodar = InterrompidoTest.rodar

    def assinada(self, quando=QUANDO, **campos):
        sol = self.enviada(**campos)
        self.envelope(sol).update(status="completed", completedDateTime=quando)
        return sol

    def test_a_tarefa_do_dia_conclui_com_a_data_da_ultima_assinatura(self):
        sol = self.assinada()
        self.assertIn("DocuSign: 1 envelope(s) consultado(s).", self.rodar()[1])
        sol.refresh_from_db()
        self.assertEqual((sol.status, sol.concluido), (S.STATUS_CONCLUIDO, True))
        self.assertEqual(sol.concluido_em.isoformat(), "2026-12-20T10:00:00.123456+00:00")
        self.docusign.chamadas.clear()
        self.rodar()
        self.assertEqual(self.docusign.chamadas, [])
        self.assertEqual(sol.historico.filter(acao="Concluída").count(), 1)

    def test_a_lista_usa_a_mesma_data_tambem_com_a_resposta_guardada(self):
        sol = self.assinada()
        S.objects.filter(pk=sol.pk).update(pago=False)
        self.lista(self.dono, "/meus-reembolsos/")
        S.objects.filter(pk=sol.pk).update(pago=True)
        self.envelope(sol)["completedDateTime"] = None
        pedido_assinatura._get_status_assinatura_docusign(S.objects.get(pk=sol.pk))
        sol.refresh_from_db()
        self.assertEqual(sol.concluido_em.isoformat()[:19], "2026-12-20T10:00:00")

    def test_sem_data_que_sirva_vale_agora(self):
        amanha = (timezone.now() + timedelta(days=1)).isoformat()
        for quando in (None, "", "ontem", 7, "2026-13-45T10:00:00Z", amanha):
            with self.subTest(quando):
                self.assertAlmostEqual(
                    pedido_assinatura._quando_concluiu(quando), timezone.now(), delta=timedelta(seconds=5)
                )
        self.assertEqual(
            pedido_assinatura._quando_concluiu("2026-12-20T10:00:00").isoformat(), "2026-12-20T10:00:00+00:00"
        )

    def test_pagamento_desfeito_durante_a_consulta_nao_conclui(self):
        sol = self.assinada()

        def desfazer(verbo, caminho):
            if verbo == "get":
                S.objects.filter(pk=sol.pk).update(pago=False)

        self.docusign.regra = desfazer
        self.rodar()
        sol.refresh_from_db()
        self.assertFalse(sol.concluido)

    def test_docusign_fora_para_cedo_e_nao_segura_as_outras_tarefas(self):
        for _ in range(5):
            self.enviada()
        self.docusign.chamadas.clear()

        def fora(verbo, caminho):
            raise requests.ConnectTimeout("x")

        self.docusign.regra = fora
        _, saida = self.rodar()
        self.assertEqual(len(self.docusign.chamadas), 3)
        self.assertIn("os outros ficaram para a próxima vez", saida)
        self.assertIn("Sessões vencidas: apagadas.", saida)
        self.assertIn("DocuSign", saude.problemas())

    def test_envelope_que_nao_existe_mais_la_nao_segura_os_outros(self):
        for _ in range(4):
            self.enviada()
        ultimo = self.assinada()
        self.docusign.regra = lambda verbo, caminho: (
            Resposta(404, {}) if verbo == "get" and caminho != f"/{ultimo.envelope_id_docusign}" else None
        )
        self.rodar()
        ultimo.refresh_from_db()
        self.assertTrue(ultimo.concluido)

    def test_o_que_nao_coube_num_dia_vai_no_seguinte(self):
        pedidos = [self.enviada() for _ in range(5)]
        vistos = set()
        for dia in range(3):
            self.docusign.chamadas.clear()
            with patch.object(pedido_assinatura.timezone, "localdate", return_value=date(2026, 12, 1) + timedelta(days=dia)):
                self.assertEqual(pedido_assinatura.consultar_envelopes(2, 3), (2, [], False, []))
            vistos |= {c for c in self.docusign.chamadas if c.startswith("get")}
        self.assertEqual(vistos, {f"get /{p.envelope_id_docusign}" for p in pedidos})

    def test_sem_as_chaves_nada_e_consultado(self):
        self.enviada()
        self.docusign.chamadas.clear()
        with override_settings(DOCUSIGN_INTEGRATION_KEY=""):
            self.assertIn("DocuSign: nenhum envelope para consultar.", self.rodar()[1])
        self.assertEqual(self.docusign.chamadas, [])


@skipUnlessDBFeature("has_select_for_update")
class AoMesmoTempoTest(ComDocusign, TransactionTestCase):
    """Duas conexões de verdade: a segunda chega enquanto a primeira está no meio."""

    pessoa, solicitacao, aprovada = BaseReembolso.pessoa, BaseReembolso.solicitacao, BaseReembolso.aprovada

    def setUp(self):
        BaseReembolso.setUp(self)
        self.ligar_docusign()

    def juntos(self, fazer, onde, nome):
        """Quem chega primeiro em `onde.nome` só segue quando o outro está esperando por ele."""
        original, chegou, erros = getattr(onde, nome), [], []

        def segunda():
            try:
                fazer()
            except Exception as erro:
                erros.append(erro)
            finally:
                connections.close_all()

        linha = threading.Thread(target=segunda)

        def no_meio(*args, **opcoes):
            feito = original(*args, **opcoes)
            if not chegou:
                chegou.append(1)
                linha.start()
                linha.join(1)
                self.assertTrue(linha.is_alive(), "O segundo não esperou.")
            return feito

        with patch.object(onde, nome, no_meio):
            fazer()
            linha.join(20)
        self.assertEqual((erros, chegou, linha.is_alive()), ([], [1], False))

    def test_duas_listas_registram_a_recusa_uma_vez(self):
        sol = self.enviada()
        self.juntos(
            lambda: pedido_assinatura._guardar_status_docusign(S.objects.get(pk=sol.pk), "declined"),
            HistoricoReembolso.objects, "create",
        )
        self.assertEqual(sol.historico.count(), 1)

    def test_dois_comandos_avisam_o_financeiro_uma_vez(self):
        sol = self.enviada()
        S.objects.filter(pk=sol.pk).update(status_docusign="declined")
        self.juntos(
            lambda: pedido_assinatura.avisar_interrompidos(SemTela(), 300, 10), emails, "avisar_envelope_interrompido",
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(sol.historico.filter(acao=pedido_assinatura.AVISADO).count(), 1)

    def test_duas_confirmacoes_juntas_mandam_um_documento_so(self):
        sol = self.enviada()
        del self.docusign.envelopes["env-1"]
        endereco, avisos = reverse("intra:reembolso_enviar_docusign", args=[sol.pk]), []

        def confirmar():
            pessoa = Client()
            pessoa.force_login(self.financeiro)
            resposta = pessoa.post(endereco, {"envelope": "env-1"})
            avisos.extend(str(m) for m in resposta.wsgi_request._messages)

        self.juntos(confirmar, assinaturas, "descartar")
        sol.refresh_from_db()
        self.assertEqual((sol.envelope_id_docusign, list(self.docusign.envelopes)), ("env-2", ["env-2"]))
        self.assertEqual(sol.historico.count(), 1)
        self.assertEqual(sum("mudou depois da sua confirmação" in aviso for aviso in avisos), 1)

    def test_lista_e_tarefa_do_dia_concluem_uma_vez(self):
        sol = self.enviada()
        self.envelope(sol).update(status="completed", completedDateTime=ConclusaoTest.QUANDO)
        self.juntos(lambda: pedido_assinatura.consultar_envelopes(100, 3), HistoricoReembolso.objects, "create")
        sol.refresh_from_db()
        self.assertTrue(sol.concluido)
        self.assertEqual(sol.historico.filter(acao="Concluída").count(), 1)

    def test_pagamento_desfeito_antes_de_gravar_nao_conclui(self):
        sol = self.enviada()
        lido = S.objects.get(pk=sol.pk)
        desfeito = threading.Event()

        def desfazer():
            try:
                with transaction.atomic():
                    S.objects.filter(pk=sol.pk).update(pago=False)
                    desfeito.set()
                    time.sleep(0.5)
            finally:
                connections.close_all()

        linha = threading.Thread(target=desfazer)
        linha.start()
        desfeito.wait(5)
        pedido_assinatura._guardar_status_docusign(lido, "completed")  # espera a outra gravação terminar
        linha.join(5)
        sol.refresh_from_db()
        self.assertEqual((sol.pago, sol.concluido), (False, False))

    def test_lista_aberta_durante_a_troca_nao_le_o_cancelamento_como_problema(self):
        sol = self.enviada()
        self.trocar_email(self.dono, "novo@example.test")
        cancelar, linhas = pedido_assinatura.cancelar_envelope, []

        def lista():
            try:
                pedido_assinatura._get_status_assinatura_docusign(S.objects.get(pk=sol.pk), use_cache=False)
            finally:
                connections.close_all()

        def no_meio(*args, **opcoes):
            feito = cancelar(*args, **opcoes)
            linhas.append(threading.Thread(target=lista))
            linhas[0].start()
            linhas[0].join(1)
            return feito

        with patch.object(pedido_assinatura, "cancelar_envelope", no_meio):
            self.assertEqual(pedido_assinatura.liberar_novo_envelope(sol.pk, self.financeiro), [])
        linhas[0].join(10)
        self.assertEqual(list(sol.historico.values_list("acao", flat=True)), ["Documento substituído"])
