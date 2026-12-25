"""Para onde vai o dinheiro: o que conta como mudança, o que fica no histórico e o que sai no documento."""
from datetime import datetime, timezone as fuso
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from intra import assinaturas, situacao
from intra.models import HistoricoReembolso, ItemReembolso, PerfilSolicitante
from intra.pdf_folha import gerar_folha

from .base import S, BaseReembolso
from .test_edicao_do_financeiro import APROVADO, REJEITADO, ComFinanceiro
from .test_retorno_ao_gestor import Itens

PIX = {"forma_pagamento": "PIX", "pix_chave": "PIX-SECRETA", "pix_banco": "Banco", "pix_cpf": "529.982.247-25"}
CONTA = {
    "forma_pagamento": "TRANSFERENCIA", "transf_banco": "Banco A", "transf_agencia": "1234",
    "transf_conta_tipo": "CORRENTE", "transf_conta_numero": "555-1", "transf_cpf": "529.982.247-25",
}
CARTEIRA = {
    "forma_pagamento": "TRANSFERENCIA", "transf_banco": "Carteira Digital", "transf_conta_numero": "chave-1",
    "transf_carteira_digital": "chave-1", "transf_cpf": "529.982.247-25",
}
SEM_PIX = dict.fromkeys(("pix_chave", "pix_banco", "pix_cpf"))


def do_banco(campos):
    return {**SEM_PIX, **{campo: valor for campo, valor in campos.items() if campo != "transf_carteira_digital"}}


class MudancaDoDestinoTest(Itens, ComFinanceiro):
    MUDANCAS = [
        (PIX, {"pix_chave": "OUTRA-CHAVE"}, "chave PIX"),
        (PIX, {"pix_banco": "Banco Z", "pix_cpf": "11144477735"}, "banco, CPF/CNPJ"),
        (CONTA, {"transf_agencia": "9999", "transf_conta_numero": "777-7"}, "agência, conta"),
        (CONTA, {"transf_conta_tipo": "POUPANCA"}, "tipo de conta"),
        (CARTEIRA, {"transf_carteira_digital": "chave-2"}, "conta"),
    ]

    def conferir_historico(self, registro, nomes, quem):
        self.assertEqual(registro.usuario, quem)
        self.assertIn(f"Destino do pagamento mudou ({nomes})", registro.descricao)
        for segredo in ("SECRETA", "OUTRA-CHAVE", "Banco Z", "111", "9999", "777-7", "555-1", "chave-"):
            self.assertNotIn(segredo, registro.descricao)

    def test_reenvio_que_so_corrige_o_destino_segue_para_o_financeiro(self):
        for atual, campos, nomes in self.MUDANCAS:
            with self.subTest(nomes, atual=atual["transf_banco"] if "transf_banco" in atual else "PIX"):
                sol = self.solicitacao(**{
                    **do_banco(atual), "status": REJEITADO, "status_gestor": APROVADO, "status_gestor_admin": REJEITADO,
                    "aprovado_por_gestor": self.chefe, "aprovado_em_gestor": timezone.now(),
                })
                dados = self.tela(sol, editar_id=sol.pk, acao="enviar", **{**atual, **campos})
                resposta = self.entrar(self.dono).post(reverse("intra:reembolso"), dados, follow=True)
                self.assertContains(resposta, "reenviada com sucesso")
                self.assertEqual(self.situacao_de(sol), "aguardando_gestor_admin")
                self.conferir_historico(sol.historico.get(), nomes, self.dono)

    def test_financeiro_que_muda_o_destino_fica_no_historico(self):
        for atual, campos, nomes in self.MUDANCAS:
            with self.subTest(nomes):
                sol = self.aprovada(**do_banco(atual))
                self.salvar(sol, **{**atual, **campos})
                self.conferir_historico(sol.historico.get(), nomes, self.financeiro)

    def test_abrir_e_salvar_nao_conta_como_mudanca(self):
        for atual in (PIX, CONTA, CARTEIRA):
            with self.subTest(atual):
                # O CPF guardado sem pontos volta da tela com pontos.
                sol = self.aprovada(**{
                    campo: valor and valor.replace(".", "").replace("7-25", "725") for campo, valor in do_banco(atual).items()
                })
                self.salvar(sol, **atual)
                self.assertNotIn("Alterações", sol.historico.get().descricao)

    def test_campo_escondido_da_outra_forma_nao_e_guardado_nem_conta(self):
        casos = [
            (PIX, CONTA, ("transf_banco", "transf_agencia", "transf_conta_numero", "transf_cpf")),
            (CONTA, PIX, ("pix_chave", "pix_banco", "pix_cpf")),
            (CARTEIRA, {"transf_agencia": "1234", "transf_conta_tipo": "CORRENTE"}, ("transf_agencia", "transf_conta_tipo")),
        ]
        for atual, escondidos, vazios in casos:
            with self.subTest(atual["forma_pagamento"]):
                sol = self.aprovada(**do_banco(atual))
                self.salvar(sol, **{**escondidos, **atual})
                self.assertEqual([getattr(sol, campo) for campo in vazios], [None] * len(vazios))
                self.assertNotIn("Alterações", sol.historico.get().descricao)

    def test_tirar_o_escondido_de_pedido_antigo_nao_derruba_a_assinatura(self):
        sol = self.aprovada(**{**PIX, **CONTA, "forma_pagamento": "PIX"}, aprovado_por_gestor=self.chefe)
        self.pagar(sol)
        doc = assinaturas.preparar(sol)
        self.salvar(sol, **PIX)
        self.assertIsNone(sol.transf_conta_numero)
        self.assertEqual(assinaturas.documento_atual(sol), doc)
        self.salvar(sol, **{**PIX, "pix_chave": "OUTRA"})
        self.assertNotEqual(assinaturas.documento_atual(sol), doc)

    def test_rascunho_sem_forma_guarda_o_que_foi_digitado(self):
        dados = self.tela(self.solicitacao(), acao="rascunho", **{**CONTA, "forma_pagamento": ""})
        self.entrar(self.dono).post(reverse("intra:reembolso"), dados)
        rascunho = S.objects.get(status=S.STATUS_RASCUNHO)
        self.assertEqual((rascunho.pix_chave, rascunho.transf_conta_numero), ("PIX-SECRETA", "555-1"))


class FolhaTest(BaseReembolso):
    def texto(self, sol):
        return "\n".join(pagina.extract_text() for pagina in PdfReader(BytesIO(gerar_folha(sol))).pages)

    def test_so_mostra_o_destino_que_esta_no_pedido(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="CHAVE-DO-CADASTRO")
        texto = self.texto(self.solicitacao(**do_banco(CONTA)))
        self.assertIn("Conta: 555-1", texto)
        self.assertNotIn("PIX", texto)
        self.assertNotIn(self.dono.email, texto)
        self.assertIn("PIX: -", self.texto(self.solicitacao(pix_chave=None)))
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="")
        antigo = self.solicitacao(forma_pagamento=None, pix_chave=None)
        self.assertIn("PIX: -", self.texto(S.objects.get(pk=antigo.pk)))

    def test_a_data_e_a_de_brasilia(self):
        sol = self.solicitacao()
        S.objects.filter(pk=sol.pk).update(criado_em=datetime(2027, 1, 1, 1, 30, tzinfo=fuso.utc))
        sol.refresh_from_db()
        for sem_itens in (False, True):
            texto = self.texto(sol)
            self.assertIn(f"N° {sol.pk:02d}/2026", texto)
            self.assertIn("31 de dezembro de 2026", texto)
            self.assertIn("31/12/2026", texto)
            self.assertNotIn("2027", texto)
            sol.itens.all().delete()

    def test_a_conta_nunca_fica_embaixo_das_orientacoes(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(tipo_pessoa="PJ", cnpj="11222333000181")
        sol = self.solicitacao(**do_banco(CONTA))
        for total in range(1, 90):
            alturas = {}
            pagina = PdfReader(BytesIO(gerar_folha(sol))).pages[-1]
            pagina.extract_text(visitor_text=lambda t, cm, tm, *_: alturas.setdefault(t.strip()[:6], tm[5]))
            self.assertGreater(alturas["Conta:"], alturas["ORIENT"] + 10, total)
            self.assertGreater(alturas["Assina"], 30, total)
            ItemReembolso.objects.create(
                solicitacao=sol, tipo_despesa="X", valor=1, descricao="almoço com a equipe " * (total % 4 * 3),
            )

    def test_o_nome_do_gestor_e_o_de_quem_assina(self):
        """O financeiro decidiu no lugar do gestor indicado."""
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.financeiro)
        assina = assinaturas.signatarios(sol)[1]
        self.assertEqual(assina["user_id"], self.financeiro.pk)
        texto = self.texto(sol)
        self.assertIn(f"Assinatura — {assina['nome']}", texto)
        self.assertNotIn("Assinatura — Chefe", texto)


class QuadroDeLeituraTest(BaseReembolso):
    def test_mostra_o_que_esta_gravado_quando_o_formulario_e_recusado(self):
        digitado = {"editar_pagamento": "1", "forma_pagamento": "PIX", "chave_pix": "RECUSADA", "banco_pix_select": "", "cpf_pix": "1"}
        antes = PerfilSolicitante.objects.get(user=self.dono).chave_pix
        for quem, url in (
            (self.dono, reverse("intra:meu_perfil")),
            (self.financeiro, reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])),
        ):
            with self.subTest(quem.email):
                resposta = self.entrar(quem).post(url, digitado)
                self.assertContains(resposta, 'value="RECUSADA"')  # o campo guarda o digitado
                self.assertContains(resposta, f"<dd>{antes}</dd>")
                self.assertNotContains(resposta, "<dd>RECUSADA</dd>")

    def test_dados_de_acesso_recusados(self):
        resposta = self.entrar(self.dono).post(
            reverse("intra:meu_perfil"), {"editar_acesso": "1", "tipo_pessoa": "PJ", "nome_solicitante": "RECUSADO", "cnpj": "1"}
        )
        self.assertNotContains(resposta, "<dd>RECUSADO</dd>")


class GestorExcluidoTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.pago = self.aprovada(
            pago=True, concluido=True, status=S.STATUS_CONCLUIDO, concluido_em=timezone.now(), gestor=self.chefe,
        )
        self.parecido = f"x{self.chefe.email}"
        for texto in (f"Gestor: '{self.outro_gestor.email}' → '{self.chefe.email.upper()}'. E {self.parecido}.",):
            HistoricoReembolso.objects.create(solicitacao=self.pago, acao="Solicitação editada", descricao=texto)

    def excluir(self):
        self.entrar(self.financeiro).post(
            reverse("intra:cadastro_dados", args=[self.chefe.pk]), {"acao": "excluir", "senha": "senha-de-teste-9"}
        )
        self.pago.refresh_from_db()
        return mail.outbox[-1].body

    def test_o_email_sai_dos_pedidos_dos_colegas(self):
        """Foi só indicada: não decidiu nem assinou, e nada dela precisa ficar."""
        self.assertNotIn("Seu nome continua", self.excluir())
        self.assertFalse(get_user_model().objects.filter(pk=self.chefe.pk).exists())
        self.assertEqual((self.pago.nome_gestor, self.pago.gestor), (None, None))
        descricao = self.pago.historico.get().descricao
        self.assertEqual(
            descricao, f"Gestor: '{self.outro_gestor.email}' → 'pessoa excluída'. E {self.parecido}."
        )

    def test_quem_aprovou_continua_pelo_nome_e_fica_sabendo(self):
        S.objects.filter(pk=self.pago.pk).update(aprovado_por_gestor=self.chefe)
        self.assertIn("Seu nome continua em 1 pedido(s) de colegas", self.excluir())
        self.assertIsNone(self.pago.nome_gestor)
        self.assertEqual(self.pago.aprovado_por_gestor_id, self.chefe.pk)
        self.assertEqual(assinaturas.signatarios(self.pago)[1]["nome"], "Chefe")
        # O financeiro ainda consegue abrir e salvar o pedido.
        self.assertEqual(situacao._get_status_descritivo(self.pago), "concluido")
