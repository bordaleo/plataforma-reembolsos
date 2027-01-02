"""Carga por planilha: erros por linha, tudo ou nada, e nada do que existe muda."""
import re
import tracemalloc
from datetime import date
from io import BytesIO
from unittest import mock
from zipfile import ZIP_BZIP2, ZIP_DEFLATED, ZipFile

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from openpyxl import Workbook, load_workbook

from intra import carga, gestores, planilha as leitura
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

    def test_diz_o_que_esta_inativo_e_continua(self):
        Programa.objects.create(nome="Escola Velha", ativo=False)
        Programa.objects.create(nome="Campo")
        for codigo, ativo in (("1", False), ("2", True), ("3", False), ("3", True)):
            CentroCusto.objects.create(PROGRAMA="Campo", CODIGO=codigo, DESCRICAO="a", ativo=ativo)
        velha = "O programa Escola Velha está inativo e continua assim: não aparece em Pedir reembolso."
        codigos = [("escola velha", "7", "a"), ("Escola Velha", "8", "a"), *(("Campo", n, "a") for n in "123")]
        plano = self.conferir((), [("Escola Velha",), ("Campo",)], codigos).context["plano"]
        self.assertEqual(plano.avisos, [
            velha, "O código 1 de Campo está inativo e continua assim: não aparece em Pedir reembolso.",
        ])
        self.assertEqual(self.conferir((), (), codigos[:1]).context["plano"].avisos, [velha])
        self.assertEqual(self.conferir((), [("Escola Velha",)]).context["plano"].avisos, [velha])
        self.gravar((), [("Escola Velha",)], codigos)
        self.assertFalse(Programa.objects.get(nome="Escola Velha").ativo)

    def test_conta_os_erros_e_nao_as_linhas(self):
        self.assertContains(self.conferir((), (), [(1.5, 2.1, date(2026, 1, 1))]), ">3 erros. Nada foi gravado.")
        self.assertContains(self.conferir((), [("a" * 51,)]), ">1 erro. Nada foi gravado.")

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

    def codigos_escritos(self, *celulas):
        """Uma planilha só com códigos, cada um com o valor e o formato pedidos."""
        Programa.objects.get_or_create(nome="P")
        livro = Workbook()
        livro.active.title = "Códigos"
        livro.active.append(carga.ABAS["Códigos"])
        for linha, (valor, formato) in enumerate(celulas, 2):
            livro.active.append(("P", valor, "D"))
            livro.active.cell(linha, 2).number_format = formato
        return self.client.post(URL, {"planilha": arquivo(livro)}).context["plano"]

    def test_numero_mostrado_de_outro_jeito_e_recusado(self):
        estranhos = [(1100, "#,##0"), (2, "0.00"), (1234, "000.000"), (7, '"A-"0'), (1, "0%")]
        achados = self.codigos_escritos(*estranhos, (8, "General"), (9, "@")).erros
        self.assertEqual([linha for _, linha, _ in achados], [2, 3, 4, 5, 6])
        self.assertIn("mostra o número de um jeito", achados[0][2])

    def test_formula_com_erro_e_so_sinais_sao_recusados(self):
        achados = self.erros(
            [("#N/A", "a@empresa.com", ""), ("Ana", "b@empresa.com", "✓"), ("Beto", "c@empresa.com", "*"), ("Caio", "d@empresa.com", "да"),
             ("Dora", "e@empresa.com", "\u200b")], [("#REF!",)],
        )
        self.assertEqual([(aba, linha) for aba, linha, _ in achados], [*(("Pessoas", n) for n in (2, 3, 4, 5)), ("Programas", 2)])
        self.assertIn("fórmula", achados[0][2])
        self.assertIn('"✓"', achados[1][2])

    def test_autorizado_antes_entra_como_gestor_e_a_conferencia_avisa(self):
        GestorAutorizado.objects.create(email="ana@empresa.com", situacao=GestorAutorizado.AUTORIZADO)
        plano = self.conferir([("Ana", "ana@empresa.com", "não")]).context["plano"]
        self.assertIn("entra como gestor", " ".join(plano.avisos))

    def test_avisos_de_quem_foi_recusado(self):
        for quem in (self.colega.email, "ana@empresa.com"):
            GestorAutorizado.objects.create(email=quem, situacao=GestorAutorizado.RECUSADO)
        linhas = [("Colega", self.colega.email, "sim"), ("Ana", "ana@empresa.com", "sim")]
        self.assertEqual(" ".join(self.conferir(linhas).context["plano"].avisos).count("passa a ser gestor"), 2)
        User.objects.filter(pk=self.colega.pk).update(is_active=False)
        self.assertEqual(" ".join(self.conferir(linhas).context["plano"].avisos).count("passa a ser gestor"), 1)

    def test_so_grava_quem_a_tela_mostrou(self):
        conferida = self.conferir([("Chefe", self.chefe.email, "sim")], [("Novo",)]).context["conferida"]
        self.chefe.regras_usuario.all().delete()
        GestorAutorizado.objects.update_or_create(email=self.chefe.email, defaults={"situacao": GestorAutorizado.RECUSADO})
        self.assertContains(self.client.post(URL, {"conferida": conferida}, follow=True), "mudaram depois da conferência")
        self.assertFalse(self.chefe.regras_usuario.exists())
        self.colega.email = "outro@empresa.com"
        conferida = self.conferir([("Colega", User.objects.get(pk=self.colega.pk).email, "")], [("Novo",)]).context["conferida"]
        self.colega.save()
        self.assertContains(self.client.post(URL, {"conferida": conferida}, follow=True), "mudaram depois da conferência")

    def test_aba_com_outro_nome_e_avisada(self):
        livro = load_workbook(planilha(programas=[("Novo",)]))
        livro["Pessoas"].title = "Pessoas RH"
        livro.create_sheet(carga.AJUDA)
        avisos = self.client.post(URL, {"planilha": arquivo(livro)}).context["plano"].avisos
        self.assertEqual(len(avisos), 1)
        self.assertIn("Pessoas RH", avisos[0])

    def test_programa_gravado_com_dois_espacos_ou_acento_solto(self):
        Programa.objects.create(nome="Escola  Aberta")
        Programa.objects.create(nome="Sa\u0303o Joa\u0303o")
        plano = self.conferir(programas=[("Escola  Aberta",)], codigos=[("escola aberta", "1.1", "D"), ("São João", "1.2", "D")]).context["plano"]
        self.assertEqual((plano.programas, plano.erros), ([], []))
        self.assertEqual([p for p, _, _ in plano.codigos], ["Escola  Aberta", "Sa\u0303o Joa\u0303o"])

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
        self.client.post(URL, {"conferida": conferida})
        self.assertContains(self.client.post(URL, {"conferida": conferida}, follow=True), "já estava cadastrado")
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
        dados, *_ = carga.ler(planilha(programas=[("Novo",)]))
        RegraUsuario.objects.filter(user=self.financeiro).delete()
        with self.assertRaisesMessage(carga.NaoDa, "restrito"):
            carga.gravar(dados, [[], []], self.financeiro)
        self.assertFalse(Programa.objects.filter(nome="Novo").exists())

    def test_arquivo_que_nao_serve(self):
        bomba = BytesIO()
        with ZipFile(bomba, "w", ZIP_DEFLATED) as pacote:
            pacote.writestr("_rels/.rels", b"0" * (leitura.MAIOR_ABERTO + 1))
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

    def refeita(self, base, trocas=(), novas=None, compressao=ZIP_DEFLATED):
        """A planilha com pedaços trocados: (parte, antes, depois). `novas`: outras partes, {nome: conteúdo}."""
        saida = BytesIO()
        with ZipFile(base) as velho, ZipFile(saida, "w", compressao) as pacote:
            for parte in velho.namelist():
                texto = velho.read(parte).decode()
                for alvo, antes, depois in trocas:
                    if alvo == parte:
                        self.assertIn(antes, texto)
                        texto = texto.replace(antes, depois, 1)
                pacote.writestr(parte, texto)
            for nome, conteudo in (novas or {}).items():
                pacote.writestr(nome, conteudo)
        return SimpleUploadedFile("a.xlsx", saida.getvalue())

    def test_arquivo_pequeno_que_cresce_ao_abrir(self):
        def trocar(antes, depois, codificacao="utf-8"):
            novo = BytesIO()
            with ZipFile(planilha(programas=[("Novo",)])) as velho, ZipFile(novo, "w", ZIP_DEFLATED) as pacote:
                for parte in velho.namelist():
                    texto = velho.read(parte).decode()
                    if parte == "xl/worksheets/sheet2.xml":
                        self.assertIn(antes, texto)
                        texto = texto.replace(antes, depois, 1)
                    pacote.writestr(parte, texto.encode(codificacao if parte == "xl/worksheets/sheet2.xml" else "utf-8"))
            return SimpleUploadedFile("a.xlsx", novo.getvalue())

        muitos = leitura.MAIS_SINAIS
        for motivo, esperado, enviado in (
            ("marcas", "grande demais por dentro", trocar("</row>", "<c/>" * muitos + "</row>")),
            ("atributos", "grande demais por dentro", trocar("<row", "<x " + " ".join(f'a{n}=""' for n in range(muitos)) + "/><row")),
            ("quebras de linha", "grande demais por dentro", trocar("</row>", "</row>" + "\n" * muitos)),
            ("letras escapadas", "grande demais por dentro", trocar("</row>", "</row>" + "&#9;" * muitos)),
            ("codificação", "não abre", trocar("<worksheet", '<?xml version="1.0" encoding="UTF-7"?><worksheet')),
            ("codificação que não começa igual", "não abre", trocar("<worksheet", '<?xml version="1.0"?><worksheet', "cp037")),
            ("codificação longe do começo", "não abre", trocar("<worksheet", f'<?xml version="1.0"{" " * 600}encoding="UTF-7"?><worksheet')),
        ):
            chegou, abrir = [], leitura._montar
            with self.subTest(motivo), mock.patch.object(
                leitura, "_montar", side_effect=lambda dados: chegou.append(b"Programa<" in dados) or abrir(dados),
            ):
                self.assertIn(esperado, self.recusada(enviado))
                self.assertNotIn(True, chegou)  # a parte ruim nem é aberta
        for numero in ("100000000000", "0"):
            self.assertIn("não abre", self.recusada(trocar('<row r="2"', f'<row r="{numero}"')))
        self.assertIn("não abre", self.recusada(self.refeita(planilha(programas=[("Novo",)]), compressao=ZIP_BZIP2)))

    def test_recusa_planilha_com_doctype_em_qualquer_codificacao(self):
        for codificacao in ("utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32"):
            for antes in ("", " ", "\n"):
                xml = f'{antes}<!DOCTYPE a [<!ENTITY b "Novo">]><a>&b;</a>'.encode(codificacao)
                with self.subTest(codificacao, antes=antes):
                    enviada = self.refeita(planilha(programas=[("Novo",)]), novas={"xl/worksheets/outra.xml": xml}, trocas=[
                        ("xl/_rels/workbook.xml.rels", "worksheets/sheet2.xml", "worksheets/outra.xml"),
                    ])
                    self.assertIn("não abre", self.recusada(enviada))
                    if codificacao != "utf-32":  # esta o leitor nem conhece
                        self.assertRaises(leitura.NaoAbre, leitura._montar, xml)
        # Sem DOCTYPE também: os sinais do XML não seriam contados.
        for codificacao in ("utf-16", "utf-16-le"):
            pacote = mock.Mock(**{"getinfo.return_value": mock.Mock(compress_type=ZIP_DEFLATED, file_size=100)})
            pacote.open.return_value = BytesIO(" <a/>".encode(codificacao))
            livro = leitura.Planilha(planilha().read())
            livro.pacote = pacote
            self.assertRaises(leitura.NaoAbre, livro._abrir, "a.xml")

    def test_texto_enorme_nao_e_trocado(self):
        with mock.patch.object(leitura, "ESCAPADO", wraps=leitura.ESCAPADO) as escapado:
            self.assertEqual(leitura._sem_escape("_x0041_" * 300), "A" * 300)
            self.assertGreater(len(leitura._sem_escape("_x0041_" * 300 + "a")), leitura.MAIOR_TEXTO)
        self.assertEqual(escapado.sub.call_count, 1)

    def test_numero_com_algarismos_demais(self):
        """O Excel guarda 15: 10302501885851234 vira 10302501885851200."""
        for valor, passa in ((10**15 - 1, True), (10**15, False), (1.030250188585e16, False), (-(10**15), False)):
            erros = carga.ler(planilha([], [("Novo",)], [("Novo", valor, "Aluguel")]))[1]
            self.assertEqual(["15 algarismos" in motivo for _, _, motivo in erros], [] if passa else [True], valor)

    def test_celula_mesclada_com_as_de_baixo(self):
        livro = load_workbook(planilha([("Ana", "ana@empresa.com", "sim"), ("Bia", "bia@empresa.com", ""), ("Caio", "caio@empresa.com", "sim")]))
        folha = livro["Pessoas"]
        folha.merge_cells("C2:C3")
        folha.merge_cells("C4:D4")  # para o lado, numa coluna que a carga não lê
        folha.merge_cells("A8:C12")  # vazia
        _, erros, _ = carga.ler(arquivo(livro))
        self.assertEqual([(linha, motivo[:28]) for _, linha, motivo in erros], [(2, "Gestor: a célula está mesclada"[:28])])

    def test_endereco_de_mescla(self):
        self.assertEqual([leitura._mesclada(f) for f in ("C2:C4", "$C$2:$C$4", "aa10:AB12")], [(2, 3), (2, 3), (10, 27)])
        for sem_efeito in ("C2:D2", "C2", "", "A:A", "2:4", "C2:C" + "4" * 100, "A" * 100 + "2:C4", "C2:C4 "):
            self.assertIsNone(leitura._mesclada(sem_efeito))
        with mock.patch.object(leitura, "_coluna", wraps=leitura._coluna) as coluna:
            faixa = f'</sheetData><mergeCells><mergeCell ref="{"A" * 100_000}1:A2"/></mergeCells>'
            enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/worksheets/sheet2.xml", "</sheetData>", faixa)])
            self.assertEqual(carga.ler(enviada)[0]["Programas"], [[2, "Novo"]])
        self.assertLess(max(len(chamada.args[0]) for chamada in coluna.call_args_list), 20)

    def test_aba_sem_ligacao_e_booleano_estranho(self):
        for troca in (
            ("xl/workbook.xml", 'r:id="rId2"', 'r:id="rId99"'),
            ("xl/worksheets/sheet2.xml", "</row></sheetData>", '</row><row><c t="b"><v>TRUE</v></c></row></sheetData>'),
        ):
            self.assertIn("não abre", self.recusada(self.refeita(planilha(programas=[("Novo",)]), [troca])))

    def test_texto_comprido_repetido(self):
        """Guardado uma vez no arquivo, o texto pode ser usado por muitas células, e cada letra é olhada em cada uma."""
        enviada = planilha([("a" * 301, "a@empresa.com", ""), ("B" * 101, "b@empresa.com", ""), (" " * 301, None, None)])
        with mock.patch.object(carga, "nome_visivel", wraps=carga.nome_visivel) as olhar:
            erros = carga.ler(enviada)[1]
        self.assertEqual([(linha, motivo) for _, linha, motivo in erros], [(n, "Nome: o texto passa de 300 letras.") for n in (2, 4)])
        self.assertLess(max(len(chamada.args[0]) for chamada in olhar.call_args_list), 300)

    def test_nome_de_aba_comprido(self):
        aba = '<sheet xmlns:r="x" name="' + "\u0301\u0316" * 5000 + '" sheetId="9" r:id="rId1"/></sheets>'
        enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/workbook.xml", "</sheets>", aba)])
        with mock.patch.object(carga.unicodedata, "normalize", wraps=carga.unicodedata.normalize) as acentos:
            self.assertEqual(carga.ler(enviada)[0]["Programas"], [[2, "Novo"]])
        self.assertLessEqual(max(len(chamada.args[1]) for chamada in acentos.call_args_list), 100)

    def test_tamanho_escrito_errado(self):
        """O zipfile, sem dizer quanto ler, abriria tudo antes de ver que o tamanho escrito é outro."""
        saida, folha = BytesIO(), "xl/worksheets/sheet2.xml"
        with ZipFile(planilha(programas=[("Novo",)])) as velho, ZipFile(saida, "w", ZIP_DEFLATED) as pacote:
            for parte in velho.namelist():
                conteudo = velho.read(parte)
                pacote.writestr(parte, conteudo + b" " * 20_000_000 * (parte == folha))
                pacote.getinfo(parte).file_size = len(conteudo)
        livro = leitura.Planilha(saida.getvalue())
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        with self.assertRaises(leitura.NaoAbre):
            livro.linhas(dict(livro.abas)["Programas"], 1)
        self.assertLess(tracemalloc.get_traced_memory()[1], 10_000_000)

    def test_endereco_de_xmlns_nao_entra_no_nome(self):
        """Repetido em cada nome diferente, um endereço comprido pede muita memória."""
        raiz = leitura._montar(b'<x:a xmlns:x="endereco"><x:b x:c="1"/></x:a>')
        self.assertEqual([raiz.tag, raiz[0].tag, raiz[0].attrib], ["x:a", "x:b", {"x:c": "1"}])

    def test_texto_numa_celula_com_formato_de_data(self):
        livro = load_workbook(planilha(programas=[("Novo",)]))
        livro["Programas"]["A2"].number_format = "dd/mm/yyyy"
        self.assertEqual(carga.ler(arquivo(livro))[:2], ({"Pessoas": [], "Programas": [[2, "Novo"]], "Códigos": []}, []))

    def test_outro_prefixo_na_ligacao_da_aba(self):
        with ZipFile(planilha()) as pacote:
            livro = pacote.read("xl/workbook.xml").decode()
        outro = livro.replace("r:id=", "rel:id=").replace("xmlns:r=", "xmlns:rel=")
        self.assertNotEqual(livro, outro)
        enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/workbook.xml", livro, outro)])
        self.assertEqual(carga.ler(enviada)[0]["Programas"], [[2, "Novo"]])

    def test_marcas_com_prefixo(self):
        with ZipFile(planilha(programas=[("Novo",)])) as pacote:
            folha = pacote.read("xl/worksheets/sheet2.xml").decode()
        com_prefixo = re.sub(r"<(/?)(?=[a-zA-Z])", r"<\1x:", folha).replace(" xmlns=", " xmlns:x=")
        enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/worksheets/sheet2.xml", folha, com_prefixo)])
        self.assertEqual(carga.ler(enviada)[0]["Programas"], [[2, "Novo"]])

    def test_texto_em_muitos_pedacos_vem_junto(self):
        montador = mock.Mock(wraps=leitura.TreeBuilder())
        with mock.patch.object(leitura, "TreeBuilder", return_value=montador):
            self.assertEqual(leitura._montar(b"<a><![CDATA[" + b"b]" * 1000 + b"]]></a>").text, "b]" * 1000)
        self.assertLess(montador.data.call_count, 5)

    def test_abas_demais(self):
        aba = '<sheet xmlns:r="x" name="Outra" sheetId="9" r:id="rId1"/>'
        for quantas, passa in ((leitura.MAIS_ABAS - 3, True), (leitura.MAIS_ABAS - 2, False)):  # fora as três do modelo
            enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/workbook.xml", "</sheets>", aba * quantas + "</sheets>")])
            if passa:
                self.assertEqual(carga.ler(enviada)[0]["Programas"], [[2, "Novo"]])
            else:
                self.assertIn("grande demais", self.recusada(enviada))

    def test_texto_demais_para_o_formulario_de_gravar(self):
        with self.settings(DATA_UPLOAD_MAX_MEMORY_SIZE=10_100):
            self.assertIn("texto demais", self.recusada(planilha(programas=[("Novo",)])))
        self.assertFalse(Programa.objects.filter(nome="Novo").exists())

    def test_so_junta_o_caminho_do_que_abre(self):
        """O caminho do livro pode ter milhares de pastas, e as ligações serem milhares também."""
        ligacoes = "".join(f'<Relationship Id="z{n}" Type="x/theme" Target="t{n}"/>' for n in range(50)) + "</Relationships>"
        enviada = self.refeita(planilha(programas=[("Novo",)]), [("xl/_rels/workbook.xml.rels", "</Relationships>", ligacoes)])
        with mock.patch.object(leitura, "_parte", wraps=leitura._parte) as juntar:
            carga.ler(enviada)
        self.assertEqual(juntar.call_count, 5)  # o livro, os estilos e as três abas

    def test_formato_comprido(self):
        livro = load_workbook(planilha(programas=[("Novo",)]))
        livro["Programas"]["A2"].number_format = "[Red" * 1000
        with mock.patch.object(leitura, "is_date_format", return_value=False) as olhar:
            self.assertEqual(carga.ler(arquivo(livro))[0]["Programas"], [[2, "Novo"]])
        self.assertEqual(max(len(chamada.args[0]) for chamada in olhar.call_args_list), leitura.MAIOR_FORMATO)

    def test_so_abre_o_que_a_carga_usa(self):
        """Gráfico, vínculo, imagem e nome definido não são lidos: nem pesam, nem impedem a leitura."""
        livro = load_workbook(planilha([("Ana", "ana@empresa.com", "")], [("Novo",)]))
        livro.create_sheet("Notas").append(("x",))
        livro.create_chartsheet("Gráfico")
        cheia = self.refeita(
            arquivo(livro),
            [("xl/workbook.xml", "</sheets>", '</sheets><definedNames><definedName name="_xlnm.Print_Titles">' + "$A" * 30_000 + "</definedName></definedNames>")],
            {"customXml/item1.xml": '<?xml version="1.0" encoding="utf-16"?><a/>'.encode("utf-16"),
             "xl/media/image1.svg": "<!DOCTYPE svg><svg/>", "xl/media/image2.png": b"0" * (leitura.MAIOR_ABERTO + 1)},
        )
        abertas, abrir = [], leitura.Planilha._abrir
        with mock.patch.object(leitura.Planilha, "_abrir", lambda livro, parte: abertas.append(parte) or abrir(livro, parte)):
            plano = self.client.post(URL, {"planilha": cheia}).context["plano"]
        self.assertEqual(([p[0] for p in plano.pessoas], plano.programas, plano.erros), (["Ana"], ["Novo"], []))
        self.assertEqual([aviso[:11] for aviso in plano.avisos], ['A aba "Nota'])
        self.assertEqual(sorted(abertas), [
            "_rels/.rels", "xl/_rels/workbook.xml.rels", "xl/styles.xml", "xl/workbook.xml",
            *(f"xl/worksheets/sheet{n}.xml" for n in (1, 2, 3)),
        ])

    def test_abas_que_apontam_para_a_mesma_folha_contam_cada_uma(self):
        base = planilha(programas=[(f"P{n}",) for n in range(200)])
        with mock.patch.object(leitura, "MAIOR_ABERTO", 40_000):
            livro = leitura.Planilha(base.read())
            folha = livro.abas[1][1]
            with self.assertRaises(leitura.Grande):
                for _ in range(10):
                    livro.linhas(folha, 1)

    def test_modelo_cheio_cabe(self):
        """Com folga, também com as três abas no limite."""
        cheia = planilha(
            [(f"N{n}", f"n{n}@empresa.com", "não") for n in range(carga.MAIS_LINHAS)], [(f"P{n}",) for n in range(carga.MAIS_LINHAS)],
            [("P1", f"{n}", f"D{n}") for n in range(carga.MAIS_LINHAS)],
        )
        with mock.patch.object(leitura, "MAIS_SINAIS", leitura.MAIS_SINAIS // 3):
            dados, *_ = carga.ler(cheia)
        self.assertEqual([len(linhas) for linhas in dados.values()], [carga.MAIS_LINHAS] * 3)

    def test_textos_guardados_a_parte(self):
        """O Excel grava cada texto uma vez só, noutra parte do arquivo, e a célula traz o número dele."""
        partes = [("xl/_rels/workbook.xml.rels", "</Relationships>", '<Relationship Id="t" Type="x/sharedStrings" Target="textos.xml"/></Relationships>')]
        for celula, numero in (("A2", 1), ("B2", 0)):
            partes.append(("xl/worksheets/sheet1.xml", f'<c r="{celula}" t="inlineStr"><is><t>x</t></is></c>', f'<c r="{celula}" t="s"><v>{numero}</v></c>'))
        textos = '<?xml version="1.0"?><sst><si><t>ana@empresa.com</t></si><si><r><t>Ana </t></r><r><t>Lima</t></r></si></sst>'
        enviada = self.refeita(planilha([("x", "x", "")]), partes, {"xl/textos.xml": textos})
        self.assertEqual(carga.ler(enviada)[0]["Pessoas"], [[2, "Ana Lima", "ana@empresa.com", ""]])

    def test_jeitos_de_gravar_a_mesma_celula(self):
        """O Excel, o LibreOffice e o Google gravam de jeitos diferentes: sem o número da linha, com o texto em pedaços."""
        texto = '<c t="inlineStr"><is>{}</is></c>'.format
        titulos = '<row r="1">' + "".join(texto(f"<t>{nome}</t>") for nome in carga.ABAS["Pessoas"]) + "</row>"
        linhas = (
            "<row>" + texto("<r><t>Ana </t></r><r><t>Lima</t></r><rPh><t>x</t></rPh>") + texto("<t>ana@empresa.com</t>") + "</row>"
            '<row r="5"><c r="C5" t="b"><v>1</v></c><c r="A5" t="str"><v>Bia_x000D__x005F_x0041_</v></c><c r="B5" t="str"><v>bia@empresa.com</v></c>'
            '<c r="AA5"><v>9</v></c></row>'
            # Metade de uma letra não pode ser gravada: fica como estava escrito.
            '<row><c t="str"><v>Caio _xD83D_</v></c><c t="str"><v>caio@empresa.com</v></c><c t="b"><v>0</v></c></row>'
            '<row r="7"><c r="A7" t="d"><v>2026-01-02</v></c><c r="B7"><v>1E3</v></c><c r="C7" s="0"><v> </v></c></row>'
            '<row r="8"><c r="b8" t="str"><v>duda@empresa.com</v></c><c r="a8" t="str"><v>Duda</v></c><c r="c8" t="b"><v>true</v></c></row>'
            '<row r="9"><c r="A9" t="str"><v>45000</v></c><c r="B9" t="str"><v>x</v></c><c r="C9" t="str"><f>A1</f></c></row>'
            '<row r="1048576"><c r="A1048576"/></row>'
        )
        enviada = self.refeita(planilha(), [("xl/worksheets/sheet1.xml", "<sheetData>", f"<sheetData>{titulos}{linhas}</sheetData><x>"),
                                            ("xl/worksheets/sheet1.xml", "</sheetData><pageMargins", "</x><pageMargins")])
        dados, erros, _ = carga.ler(enviada)
        self.assertEqual(dados["Pessoas"], [
            [2, "Ana Lima", "ana@empresa.com", ""], [5, "Bia _x0041_", "bia@empresa.com", "sim"],
            [6, "Caio _xD83D_", "caio@empresa.com", "não"], [7, None, "1000", ""],
            [8, "Duda", "duda@empresa.com", "sim"], [9, "45000", "x", None],
        ])
        self.assertEqual([(linha, motivo[:20]) for _, linha, motivo in erros], [(7, "Nome: o Excel transf"), (9, "Gestor: a fórmula de")])

    def test_titulos_fora_da_primeira_linha(self):
        enviada = self.refeita(planilha([("Ana", "ana@empresa.com", "")]), [
            ("xl/worksheets/sheet1.xml", '<row r="2"', '<row r="3"'), ("xl/worksheets/sheet1.xml", '<row r="1"', '<row r="2"'),
        ])
        self.assertIn("a primeira linha precisa ter", self.recusada(enviada))

    def test_duas_abas_com_o_mesmo_nome_sem_contar_o_acento(self):
        livro = load_workbook(planilha(programas=[("Novo",)]))
        livro.create_sheet("codigos")
        self.assertIn("mais de uma aba Códigos", self.recusada(arquivo(livro)))

    def test_formula_que_ninguem_calculou_e_erro_na_linha(self):
        """O openpyxl grava a fórmula sem o resultado, como outros programas que não calculam."""
        achados = self.erros([("Ana", "ana@empresa.com", '=IF(1=1,"sim","")'), ("Bia", "bia@empresa.com", ""), ('="C"', '="c"', '="sim"')])
        self.assertEqual([(aba, linha) for aba, linha, _ in achados], [("Pessoas", 2)] + [("Pessoas", 4)] * 3)
        self.assertIn("Gestor: a fórmula desta célula está sem resultado", achados[0][2])

    def test_formula_com_resultado_vale_e_a_vazia_e_vazia(self):
        novo = BytesIO()
        with ZipFile(planilha([("Ana", "ana@empresa.com", "="), ("Bia", "bia@empresa.com", "=")])) as velho, ZipFile(novo, "w") as pacote:
            for parte in velho.namelist():
                texto = velho.read(parte).decode()
                if parte == "xl/worksheets/sheet1.xml":
                    for linha, valor in ((2, "sim"), (3, "")):
                        texto, vezes = re.subn(
                            rf'<c r="C{linha}"[^>]*>.*?</c>', f'<c r="C{linha}" t="str"><f>A1</f><v>{valor}</v></c>', texto,
                        )
                        self.assertEqual(vezes, 1)
                pacote.writestr(parte, texto)
        plano = self.client.post(URL, {"planilha": SimpleUploadedFile("a.xlsx", novo.getvalue())}).context["plano"]
        self.assertEqual((plano.erros, plano.pessoas), ([], [("Ana", "ana@empresa.com", True), ("Bia", "bia@empresa.com", False)]))

    def test_gestores_demais_numa_planilha(self):
        with mock.patch.object(carga, "MAIS_GESTORES", 2):
            linhas = [("G", self.colega.email, "sim"), *((f"G{n}", f"g{n}@empresa.com", "sim") for n in range(3)), ("P", "p@empresa.com", "")]
            self.assertEqual([(linha, texto[:29]) for _, linha, texto in self.erros(linhas)], [(4, "daqui em diante passa de 2 ge")])
            self.assertEqual(self.conferir([linhas[0], linhas[1], linhas[4]]).context["plano"].erros, [])

    def test_email_que_cresce_em_minusculas(self):
        comprido = "x" * 60 + "@" + ".".join(["\u0130" * 20] * 9) + ".com"
        self.assertLessEqual(len(comprido), 254)
        self.assertIn("até 254", self.erros([("A", comprido, "")])[0][2])

    def test_emails_iguais_no_que_vira_nome_de_usuario(self):
        base = "b" * 64 + "@" + ".".join(["c" * 60] * 2)
        achados = self.erros([("A", base + ".um.com", ""), ("B", base + ".dois.com", "")])
        self.assertEqual([linha for _, linha, _ in achados], [3])
        self.assertIn("começa igual ao e-mail da linha 2. Os dois não cabem", achados[0][2])

    def test_avisos_aos_gestores_nao_seguram_a_tela(self):
        self.solicitacao(nome_gestor=self.colega.email, gestor=None)
        GestorAutorizado.objects.create(email=self.colega.email)
        with mock.patch("intra.segundo_plano.depois") as depois:
            self.gravar([("Colega", self.colega.email, "sim")])
        self.assertEqual([len(chamada.args[2]) for chamada in depois.call_args_list if chamada.args[0].__name__ == "_avisar_gestores"], [1])

    def test_travar_muitos_emails(self):
        """Uma condição por e-mail passava do que o SQLite aceita numa consulta."""
        self.assertEqual(gestores.travar(*(f"p{n}@empresa.com" for n in range(1100)), pedidos=True), {})

    def test_pedidos_travados_pelo_nome_e_pela_conta(self):
        pelo_nome = self.solicitacao(nome_gestor="ANA@empresa.com", gestor=None)
        pela_conta = self.solicitacao(nome_gestor="antigo@empresa.com", gestor=self.colega)
        self.solicitacao(nome_gestor="outro@empresa.com", gestor=None)
        self.solicitacao(nome_gestor="ana@empresa.com", gestor=None, pago=True)
        self.assertEqual(set(gestores._abertos(["ana@empresa.com", self.colega.email])), {pelo_nome, pela_conta})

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
