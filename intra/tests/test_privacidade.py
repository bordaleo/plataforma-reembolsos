"""Cópia, exclusão e prazo de guarda dos dados pessoais."""
import os
import zipfile
from datetime import timedelta
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import transaction
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from .. import assinaturas, privacidade, situacao
from ..models import GestorAutorizado, ItemReembolso, PedidoExclusao, PerfilSolicitante, RegraUsuario
from .base import SENHA, BaseReembolso, S, pdf

User = get_user_model()


class ComPedidos(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.pago = self.aprovada(
            pago=True, concluido=True, status=S.STATUS_CONCLUIDO,
            concluido_em=timezone.now(), aprovado_por_gestor=self.chefe,
        )
        self.anexar(self.pago)

    def anexar(self, sol, nome="recibo.pdf"):
        item = sol.itens.get()
        item.anexo.save(nome, ContentFile(b"%PDF-comprovante"))
        return item.anexo

    def acao(self, pessoa, acao, **dados):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("intra:cadastro_dados", args=[pessoa.pk]), {"acao": acao, **dados}, follow=True
            )

    def excluir(self, pessoa, por=None):
        with self.captureOnCommitCallbacks(execute=True):
            return privacidade.excluir(pessoa, por or self.financeiro)


class AvisoTest(BaseReembolso):
    @override_settings(PRIVACIDADE_CONTATO="dados@empresa.example", PRAZO_GUARDA_ANOS=7)
    def test_aviso_e_publico_e_mostra_contato_e_prazo(self):
        resposta = self.client.get("/privacidade/")
        self.assertContains(resposta, "dados@empresa.example")
        self.assertContains(resposta, "por 7 anos")
        self.assertContains(self.client.get("/login/"), "/privacidade/")

    def test_cadastro_incompleto_tambem_cuida_dos_dados(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="")
        self.entrar(self.dono)
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertContains(self.client.get("/privacidade/meus-dados/"), "Baixar meus dados")


class CopiaTest(ComPedidos):
    def ler(self, resposta):
        pacote = zipfile.ZipFile(BytesIO(b"".join(resposta.streaming_content)))
        return pacote, load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))

    def test_traz_so_os_dados_da_pessoa(self):
        alheio = self.solicitacao(user=self.colega, pix_chave="PIX-DO-COLEGA")
        self.anexar(alheio, "alheio.pdf")
        ItemReembolso.objects.filter(solicitacao=self.pago).update(descricao="=1+1")
        pacote, livro = self.ler(self.entrar(self.dono).post(reverse("intra:meus_dados_baixar")))
        texto = str([[c.value for c in linha] for aba in livro for linha in aba])
        for certo in ("dono@example.test", "PIX-SECRETA", "chave", "Dono"):
            self.assertIn(certo, texto)
        self.assertNotIn("PIX-DO-COLEGA", texto)
        comprovantes = [n for n in pacote.namelist() if n.startswith("comprovantes/")]
        self.assertEqual(len(comprovantes), 1)
        self.assertEqual(pacote.read(comprovantes[0]), b"%PDF-comprovante")
        # O que já vem comprimido não é comprimido de novo: com muitas fotos, a página passaria do tempo do servidor.
        self.assertEqual({info.compress_type for info in pacote.infolist()}, {zipfile.ZIP_STORED})
        celula = livro["Despesas"]["E2"]
        self.assertEqual((celula.value, celula.data_type), ("=1+1", "s"))

    def test_caractere_que_o_excel_nao_aceita_nao_impede_a_copia(self):
        S.objects.filter(pk=self.pago.pk).update(centro_custo="Rio\x01 Sul", pix_chave="a\x1f\uffffb")
        with zipfile.ZipFile(privacidade.copia(self.dono)) as pacote:
            aba = load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))["Pedidos"]
        textos = {c.value for linha in aba for c in linha}
        self.assertLessEqual({"Rio Sul", "ab"}, textos)

    def test_comprovante_perdido_nao_impede_a_copia(self):
        os.remove(self.pago.itens.get().anexo.path)
        with self.assertLogs("intra.privacidade", "ERROR"):
            pacote, _ = self.ler(self.entrar(self.dono).post(reverse("intra:meus_dados_baixar")))
        self.assertIn("LEIA-ME.txt", pacote.namelist())

    def test_financeiro_baixa_de_outra_pessoa_e_os_demais_nao(self):
        for pessoa, esperado in ((self.colega, 403), (self.chefe, 403), (self.financeiro, 200)):
            self.entrar(pessoa)
            self.assertEqual(self.acao(self.dono, "baixar").status_code, esperado)


class PedirExclusaoTest(ComPedidos):
    def test_pede_uma_vez_avisa_o_financeiro_e_pode_cancelar(self):
        self.entrar(self.dono)
        url = reverse("intra:pedir_exclusao")
        self.client.post(url, {"senha": "errada"})
        self.assertFalse(PedidoExclusao.objects.exists())
        self.client.post(url, {"senha": SENHA})
        self.client.post(url, {"senha": SENHA})
        self.assertEqual(PedidoExclusao.objects.count(), 1)
        self.assertEqual([m.to for m in mail.outbox], [[self.financeiro.email]])
        self.assertTrue(User.objects.get(pk=self.dono.pk).is_active)
        self.client.post(reverse("intra:cancelar_exclusao"))
        self.assertFalse(PedidoExclusao.objects.exists())

    def test_financeiro_ve_e_responde_com_motivo(self):
        privacidade.pedir_exclusao(self.dono)
        self.entrar(self.financeiro)
        self.assertContains(self.client.get("/gestao-cadastros/"), "Pediram a exclusão")
        self.acao(self.dono, "recusar", motivo=" ")
        self.assertEqual(PedidoExclusao.objects.get().situacao, PedidoExclusao.ABERTO)
        self.acao(self.dono, "recusar", motivo="Falta assinar o pedido 9")
        self.assertEqual(PedidoExclusao.objects.get().situacao, PedidoExclusao.RECUSADO)
        self.assertEqual(mail.outbox[-1].to, [self.dono.email])
        self.assertContains(self.entrar(self.dono).get("/privacidade/meus-dados/"), "Falta assinar o pedido 9")


    def test_tela_aberta_antes_do_cancelamento_nao_apaga(self):
        tela = reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])
        privacidade.pedir_exclusao(self.dono)
        pedido = PedidoExclusao.objects.get()
        self.entrar(self.financeiro)
        self.assertContains(self.client.get(tela), f'name="pedido" value="{pedido.pk}"')
        self.entrar(self.dono)
        url = reverse("intra:cancelar_exclusao")
        self.assertContains(self.client.post(url, follow=True), "Sua conta continua igual")
        self.assertContains(self.client.post(url, follow=True), "Não há pedido de exclusão em aberto")
        for de_novo in (False, True):  # pedir outra vez não faz a tela antiga valer
            if de_novo:
                privacidade.pedir_exclusao(self.dono)
            self.entrar(self.financeiro)
            resposta = self.acao(self.dono, "excluir", senha=SENHA, pedido=pedido.pk)
            self.assertContains(resposta, "foi cancelado ou já foi respondido. Nada foi apagado")
            self.assertTrue(User.objects.get(pk=self.dono.pk).is_active)
        atual = PedidoExclusao.objects.get(situacao=PedidoExclusao.ABERTO)
        self.assertContains(self.acao(self.dono, "excluir", senha=SENHA, pedido=atual.pk), "Dados pessoais exclu")

    def test_sem_pedido_o_financeiro_continua_podendo_excluir(self):
        self.entrar(self.financeiro)
        self.assertNotContains(self.client.get(reverse("intra:gestao_cadastro_editar", args=[self.dono.pk])), 'name="pedido"')
        self.assertContains(self.acao(self.dono, "excluir", senha=SENHA), "Dados pessoais exclu")


class ComprovanteTrocadoTest(ComPedidos):
    def salvar(self, nome=None, **mais):
        dados = {
            "acao": "rascunho", "valor_0": "10,00", "tipo_despesa_0": "HOSPEDAGEM", "descricao_0": "hotel",
            "data_despesa_0": "2026-12-01", "cod_despesa_0": "1", "forma_pagamento": "PIX", "pix_chave": "x",
            "nome_gestor": self.chefe.email, "fim_do_formulario": "1", "formulario_completo": "1", **mais,
        }
        rascunho = S.objects.filter(status=S.STATUS_RASCUNHO).first()
        if rascunho:
            dados |= {"editar_id": rascunho.pk, "versao": situacao.versao(rascunho.pk)}
        if nome:
            dados["anexo_0"] = SimpleUploadedFile(nome, pdf(1), "application/pdf")
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("intra:reembolso"), dados)
        return {nome for _, nome in privacidade.arquivos_guardados()} - self.antes

    def setUp(self):
        super().setUp()
        self.antes = {nome for _, nome in privacidade.arquivos_guardados()}
        self.entrar(self.dono)

    def test_o_trocado_sai_e_o_que_continua_fica(self):
        primeiro = self.salvar("errado.pdf")
        segundo = self.salvar("certo.pdf")
        self.assertEqual((len(primeiro), len(segundo), primeiro & segundo), (1, 1, set()))
        self.assertEqual(self.salvar(), segundo)
        self.excluir(self.dono)
        self.assertEqual({nome for _, nome in privacidade.arquivos_guardados()} - self.antes, set())

    def test_o_antigo_so_sai_depois_de_gravado(self):
        primeiro = self.salvar("errado.pdf")
        with patch.object(transaction, "on_commit") as depois:
            juntos = self.salvar("certo.pdf")
        self.assertEqual((len(juntos), primeiro <= juntos), (2, True))
        for chamada in depois.call_args_list:
            chamada.args[0]()
        self.assertEqual({nome for _, nome in privacidade.arquivos_guardados()} - self.antes, juntos - primeiro)

    def test_o_tirado_sai(self):
        self.assertEqual(len(self.salvar("errado.pdf")), 1)
        self.assertEqual(self.salvar(remover_anexo_0="1"), set())


class SobrasDoGestorTest(ComPedidos):
    def test_email_sai_do_painel_e_do_cadastro_dos_colegas(self):
        raiz = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        linha = GestorAutorizado.objects.create(email=self.chefe.email, situacao=GestorAutorizado.AUTORIZADO)
        self.entrar(raiz)
        self.client.post(reverse("admin:intra_gestorautorizado_delete", args=[linha.pk]), {"post": "yes"})
        do_dono = PerfilSolicitante.objects.filter(user=self.dono)
        do_dono.update(nome_gestor="Chefe", email_gestor=self.chefe.email.upper())
        do_financeiro = PerfilSolicitante.objects.filter(user=self.financeiro)
        do_financeiro.update(nome_gestor="Outro", email_gestor=self.outro_gestor.email)
        self.assertContains(self.client.get("/admin/"), self.chefe.email)
        self.excluir(self.chefe)
        self.assertNotContains(self.client.get("/admin/"), self.chefe.email)
        self.assertEqual(do_dono.values_list("nome_gestor", "email_gestor").get(), ("", ""))
        self.assertEqual(do_financeiro.values_list("nome_gestor", "email_gestor").get(), ("Outro", self.outro_gestor.email))

    def test_cnpj_so_fica_para_quem_pediu(self):
        PerfilSolicitante.objects.update(tipo_pessoa="PJ", cnpj="11.222.333/0001-81")
        for pessoa, cnpj in ((self.chefe, ""), (self.dono, "11.222.333/0001-81")):
            with self.subTest(pessoa.username):
                self.excluir(pessoa)
                self.assertEqual(PerfilSolicitante.objects.get(user_id=pessoa.pk).cnpj, cnpj)


class ExcluirTest(ComPedidos):
    def test_quem_nao_tem_nome_nao_deixa_o_email(self):
        """Sem nome no cadastro a pessoa aparece pelo e-mail, e ele não pode ficar no lugar do nome."""
        for digitado in ("", "Dono@example.test"):
            with self.subTest(digitado):
                pessoa = self.pessoa(f"sem-nome{len(digitado)}")
                PerfilSolicitante.objects.filter(user=pessoa).update(nome_solicitante=digitado)
                pago = self.aprovada(
                    user=pessoa, pago=True, concluido=True, status=S.STATUS_CONCLUIDO, concluido_em=timezone.now()
                )
                self.excluir(User.objects.get(pk=pessoa.pk))
                self.assertEqual(PerfilSolicitante.objects.get(user=pessoa).nome_solicitante, "Pessoa excluída")
                self.assertContains(
                    self.entrar(self.financeiro).get("/ultimos-reembolsos/?tabela_atual=concluidos"), "Pessoa excluída"
                )
                self.assertEqual(self.client.get(f"/reembolso/{pago.pk}/pdf/").status_code, 200)

    def test_nome_com_arroba_que_nao_e_email_continua(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(nome_solicitante="Loja @centro")
        self.excluir(User.objects.get(pk=self.dono.pk))
        self.assertEqual(PerfilSolicitante.objects.get(user=self.dono).nome_solicitante, "Loja @centro")

    def test_guarda_o_pago_e_apaga_o_resto(self):
        rejeitado = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        rascunho = self.solicitacao(status=S.STATUS_RASCUNHO)
        apagado, guardado = self.anexar(rejeitado), self.pago.itens.get().anexo
        privacidade.pedir_exclusao(self.dono)
        self.entrar(self.dono)
        sessao_do_dono = self.client.cookies["sessionid"].value
        self.client.cookies.clear()
        self.entrar(self.financeiro)
        self.assertContains(self.acao(self.dono, "excluir", senha=SENHA), "Dados pessoais exclu")

        self.assertEqual(list(S.objects.filter(pk__in=[rejeitado.pk, rascunho.pk])), [])
        self.assertFalse(apagado.storage.exists(apagado.name))
        self.assertTrue(guardado.storage.exists(guardado.name))
        self.pago.refresh_from_db()
        self.assertEqual(self.pago.pix_chave, "PIX-SECRETA")
        dono = User.objects.get(pk=self.dono.pk)
        self.assertFalse(dono.is_active or dono.email or dono.has_usable_password())
        self.assertNotIn("dono", dono.username)
        perfil = PerfilSolicitante.objects.get(user=dono)
        self.assertEqual(perfil.nome_solicitante, "Dono")
        self.assertEqual(perfil.chave_pix + perfil.cpf_pix + perfil.banco_pix, "")
        self.assertEqual(mail.outbox[-1].to, ["dono@example.test"])
        self.assertEqual(PedidoExclusao.objects.get().situacao, PedidoExclusao.ATENDIDO)

        # O financeiro continua vendo o pagamento, e a pessoa some da lista de cadastros.
        self.assertContains(self.client.get("/ultimos-reembolsos/?tabela_atual=concluidos"), "Dono")
        self.assertEqual(self.client.get(f"/reembolso/{self.pago.pk}/pdf/").status_code, 200)
        self.assertNotContains(self.client.get("/gestao-cadastros/"), "Dono")
        self.assertEqual(self.client.get(f"/gestao-cadastros/{dono.pk}/editar/").status_code, 302)
        # A sessão antiga e a senha deixam de valer.
        self.client.cookies.clear()
        self.client.cookies["sessionid"] = sessao_do_dono
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertFalse(self.client.login(email="dono@example.test", password=SENHA))

    def test_sem_pedido_pago_a_conta_some_inteira(self):
        self.solicitacao(user=self.colega, status=S.STATUS_RASCUNHO)
        self.excluir(self.colega)
        self.assertFalse(User.objects.filter(pk=self.colega.pk).exists())
        self.assertFalse(S.objects.filter(user_id=self.colega.pk).exists())

    def test_gestor_excluido_deixa_o_nome_e_perde_a_autorizacao(self):
        GestorAutorizado.objects.create(email=self.chefe.email, situacao=GestorAutorizado.AUTORIZADO)
        rascunho = self.solicitacao(status=S.STATUS_RASCUNHO)
        self.excluir(self.chefe)
        self.pago.refresh_from_db()
        self.assertEqual(self.pago.aprovado_por_gestor_id, self.chefe.pk)
        self.assertFalse(GestorAutorizado.objects.exists())
        self.assertFalse(RegraUsuario.objects.filter(user=self.chefe).exists())
        rascunho.refresh_from_db()
        self.assertIsNone(rascunho.nome_gestor)

    def test_documento_assinado_continua_integro(self):
        sol = self.aprovada(pago=True, status=S.STATUS_PAGO_AGUARDANDO_ASSINATURAS, aprovado_por_gestor=self.chefe)
        doc = assinaturas.preparar(sol)
        for pessoa in (self.dono, self.chefe):
            assinaturas.assinar(sol, pessoa, doc.sha256, "1.1.1.1", "teste")
        self.excluir(self.dono)
        sol.refresh_from_db()
        self.assertTrue(assinaturas.completa(sol))
        with assinaturas.pdf_final(sol, doc) as final:
            self.assertTrue(final.read().startswith(b"%PDF"))

    def test_pedido_antigo_guarda_os_dados_bancarios_que_vinham_do_cadastro(self):
        S.objects.filter(pk=self.pago.pk).update(forma_pagamento=None, pix_chave=None)
        self.excluir(self.dono)
        self.pago.refresh_from_db()
        self.assertEqual((self.pago.forma_pagamento, self.pago.pix_chave), ("PIX", "chave"))

    def test_so_e_mail_sai_do_historico(self):
        """Pedido antigo tem o nome do gestor no lugar do e-mail, e o nome pode ser uma palavra qualquer."""
        sol = self.aprovada(pago=True, concluido=True, gestor=self.outro_gestor, nome_gestor="Rosa")
        registro = sol.historico.create(acao="Editada", descricao="Descrição: Rosa → Lilás")
        self.excluir(self.outro_gestor)
        registro.refresh_from_db()
        self.assertEqual(registro.descricao, "Descrição: Rosa → Lilás")

    def test_impedimentos(self):
        self.solicitacao(gestor=self.outro_gestor, nome_gestor=self.outro_gestor.email)
        admin = User.objects.create_superuser("raiz", "raiz@example.test", SENHA)
        for pessoa in (self.dono, self.outro_gestor, self.financeiro, admin):
            with self.subTest(pessoa.username), self.assertRaises(privacidade.NaoPodeExcluir):
                self.excluir(pessoa)
            self.assertTrue(User.objects.get(pk=pessoa.pk).is_active)
        with override_settings(DEMO=True), self.assertRaises(privacidade.NaoPodeExcluir):
            self.excluir(self.colega)

    def test_ultima_pessoa_do_financeiro_nao_sai(self):
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.excluir(outra)
        self.assertIn("única pessoa do financeiro", " ".join(privacidade.impedimentos(self.financeiro)))

    def test_so_o_financeiro_com_a_senha_exclui(self):
        for pessoa, dados in ((self.colega, {"senha": SENHA}), (self.financeiro, {"senha": "errada"})):
            self.entrar(pessoa)
            self.acao(self.dono, "excluir", **dados)
            self.assertTrue(User.objects.get(pk=self.dono.pk).is_active)

    def test_excluir_pedido_apaga_os_arquivos(self):
        anexo = self.pago.itens.get().anexo
        S.objects.filter(pk=self.pago.pk).update(pago=False, concluido=False)
        self.entrar(self.financeiro)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("intra:reembolso_admin_excluir", args=[self.pago.pk]))
        self.assertFalse(anexo.storage.exists(anexo.name))


@override_settings(PRAZO_GUARDA_ANOS=5)
class PrazoTest(ComPedidos):
    def limpar(self, *args):
        saida = StringIO()
        with self.captureOnCommitCallbacks(execute=True):
            call_command("limpar_dados", *args, stdout=saida)
        return saida.getvalue()

    def test_so_apaga_o_vencido_e_so_com_confirmar(self):
        antigo = self.aprovada(
            pago=True, concluido=True, status=S.STATUS_CONCLUIDO,
            concluido_em=timezone.now() - timedelta(days=365 * 5 + 10),
        )
        anexo = self.anexar(antigo)
        self.assertIn("Seriam apagados: 1 pedido", self.limpar())
        self.assertTrue(S.objects.filter(pk=antigo.pk).exists())
        self.assertIn("Apagados: 1 pedido", self.limpar("--confirmar"))
        self.assertEqual(list(S.objects.all()), [self.pago])
        self.assertFalse(anexo.storage.exists(anexo.name))
        self.assertTrue(anexo.storage.exists(self.pago.itens.get().anexo.name))

    def test_nome_some_quando_o_ultimo_pedido_vence(self):
        self.excluir(self.dono)
        self.limpar("--confirmar")
        self.assertTrue(User.objects.filter(pk=self.dono.pk).exists())
        S.objects.filter(pk=self.pago.pk).update(concluido_em=timezone.now() - timedelta(days=2000))
        self.limpar("--confirmar")
        self.assertFalse(User.objects.filter(pk=self.dono.pk).exists())

    def test_arquivo_que_nao_saiu_nao_conta_como_apagado(self):
        armazenamento = self.pago.itens.get().anexo.storage
        velho = armazenamento.save("reembolsos/anexos/velho.pdf", ContentFile(b"x"))
        ontem = (timezone.now() - timedelta(days=2)).timestamp()
        os.utime(armazenamento.path(velho), (ontem, ontem))
        with patch.object(type(armazenamento), "delete", side_effect=OSError("sem acesso")):
            saida = StringIO()
            with self.assertRaisesMessage(CommandError, "1 arquivo(s) não foram apagados"):
                call_command("limpar_dados", "--confirmar", stdout=saida)
            self.assertIn(" 0 arquivo(s)", saida.getvalue())
        self.assertIn(" 1 arquivo(s)", self.limpar("--confirmar"))

    def test_arquivo_sem_dono_espera_um_dia(self):
        anexo = self.pago.itens.get().anexo
        velho = anexo.storage.save("reembolsos/anexos/velho.pdf", ContentFile(b"x"))
        novo = anexo.storage.save("reembolsos/anexos/novo.pdf", ContentFile(b"x"))
        ontem = (timezone.now() - timedelta(days=2)).timestamp()
        os.utime(anexo.storage.path(velho), (ontem, ontem))
        self.limpar("--confirmar")
        self.assertFalse(anexo.storage.exists(velho))
        self.assertTrue(anexo.storage.exists(novo))
        self.assertTrue(anexo.storage.exists(anexo.name))

    def test_arquivo_que_some_durante_a_lista_nao_para_a_limpeza(self):
        guarda = self.pago.itens.get().anexo.storage
        soltos = [guarda.save(f"reembolsos/anexos/{nome}.pdf", ContentFile(b"x")) for nome in ("sumiu", "velho")]
        ontem = (timezone.now() - timedelta(days=2)).timestamp()
        for nome in soltos:
            os.utime(guarda.path(nome), (ontem, ontem))
        lista = list(privacidade.arquivos_guardados())
        guarda.delete(soltos[0])
        with patch.object(privacidade, "arquivos_guardados", return_value=lista):
            self.assertEqual([nome for _, nome in privacidade.arquivos_sem_dono()], [soltos[1]])
