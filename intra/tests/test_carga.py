"""Carga por planilha: erros por linha, tudo ou nada, e nada do que existe muda."""
from datetime import date
from io import BytesIO
from unittest import mock
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from openpyxl import Workbook, load_workbook

from intra import carga, gestores
from intra.models import CentroCusto, GestorAutorizado, PerfilSolicitante, Programa, RegraUsuario
from intra.views import acesso

from .base import S, BaseReembolso

User = get_user_model()
URL = "/carga/"


def planilha(pessoas=(), programas=(), codigos=(), titulos=None, nome="cadastros.xlsx"):
    livro = Workbook()
    livro.remove(livro.active)
    for aba, linhas in zip(carga.ABAS, (pessoas, programas, codigos)):
        folha = livro.create_sheet(aba)
        folha.append((titulos or {}).get(aba, carga.ABAS[aba]))
        for linha in linhas:
            folha.append(linha)
    return arquivo(livro, nome)


def arquivo(livro, nome="cadastros.xlsx"):
    saida = BytesIO()
    livro.save(saida)
    return SimpleUploadedFile(nome, saida.getvalue())


class CargaTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        self.entrar(self.financeiro)

    def conferir(self, *args, **kwargs):
        resposta = self.client.post(URL, {"planilha": planilha(*args, **kwargs)})
        self.assertEqual(resposta.status_code, 200, [str(m) for m in get_messages(resposta.wsgi_request)])
        return resposta

    def erros(self, *args, **kwargs):
        resposta = self.conferir(*args, **kwargs)
        self.assertNotIn("conferida", resposta.context)
        return resposta.context["plano"].erros

    def gravar(self, *args, **kwargs):
        conferida = self.conferir(*args, **kwargs).context["conferida"]
        return self.client.post(URL, {"conferida": conferida}, follow=True)

    def recusada(self, planilha_):
        resposta = self.client.post(URL, {"planilha": planilha_}, follow=True)
        return " ".join(str(m) for m in resposta.context["messages"])

    def retrato(self):
        return [list(m.objects.order_by("pk").values()) for m in (User, PerfilSolicitante, RegraUsuario, GestorAutorizado, Programa, CentroCusto)]

    def test_grava_as_tres_abas(self):
        resposta = self.gravar(
            [("Ana Lima", "Ana@Empresa.com ", "Sim"), ("Beto", "beto@empresa.com", None)],
            [("Escola Aberta",)], [("escola aberta", "2.10", "Transporte"), ("Escola Aberta", "2.11", "Hotel")],
        )
        self.assertContains(resposta, "Cadastrados: 2 pessoas, 1 programa, 2 códigos.")
        ana, beto = (User.objects.get(username=f"{nome}@empresa.com") for nome in ("ana", "beto"))
        self.assertEqual((ana.email, ana.perfil_solicitante.nome_solicitante), ("ana@empresa.com", "Ana Lima"))
        self.assertFalse(ana.has_usable_password())
        self.assertEqual([list(p.regras_usuario.values_list("role", flat=True)) for p in (ana, beto)], [["gestor"], []])
        self.assertEqual(GestorAutorizado.objects.get(email="ana@empresa.com").decidido_por, self.financeiro)
        self.assertEqual(
            list(CentroCusto.objects.filter(CODIGO__startswith="2.1").values_list("PROGRAMA", "CODIGO", "DESCRICAO").order_by("CODIGO")),
            [("Escola Aberta", "2.10", "Transporte"), ("Escola Aberta", "2.11", "Hotel")],
        )

    def test_conferir_nao_grava(self):
        antes = self.retrato()
        resposta = self.conferir([("Ana", "ana@empresa.com", "sim")], [("Novo",)], [("Novo", "1.1", "D")])
        self.assertContains(resposta, "Ana · ana@empresa.com · <strong>gestor</strong>")
        self.assertEqual(self.retrato(), antes)

    def test_cada_erro_diz_a_aba_e_a_linha(self):
        antes = self.retrato()
        achados = self.erros(
            [("Ana", "ana@empresa.com", "sim"), ("", "sem-nome@empresa.com", ""), ("Torto", "torto@", ""), ("Vazio", "", ""),
             ("Ana 2", "ANA@empresa.com", ""), ("Caio", "caio@empresa.com", "talvez"), ("Fin", self.financeiro.email, "sim"), ("x" * 201, "longo@empresa.com", "")],
            [("P" * 51,), ("Novo",), ("NOVO",)],
            [("Novo", "1.1", ""), ("Sumido", "1.2", "D"), ("Novo", "9" * 51, "D"), ("Novo", "1.3", "D"), ("novo", "1.3", "E"), ("Novo", "1.4", "d" * 201)],
        )
        self.assertEqual([(aba, linha) for aba, linha, _ in achados], [
            *(("Pessoas", n) for n in (3, 4, 5, 6, 7, 8, 9)), ("Programas", 2), ("Programas", 4), *(("Códigos", n) for n in (2, 3, 4, 6, 7)),
        ])
        textos = " ".join(texto for _, _, texto in achados)
        for trecho in ("falta o nome", "falta o e-mail", "já está na linha 2", "sim ou não", "é do financeiro", "Descrição", '"Sumido" não existe'):
            self.assertIn(trecho, textos)
        self.assertEqual(self.retrato(), antes)

    def test_codigo_que_o_excel_trocou_e_recusado(self):
        Programa.objects.create(nome="P")
        achados = self.erros(codigos=[("P", 2.1, "D"), ("P", date(2026, 1, 2), "D"), ("P", 7, "D")])
        self.assertEqual([linha for _, linha, _ in achados], [2, 3])
        self.assertIn("um zero no fim se perde", achados[0][2])
        self.assertIn("em data", achados[1][2])

    def test_zeros_na_frente_ficam(self):
        Programa.objects.create(nome="P")
        livro = Workbook()
        livro.active.title = "Códigos"
        livro.active.append(carga.ABAS["Códigos"])
        livro.active.append(("P", 7, "D"))
        livro.active["B2"].number_format = "000"
        resposta = self.client.post(URL, {"planilha": arquivo(livro)})
        self.assertEqual(resposta.context["plano"].codigos, [("P", "007", "D")])

    def test_o_que_existe_nao_muda(self):
        Programa.objects.create(nome="Antigo", ativo=False)
        CentroCusto.objects.create(PROGRAMA="Antigo", CODIGO="1.1", DESCRICAO="Como era", ativo=False)
        antes = self.retrato()
        resposta = self.conferir(
            [("Outro Nome", self.dono.email.upper(), ""), ("X", self.chefe.email, "não")], [("ANTIGO",)], [("antigo", "1.1", "Outra")]
        )
        self.assertNotIn("conferida", resposta.context)
        self.assertContains(resposta, "Nada para cadastrar")
        self.assertEqual(resposta.context["plano"].ja_existem, 4)
        avisos = " ".join(resposta.context["plano"].avisos)
        self.assertIn("já é gestor e continua", avisos)
        self.assertIn("outra descrição", avisos)
        self.assertEqual(self.retrato(), antes)

    def test_quem_ja_tem_conta_vira_gestor_e_o_pedido_anda(self):
        sol = self.solicitacao(nome_gestor=self.colega.email, gestor=None)
        GestorAutorizado.objects.create(email=self.colega.email)
        mail.outbox.clear()
        resposta = self.gravar([("Colega", self.colega.email, "sim")])
        self.assertContains(resposta, "1 pessoa que já tinha conta virou gestora")
        sol.refresh_from_db()
        self.assertEqual(sol.gestor, self.colega)
        self.assertEqual([m.to for m in mail.outbox], [[self.colega.email]])

    def test_conta_desativada_nao_vira_gestora(self):
        User.objects.filter(pk=self.colega.pk).update(is_active=False)
        plano = self.conferir([("Colega", self.colega.email, "sim")]).context["plano"]
        self.assertFalse(plano.tem_novo)
        self.assertIn("desativada", plano.avisos[0])

    def test_falha_no_meio_desfaz_tudo(self):
        conferida = self.conferir([("Ana", "ana@empresa.com", ""), ("Beto", "beto@empresa.com", "sim")], [("Novo",)]).context["conferida"]
        antes = self.retrato()
        with mock.patch.object(gestores, "autorizar", side_effect=gestores.NaoPodeAutorizar("Não deu.")):
            resposta = self.client.post(URL, {"conferida": conferida}, follow=True)
        self.assertContains(resposta, "Não deu. Nada foi gravado.")
        self.assertEqual(self.retrato(), antes)

    def test_mudanca_depois_da_conferencia(self):
        conferida = self.conferir([("Ana", "ana@empresa.com", "")], [("Novo",)]).context["conferida"]
        self.pessoa("intrusa")
        User.objects.create_user("ana@empresa.com", "outro@empresa.com", "x")  # ocupa o nome de usuário
        resposta = self.client.post(URL, {"conferida": conferida}, follow=True)
        self.assertContains(resposta, "nada foi gravado")
        self.assertFalse(Programa.objects.filter(nome="Novo").exists())

    def test_gravar_duas_vezes_nao_repete(self):
        conferida = self.conferir([("Ana", "ana@empresa.com", "")], [("Novo",)], [("Novo", "1.1", "D")]).context["conferida"]
        for _ in range(2):
            self.client.post(URL, {"conferida": conferida})
        self.assertEqual(User.objects.filter(email="ana@empresa.com").count(), 1)
        self.assertEqual(CentroCusto.objects.filter(PROGRAMA="Novo").count(), 1)

    def test_selo_mexido_vencido_ou_de_outra_pessoa(self):
        conferida = self.conferir([("Ana", "ana@empresa.com", "")]).context["conferida"]
        antes = self.retrato()
        self.assertContains(self.client.post(URL, {"conferida": conferida[:-2] + "xx"}, follow=True), "Envie a planilha de novo")
        with mock.patch.object(carga, "VALIDADE", 0), mock.patch("django.core.signing.time.time", return_value=9e9):
            self.assertContains(self.client.post(URL, {"conferida": conferida}, follow=True), "venceu")
        outra = self.pessoa("outra", RegraUsuario.ROLE_GESTOR_ADMINISTRATIVO)
        self.assertContains(self.entrar(outra).post(URL, {"conferida": conferida}, follow=True), "outra pessoa")
        self.assertEqual(self.retrato()[4:], antes[4:])
        self.assertFalse(User.objects.filter(email="ana@empresa.com").exists())

    def test_so_o_financeiro(self):
        conferida = self.conferir([("Ana", "ana@empresa.com", "")]).context["conferida"]
        for quem in (self.dono, self.chefe, self.colega):
            with self.subTest(quem.username):
                self.entrar(quem)
                self.assertEqual(self.client.post(URL, {"conferida": conferida}).status_code, 403)
                self.assertEqual(self.client.post(URL, {"planilha": planilha(programas=[("N",)])}).status_code, 403)
                self.assertEqual(self.client.get("/carga/modelo/").status_code, 403)

    def test_quem_perde_o_papel_enquanto_espera_nao_grava(self):
        dados, _ = carga.ler(planilha(programas=[("Novo",)]))
        RegraUsuario.objects.filter(user=self.financeiro).delete()
        with self.assertRaisesMessage(carga.NaoDa, "restrito"):
            carga.gravar(dados, self.financeiro)
        self.assertFalse(Programa.objects.filter(nome="Novo").exists())

    def test_arquivo_que_nao_serve(self):
        bomba = BytesIO()
        with ZipFile(bomba, "w", ZIP_DEFLATED) as pacote:
            pacote.writestr("xl/workbook.xml", b"0" * (carga.MAIOR_ABERTO + 1))
        torto = BytesIO()
        with ZipFile(torto, "w") as pacote:
            pacote.writestr("nada.txt", "x")
        outra = Workbook()
        for esperado, enviado in (
            ("não abre", SimpleUploadedFile("a.xlsx", b"nome;email")),
            ("não abre", SimpleUploadedFile("a.xlsx", torto.getvalue())),
            ("grande demais por dentro", SimpleUploadedFile("a.xlsx", bomba.getvalue())),
            ("passa de 2 MB", SimpleUploadedFile("a.xlsx", b"x" * (2 * 1024 * 1024 + 1))),
            ("não tem as abas", arquivo(outra)),
            ("está vazia", planilha()),
            ("a primeira linha precisa ter", planilha([("a@b.com", "Ana", "")], titulos={"Pessoas": ("E-mail", "Nome", "Gestor")})),
            ("mais de 1000 linhas", planilha(programas=[(f"P{n}",) for n in range(1001)])),
        ):
            with self.subTest(esperado):
                self.assertIn(esperado, self.recusada(enviado))
        self.assertIn("Escolha a planilha", " ".join(str(m) for m in self.client.post(URL, {}, follow=True).context["messages"]))

    def test_modelo_volta_vazio_e_guarda_texto(self):
        resposta = self.client.get("/carga/modelo/")
        self.assertIn("está vazia", self.recusada(SimpleUploadedFile("m.xlsx", resposta.content)))
        livro = load_workbook(BytesIO(resposta.content))
        for aba, colunas in carga.ABAS.items():
            self.assertEqual([c.value for c in livro[aba][1]], list(colunas))
            self.assertEqual({c.number_format for c in livro[aba][carga.MAIS_LINHAS + 1]}, {"@"})
        livro["Programas"]["A2"] = "Novo"
        self.assertEqual(self.client.post(URL, {"planilha": arquivo(livro)}).context["plano"].programas, ["Novo"])

    def test_linhas_em_branco_no_meio_nao_param_a_leitura(self):
        plano = self.conferir(programas=[("Um",), (None,), ("  ",), ("Dois",)]).context["plano"]
        self.assertEqual(plano.programas, ["Um", "Dois"])

    def test_texto_da_planilha_nao_vira_pagina(self):
        self.assertNotContains(self.conferir([("<script>x</script>", "ana@empresa.com", "")]), "<script>x")

    @override_settings(CADASTROS_POR_HORA=2)
    def test_carga_nao_gasta_o_limite_de_contas_novas(self):
        self.gravar([(f"P{n}", f"p{n}@empresa.com", "") for n in range(5)])
        self.assertTrue(acesso._conta_do_primeiro_acesso("nova@empresa.com")[1])

    def test_pedido_que_esperava_a_conta_e_ligado_sem_dar_o_proprio(self):
        sol = self.solicitacao(nome_gestor="ana@empresa.com", gestor=None, status_gestor=S.STATUS_PENDENTE)
        self.gravar([("Ana", "ana@empresa.com", "sim")])
        sol.refresh_from_db()
        self.assertEqual(sol.gestor.email, "ana@empresa.com")
