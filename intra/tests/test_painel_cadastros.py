"""O que o painel deixa mudar na conta, no cadastro e no catálogo, e o código do tipo de despesa com outras maiúsculas."""
from decimal import Decimal
from io import BytesIO

from django.contrib.admin.models import LogEntry
from django.contrib.messages import get_messages
from django.core import mail
from django.urls import reverse
from pypdf import PdfReader

from intra import gestores, privacidade
from intra.catalogo import _contexto_tipos_despesa, _slug_codigo_tipo_despesa
from intra.models import CentroCusto, PerfilSolicitante, Programa, RegraUsuario, TipoDespesa
from intra.pdf_folha import gerar_folha

from .base import SENHA, BaseReembolso, S, User
from .test_papel_e_troca_de_email import Painel
from .test_valores import ValoresTest as Valores


class PainelTest(Painel, BaseReembolso):
    def setUp(self):
        super().setUp()
        self.painel()

    def mandar(self, modelo, dados, pk=None):
        acao = "change" if pk else "add"
        return self.client.post(reverse(f"admin:intra_{modelo}_{acao}", args=[pk] if pk else []), dados)

    # --- Conta ---

    def test_nome_de_usuario_que_era_o_email_acompanha_a_troca(self):
        joao = User.objects.create_user("joao@emp.test", "joao@emp.test", SENHA)
        for novo in ("jose@emp.test", "o'brien@emp.test"):
            self.salvar_conta(joao, novo)
            joao.refresh_from_db()
            self.assertEqual((joao.username, joao.email), (novo, novo))
        # O endereço antigo serve para outra pessoa.
        gestores.autorizar("joao@emp.test", self.financeiro)
        self.client_class().post(reverse("intra:esqueceu_acesso"), {"email": "joao@emp.test"})
        self.assertTrue(User.objects.filter(email="joao@emp.test").exists())
        self.assertEqual(mail.outbox[-1].to, ["joao@emp.test"])

    def test_exclusao_dos_dados_tira_tambem_o_nome_de_usuario_antigo(self):
        joao = User.objects.create_user("joao@emp.test", "joao@emp.test", SENHA)
        self.mandar("regrausuario", {"user": joao.pk, "role": RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO})
        self.assertTrue(LogEntry.objects.filter(object_repr__startswith="joao@emp.test").exists())
        self.salvar_conta(joao, "jose@emp.test")
        privacidade.excluir(User.objects.get(pk=joao.pk), self.raiz)
        self.assertEqual(set(LogEntry.objects.values_list("object_repr", flat=True)), {"Pessoa excluída"})

    def test_nome_de_usuario_proprio_nao_muda(self):
        self.salvar_conta(self.colega, "outro-endereco@emp.test")
        self.colega.refresh_from_db()
        self.assertEqual((self.colega.username, self.colega.email), ("colega", "outro-endereco@emp.test"))

    def test_nome_de_usuario_de_outra_conta_vira_aviso(self):
        joao = User.objects.create_user("joao@emp.test", "joao@emp.test", SENHA)
        User.objects.create_user("Ocupado@emp.test", "", SENHA)
        self.assertContains(self.salvar_conta(joao, "ocupado@emp.test"), "Já existe uma conta com este e-mail como nome")
        joao.refresh_from_db()
        self.assertEqual((joao.username, joao.email), ("joao@emp.test", "joao@emp.test"))

    # --- Cadastro ---

    def test_pagamento_e_dono_do_cadastro_so_se_leem(self):
        perfil, sem = self.dono.perfil_solicitante, User.objects.create_user("sem", "sem@example.test", SENHA)
        antes = PerfilSolicitante.objects.filter(pk=perfil.pk).values().get()
        self.assertEqual(self.mandar("perfilsolicitante", {
            "user": sem.pk, "nome_solicitante": "Dono Certo", "tipo_pessoa": "PF", "forma_pagamento": "TRANSFERENCIA",
            "chave_pix": "outra", "banco_pix": "B", "cpf_pix": "1", "banco": "B", "agencia": "1", "conta_tipo": "CC",
            "conta_numero": "1", "cpf_transferencia": "1",
        }, perfil.pk).status_code, 302)
        depois = PerfilSolicitante.objects.filter(pk=perfil.pk).values().get()
        self.assertEqual(
            {campo: valor for campo, valor in depois.items() if valor != antes[campo]},
            {"nome_solicitante": "Dono Certo", "tipo_pessoa": "PF"},
        )

    def test_cadastro_novo_escolhe_a_pessoa_e_nasce_sem_pagamento(self):
        sem = User.objects.create_user("sem", "sem@example.test", SENHA)
        self.mandar("perfilsolicitante", {"user": sem.pk, "nome_solicitante": "Sem", "chave_pix": "x"})
        self.assertEqual((sem.perfil_solicitante.nome_solicitante, sem.perfil_solicitante.chave_pix or ""), ("Sem", ""))

    # --- Catálogo ---

    def test_programa_muda_de_ordem_mas_nao_de_nome_nem_e_excluido(self):
        programa = Programa.objects.create(nome="Projeto A", ordem=1)
        CentroCusto.objects.create(PROGRAMA="Projeto A", CODIGO="1.1", DESCRICAO="d")
        self.mandar("programa", {"nome": "Projeto B", "ordem": 7, "ativo": "on"}, programa.pk)
        programa.refresh_from_db()
        self.assertEqual((programa.nome, programa.ordem), ("Projeto A", 7))
        apagar = reverse("admin:intra_programa_delete", args=[programa.pk])
        self.assertEqual(self.client.post(apagar, {"post": "yes"}).status_code, 403)
        self.client.post(reverse("admin:intra_programa_changelist"), {
            "action": "delete_selected", "_selected_action": [programa.pk], "post": "yes",
        })
        self.assertTrue(Programa.objects.filter(pk=programa.pk).exists())
        self.mandar("programa", {"nome": "Projeto Novo", "ordem": 1, "ativo": "on"})
        self.assertTrue(Programa.objects.filter(nome="Projeto Novo").exists())

    def test_programa_novo_diz_quantos_pedidos_passam_a_contar_para_ele(self):
        Programa.objects.create(nome="Obras", ordem=1)
        self.solicitacao(centro_custo="Obras - Sul")
        frase = '1 pedido de "Obras" passa a contar para "Obras - Sul".'
        resposta = self.mandar("programa", {"nome": "Obras - Sul", "ordem": 1, "ativo": "on"})
        self.assertIn(frase, [str(m) for m in get_messages(resposta.wsgi_request)])
        sul = Programa.objects.get(nome="Obras - Sul")
        resposta = self.mandar("programa", {"nome": "Obras - Sul", "ordem": 2, "ativo": "on"}, sul.pk)
        self.assertNotIn(frase, [str(m) for m in get_messages(resposta.wsgi_request)][1:])

    def test_codigo_do_tipo_nasce_em_maiusculas_e_depois_so_se_le(self):
        dados = {"codigo": "carro", "nome": "Carro", "ordem": "1", "ativo": "on", "exige_km": "on"}
        self.mandar("tipodespesa", dados)
        tipo = TipoDespesa.objects.get(nome="Carro")
        self.assertEqual(tipo.codigo, "CARRO")
        self.mandar("tipodespesa", {**dados, "codigo": "OUTRO", "nome": "Carro da empresa"}, tipo.pk)
        tipo.refresh_from_db()
        self.assertEqual((tipo.codigo, tipo.nome), ("CARRO", "Carro da empresa"))

    def test_codigo_que_so_muda_nas_maiusculas_e_recusado(self):
        TipoDespesa.objects.create(codigo="carro", nome="Carro")
        resposta = self.mandar("tipodespesa", {"codigo": "Carro", "nome": "Outro", "ordem": "1"})
        self.assertContains(resposta, "Já existe um tipo de despesa com este código.")
        self.assertEqual(_slug_codigo_tipo_despesa("Carro"), "CARRO_2")


class TipoMinusculoTest(BaseReembolso):
    """Tipo que o painel gravou com letras minúsculas antes."""

    item, enviar = Valores.item, Valores.enviar

    def setUp(self):
        super().setUp()
        TipoDespesa.objects.create(codigo="carro", nome="Carro", exige_km=True)
        TipoDespesa.objects.create(codigo="onibus", nome="Ônibus", anexo_opcional=True)

    def test_valor_sai_do_km(self):
        for codigo in ("carro", "CARRO"):
            with self.subTest(codigo):
                self.enviar(self.item(0, tipo_despesa=codigo, valor="999,00", km="10"))
                sol = S.objects.latest("pk")
                item = sol.itens.get()
                self.assertEqual((item.tipo_despesa, item.km, item.valor), (codigo, 10, 10 * sol.valor_km))

    def test_comprovante_continua_opcional(self):
        self.enviar(self.item(0, tipo_despesa="onibus", anexo=None))
        self.assertEqual(S.objects.get().itens.get().tipo_despesa, "onibus")

    def test_a_tela_recebe_o_codigo_como_esta(self):
        tipos = _contexto_tipos_despesa()
        self.assertIn(("carro", "Carro"), tipos["tipos_despesa"])
        self.assertTrue(tipos["tipos_despesa_flags"]["carro"]["exige_km"])
        self.assertNotIn("CARRO", tipos["tipos_despesa_flags"])

    def test_vale_a_regra_do_codigo_escolhido_quando_ha_dois(self):
        TipoDespesa.objects.create(codigo="CARRO", nome="Carro alugado")
        self.enviar(self.item(0, tipo_despesa="CARRO", valor="50,00"))
        self.assertEqual(S.objects.get().valor_total, 50)
        self.enviar(self.item(0, tipo_despesa="carro", valor="50,00", km="10"))
        self.assertEqual(S.objects.latest("pk").itens.get().km, 10)

    def test_documento_mostra_o_km_do_pedido_antigo(self):
        sol = self.solicitacao()
        for codigo in ("carro", "CARRO"):
            with self.subTest(codigo):
                sol.itens.update(tipo_despesa=codigo, km=None, valor=Decimal("37.5") * sol.valor_km)
                self.assertIn("37,50", PdfReader(BytesIO(gerar_folha(sol))).pages[0].extract_text())

    def test_documento_segue_a_regra_do_codigo_do_item_quando_ha_dois(self):
        sol = self.solicitacao()
        TipoDespesa.objects.create(codigo="CARRO", nome="Carro alugado")
        for com_km, sem_km in (("carro", "CARRO"), ("CARRO", "carro")):
            TipoDespesa.objects.filter(codigo__in=("carro", "CARRO")).update(exige_km=False)
            TipoDespesa.objects.filter(codigo=com_km).update(exige_km=True)
            for codigo, aparece in ((com_km, True), (sem_km, False)):
                with self.subTest(com_km=com_km, codigo=codigo):
                    sol.itens.update(tipo_despesa=codigo, km=None, valor=Decimal("37.5") * sol.valor_km)
                    texto = PdfReader(BytesIO(gerar_folha(sol))).pages[0].extract_text()
                    self.assertEqual("37,50" in texto, aparece)


del Valores
