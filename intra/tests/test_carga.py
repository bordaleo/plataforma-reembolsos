"""Carga por planilha: erros por linha, tudo ou nada, e nada do que existe muda."""
import re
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

        entidade = '<!DOCTYPE a [<!ENTITY b "bbbb">]><worksheet'
        for motivo, esperado, enviado in (
            ("entidade", "não abre", trocar("<worksheet", entidade)),
            ("entidade escondida", "não abre", trocar("<worksheet", entidade, "utf-16")),
            ("marcas", "grande demais por dentro", trocar("</row>", "<c/>" * carga.MAIS_MARCAS + "</row>")),
            ("codificação", "não abre", trocar("<worksheet", '<?xml version="1.0" encoding="UTF-7"?><worksheet')),
            ("codificação que não começa igual", "não abre", trocar("<worksheet", '<?xml version="1.0"?><worksheet', "cp037")),
            ("codificação longe do começo", "não abre", trocar("<worksheet", f'<?xml version="1.0"{" " * 600}encoding="UTF-7"?><worksheet')),
            ("folha com prefixo", "grande demais por dentro", trocar("</row>", "</row>" + "<x:sheet />" * carga.MAIS_ABAS)),
            ("folha com acento no prefixo", "grande demais por dentro", trocar("</row>", "</row>" + "<é:sheet />" * carga.MAIS_ABAS)),
            ("row", "não abre", trocar('<row r="2"', '<row r="100000000000"')),
        ):
            # Só o último chega: os outros nem passam pelo openpyxl, que montaria tudo na memória.
            abrir = mock.patch.object(carga, "load_workbook", side_effect=AssertionError if "row" not in motivo else load_workbook)
            with self.subTest(motivo), mock.patch.object(carga, "ULTIMA_LINHA", 5000), abrir as aberto:
                self.assertIn(esperado, self.recusada(enviado))
                self.assertEqual(aberto.called, "row" in motivo)

    def test_muitas_abas(self):
        livro = load_workbook(planilha(programas=[("Novo",)]))
        for n in range(carga.MAIS_ABAS - 3):
            livro.create_sheet(f"Outra {n}")
        self.assertEqual(self.client.post(URL, {"planilha": arquivo(livro)}).context["plano"].programas, ["Novo"])
        livro.create_sheet("Mais uma")
        with mock.patch.object(carga, "load_workbook", side_effect=AssertionError):
            self.assertIn("grande demais por dentro", self.recusada(arquivo(livro)))

    def test_folha_grande_lida_por_muitas_abas(self):
        livro = load_workbook(planilha(programas=[(f"P{n}",) for n in range(200)]))
        for n in range(10):
            livro.create_sheet(f"Outra {n}")
        for limite, passa in ((22_000, True), (20_000, False)):  # a folha tem 1.624 marcas, e as abas são 13
            with mock.patch.object(carga, "MAIS_LEITURAS", limite):
                resposta = self.client.post(URL, {"planilha": arquivo(livro)}, follow=True)
                self.assertEqual("plano" in resposta.context, passa)

    def test_modelo_cheio_cabe(self):
        cheia = planilha(*([(f"N{n}", f"n{n}@empresa.com", "")[:tamanho] for n in range(carga.MAIS_LINHAS)] for tamanho in (3, 1)))
        self.assertFalse(carga._conferir_por_dentro(cheia))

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
