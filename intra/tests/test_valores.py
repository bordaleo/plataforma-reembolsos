"""Valores em centavos exatos, km calculado no servidor e nenhum item perdido em silêncio."""
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile

from intra import assinaturas, situacao
from intra.models import HistoricoReembolso, ItemReembolso, TipoDespesa

from .base import BaseReembolso, PDF, S

URL = "/reembolso/"


class ValoresTest(BaseReembolso):
    def setUp(self):
        super().setUp()
        TipoDespesa.objects.update_or_create(codigo="DESLOCAMENTO", defaults={"nome": "Carro", "exige_km": True})

    def item(self, n, **campos):
        dados = {
            "tipo_despesa": "REFEICAO", "cod_despesa": "1", "data_despesa": "2026-12-01",
            "descricao": f"item {n}", "valor": "10,00", "km": "",
            "anexo": SimpleUploadedFile("nota.pdf", PDF),
        }
        dados.update(campos)
        return {f"{campo}_{n}": valor for campo, valor in dados.items() if valor is not None}

    def carro(self, n=0, **campos):
        return self.item(n, **{"tipo_despesa": "DESLOCAMENTO", **campos})

    def enviar(self, *itens, user=None, url=URL, **campos):
        dados = {"centro_custo": "Comercial", "nome_gestor": self.chefe.email, **campos}
        for item in itens:
            dados.update(item)
        return self.entrar(user or self.dono).post(url, dados)

    def avisos(self, resposta):
        return [str(m) for m in resposta.context["messages"] if m.level_tag != "info"]

    def assertRecusa(self, erro, *itens, **campos):
        resposta = self.enviar(*itens, **campos)
        self.assertEqual(resposta.status_code, 200)
        self.assertEqual(self.avisos(resposta), [erro])
        self.assertFalse(S.objects.exists())

    # --- Valor digitado ---

    def test_formatos_aceitos(self):
        casos = {
            "1.234,56": "1234.56", "1234.56": "1234.56", "1234,56": "1234.56", "1234": "1234.00",
            "10,5": "10.50", "1,005": "1.01", "9.999.999.999,99": "9999999999.99",
        }
        for texto, gravado in casos.items():
            with self.subTest(texto):
                self.enviar(self.item(0, valor=texto))
                sol = S.objects.latest("pk")
                self.assertEqual((str(sol.valor_total), str(sol.itens.get().valor)), (gravado, gravado))

    def test_recusa_valor_invalido(self):
        # "1.234" pode ser mil ou um e pouco; a máscara da tela nunca manda isso.
        for texto in ("abc", "NaN", "Infinity", "-5", "-5,00", "1e3", "1E3", "1.234", "1,2,3", "1_000", "12.34,56", "١٢"):
            with self.subTest(texto):
                self.assertRecusa("Item 1: valor inválido. Use o formato 1.234,56.", self.item(0, valor=texto))

    def test_recusa_valor_que_nao_cabe_no_banco(self):
        for texto in ("10000000000", "9.999.999.999,995", "9" * 5000):
            with self.subTest(texto[:20]):
                self.assertRecusa("Item 1: valor grande demais.", self.item(0, valor=texto))

    def test_recusa_total_que_nao_cabe_no_banco(self):
        self.assertRecusa(
            "O valor total do pedido é grande demais.",
            self.item(0, valor="9.999.999.999,99"), self.item(1, valor="0,01"),
        )

    def test_soma_exata(self):
        self.enviar(*(self.item(n, valor="0,10") for n in range(3)))
        self.assertEqual(S.objects.get().valor_total, Decimal("0.30"))

    # --- Nenhum item some ---

    def test_diz_qual_item_esta_errado(self):
        casos = {
            "Item 2: valor inválido. Use o formato 1.234,56.": {"valor": "abc"},
            "Item 2: informe o valor.": {"valor": ""},
            "Item 2: escolha o tipo de despesa.": {"tipo_despesa": ""},
        }
        for erro, campos in casos.items():
            with self.subTest(erro):
                # O item 5 é a segunda linha da tela: os do meio foram removidos.
                self.assertRecusa(erro, self.item(0), self.item(5, **campos))

    def test_linha_vazia_e_ignorada(self):
        vazia = self.item(1, tipo_despesa="", cod_despesa="", data_despesa="", descricao="", valor=" ", anexo=None)
        self.enviar(self.item(0), vazia)
        self.assertEqual(S.objects.get().itens.count(), 1)

    def test_indice_estranho_nao_derruba_a_tela(self):
        self.enviar(self.item(0), {"valor_²": "1,00"})
        self.assertEqual(S.objects.get().itens.count(), 1)

    # --- Quilômetros ---

    def test_km_calculado_no_servidor(self):
        casos = {"0,95": "1.05", "1.15": "1.27", "4,35": "4.79", "100": "110.00", "1.234,5": "1357.95"}
        for km, valor in casos.items():
            with self.subTest(km):
                self.enviar(self.carro(km=km, valor="9.999,00"))
                sol = S.objects.latest("pk")
                self.assertEqual((sol.valor_total, sol.itens.get().valor), (Decimal(valor), Decimal(valor)))

    def test_pagina_aberta_antes_da_atualizacao(self):
        """O script antigo mandava o km sem arredondar, com ponto. No valor em reais, "1.234" segue recusado."""
        casos = {"12.345": ("12.35", "13.59"), "1.234": ("1.23", "1.35"), "1234.5678": ("1234.57", "1358.03"),
                 "0.30000000000000004": ("0.30", "0.33")}
        for km, (guardado, valor) in casos.items():
            with self.subTest(km):
                itens = self.carro(km=km, valor="13,58"), self.item(1)
                for acao in ("enviar", "rascunho"):
                    self.enviar(*itens, acao=acao)
                    sol = S.objects.latest("pk")
                    carro, outro = sol.itens.order_by("pk")
                    self.assertEqual((str(carro.km), str(carro.valor), outro.valor), (guardado, valor, 10))
                    self.assertEqual(sol.valor_total, Decimal(valor) + 10)
                    sol.delete()

    def test_pagina_antiga_no_reenvio_e_na_edicao_do_financeiro(self):
        def velho():
            return self.carro(km="12.345", valor="13,58")

        sol = self.solicitacao(status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        self.enviar(velho(), editar_id=sol.pk)
        self.assertEqual(self.itens_de(sol), [("item 0", "13.59", "12.35")])
        sol = self.aprovada()
        self.editar_admin(sol, velho())
        self.assertEqual(self.itens_de(sol), [("item 0", "13.59", "12.35")])

    def test_km_dispensa_o_valor_da_tela(self):
        for valor in ("", "abc", None):
            with self.subTest(valor):
                self.enviar(self.carro(km="10", valor=valor))
                self.assertEqual(S.objects.latest("pk").valor_total, 11)

    def test_recusa_km_ausente_ou_invalido(self):
        casos = {
            "": "informe os quilômetros.",
            "-10": "km inválido. Use o formato 1.234,56.",
            "NaN": "km inválido. Use o formato 1.234,56.",
            "1e3": "km inválido. Use o formato 1.234,56.",
            "1.234.567": "km inválido. Use o formato 1.234,56.",
            "100000000": "km grande demais.",
        }
        for km, erro in casos.items():
            with self.subTest(km):
                self.assertRecusa(f"Item 1: {erro}", self.carro(km=km, valor="50,00"))

    def test_tipo_sem_km_ignora_o_km(self):
        for km in ("30", "abc"):
            with self.subTest(km):
                self.enviar(self.item(0, km=km))
                item = S.objects.latest("pk").itens.get()
                self.assertEqual((item.valor, item.km), (10, None))

    # --- Rascunho ---

    def test_rascunho_aceita_incompleto(self):
        self.enviar(self.carro(valor="0,00"), self.item(1, tipo_despesa="", valor=""), acao="rascunho")
        self.assertEqual(len(self.avisos(self.client.get("/meus-reembolsos/"))), 1)  # só o de salvo
        sol = S.objects.get()
        self.assertEqual((sol.status, sol.valor_total), (S.STATUS_RASCUNHO, 0))
        self.assertEqual([(i.valor, i.km) for i in sol.itens.all()], [(0, None), (0, None)])

    def test_rascunho_avisa_o_que_nao_guardou(self):
        casos = {
            "Item 2: valor inválido.": [self.item(0), self.item(1, valor="1e3")],
            "Item 1: km inválido.": [self.carro(km="abc")],
            "Item 1: informe os quilômetros. No rascunho ficou zero.": [self.carro(km="", valor="50,00")],
            "O valor total do pedido é grande demais.": [self.item(n, valor="9.999.999.999,99") for n in range(2)],
        }
        for aviso, itens in casos.items():
            with self.subTest(aviso):
                resposta = self.enviar(*itens, acao="rascunho")
                self.assertRedirects(resposta, "/meus-reembolsos/", fetch_redirect_response=False)
                self.assertEqual(S.objects.latest("pk").itens.count(), len(itens))
                self.assertIn(aviso, self.avisos(self.client.get("/meus-reembolsos/"))[0])

    def test_dado_bancario_grande_demais(self):
        """O banco não confere o tamanho dos campos cifrados."""
        campos = {"forma_pagamento": "PIX", "pix_chave": "x" * 101}
        erro = "Chave PIX: use até 100 caracteres."
        self.assertRecusa(erro, self.item(0), **campos)
        self.enviar(self.item(0), acao="rascunho", **campos)
        self.assertIsNone(S.objects.get().pix_chave)
        self.assertIn(erro, self.avisos(self.client.get("/meus-reembolsos/"))[0])

    def test_dado_bancario_com_caractere_nulo(self):
        """Cifrado ele passaria pelo PostgreSQL, e a volta da migração parava nele."""
        campos = {"forma_pagamento": "PIX", "pix_chave": "ab\x00cd", "transf_banco": "Banco\x00"}
        erros = [f"{nome}: há um caractere inválido. Digite de novo." for nome in ("Chave PIX", "Banco (Transferência)")]
        resposta = self.enviar(self.item(0), **campos)
        self.assertEqual(self.avisos(resposta), erros)
        self.assertFalse(S.objects.exists())
        self.enviar(self.item(0), acao="rascunho", **campos)
        sol = S.objects.get()
        self.assertEqual((sol.pix_chave, sol.transf_banco), (None, None))
        self.assertIn(erros[0], self.avisos(self.client.get("/meus-reembolsos/"))[0])

    # --- Edição ---

    def editar_admin(self, sol, *itens):
        url = f"/reembolso/{sol.pk}/editar-admin/"
        return self.enviar(*itens, user=self.financeiro, url=url, versao=situacao.versao(sol.pk))

    def test_financeiro_tambem_tem_o_km_calculado(self):
        sol = self.aprovada()
        self.editar_admin(sol, self.carro(km="0,95", valor="500,00"))
        sol.refresh_from_db()
        self.assertEqual((sol.valor_total, sol.itens.get().valor), (Decimal("1.05"), Decimal("1.05")))

    def pedido_com_km(self, *itens):
        """Pedido aprovado, com valores de outra regra. Cada item: (descrição, valor, km)."""
        sol = self.aprovada(valor_total=sum(Decimal(valor) for _, valor, _ in itens))
        sol.itens.all().delete()
        for descricao, valor, km in itens:
            ItemReembolso.objects.create(
                solicitacao=sol, tipo_despesa="DESLOCAMENTO", cod_despesa="1", data_despesa="2026-12-01",
                descricao=descricao, valor=valor, km=km, anexo=SimpleUploadedFile("nota.pdf", PDF),
            )
        return sol

    def itens_de(self, sol):
        sol.refresh_from_db()
        self.assertEqual(sol.valor_total, sum(i.valor for i in sol.itens.all()))
        return [(i.descricao, str(i.valor), i.km and str(i.km)) for i in sol.itens.order_by("pk")]

    def test_abrir_e_salvar_nao_muda_o_que_foi_aprovado(self):
        """10,06 / 1,10 = 9,15, e 9,15 x 1,10 = 10,07: refazer a conta mudaria o valor."""
        for km in (None, "9.15"):
            with self.subTest(km):
                sol = self.pedido_com_km(("item 0", "10.06", km))
                antes = assinaturas.retrato(sol)
                self.editar_admin(sol, self.carro(km="9.15", valor="10,06", anexo=None))
                self.assertEqual(self.itens_de(sol), [("item 0", "10.06", km)])
                depois = assinaturas.retrato(sol)
                self.assertEqual(depois[1], antes[1])  # a assinatura continua valendo
                self.editar_admin(sol, self.carro(km="9.16", valor="10,06", anexo=None))
                self.assertEqual(self.itens_de(sol), [("item 0", "10.08", "9.16")])

    def test_valor_adulterado_pelo_financeiro_e_recalculado(self):
        sol = self.pedido_com_km(("item 0", "10.06", "9.15"))
        self.editar_admin(sol, self.carro(km="9.15", valor="500,00", anexo=None))
        self.assertEqual(self.itens_de(sol), [("item 0", "10.07", "9.15")])

    def test_trocar_para_um_tipo_com_km_refaz_a_conta(self):
        sol = self.pedido_com_km(("item 0", "10.06", None))
        sol.itens.update(tipo_despesa="REFEICAO")
        self.editar_admin(sol, self.carro(km="9.15", valor="10,06", anexo=None))
        self.assertEqual(self.itens_de(sol), [("item 0", "10.07", "9.15")])

    def test_valor_guardado_segue_o_item_e_nao_a_posicao(self):
        """Dois itens com o mesmo km e valores antigos diferentes."""
        dois = ("item 0", "10.05", "9.15"), ("item 1", "10.06", "9.15")
        a, b = (self.carro(n, km="9.15", valor=v, anexo=None) for n, v in ((0, "10,05"), (1, "10,06")))
        trocados = [
            self.carro(0, km="9.15", valor="10,06", descricao="item 1", anexo=None),
            self.carro(1, km="9.15", valor="10,05", descricao="item 0", anexo=None),
        ]
        repetido = self.carro(2, km="9.15", valor="10,06")
        casos = {
            "iguais": ([a, b], [("item 0", "10.05"), ("item 1", "10.06")]),
            "tirou o primeiro": ([b], [("item 1", "10.06")]),
            "trocou de lugar": (trocados, [("item 1", "10.06"), ("item 0", "10.05")]),
            "copiou um deles": ([a, b, repetido], [("item 0", "10.05"), ("item 1", "10.06"), ("item 2", "10.07")]),
        }
        for nome, (enviados, esperado) in casos.items():
            with self.subTest(nome):
                sol = self.pedido_com_km(*dois)
                self.editar_admin(sol, *enviados)
                self.assertEqual([i[:2] for i in self.itens_de(sol)], esperado)

    def test_solicitante_nao_aproveita_valor_guardado(self):
        """Só o que o financeiro já viu é mantido: no reenvio, a conta é refeita."""
        sol = self.solicitacao(valor_total=900, status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO)
        sol.itens.update(tipo_despesa="DESLOCAMENTO", valor=900, km=10)
        self.enviar(self.carro(km="10", valor="900,00"), editar_id=sol.pk)
        sol.refresh_from_db()
        self.assertEqual(sol.valor_total, 11)

    def test_erro_do_financeiro_preserva_o_pedido(self):
        sol = self.aprovada()
        resposta = self.editar_admin(sol, self.carro(km="", valor="500,00"))
        self.assertEqual(self.avisos(resposta), ["Item 1: informe os quilômetros."])
        sol.refresh_from_db()
        self.assertEqual((sol.valor_total, sol.itens.get().descricao), (10, "recibo"))

    def test_historico_so_registra_valor_que_mudou(self):
        for texto, mudou in (("1.234,56", False), ("1.234,57", True)):
            with self.subTest(texto):
                sol = self.aprovada(valor_total=Decimal("1234.56"))
                self.editar_admin(sol, self.item(0, valor=texto))
                historico = HistoricoReembolso.objects.filter(solicitacao=sol).latest("pk").descricao
                self.assertEqual("Valor total" in historico, mudou)

    def test_pedido_antigo_sem_km(self):
        """A tela recebe o km vazio, calcula 50,00 / 1,10 = 45,45 e o valor volta igual."""
        sol = self.solicitacao(
            valor_total=50, centro_custo="Comercial", status=S.STATUS_REJEITADO, status_gestor=S.STATUS_REJEITADO,
        )
        sol.itens.all().delete()
        ItemReembolso.objects.create(
            solicitacao=sol, tipo_despesa="DESLOCAMENTO", cod_despesa="1", data_despesa="2026-12-01",
            descricao="item 0", valor=50, anexo=SimpleUploadedFile("nota.pdf", PDF),
        )
        tela = self.entrar(self.dono).get(f"{URL}?editar={sol.pk}").context["tela"]
        self.assertEqual([(i["valor"], i["km"]) for i in tela["solicitacao"]["itens"]], [(50.0, None)])

        igual = self.carro(km="45.45", valor="50,00", anexo=None)
        resposta = self.enviar(igual, editar_id=sol.pk, forma_pagamento="PIX", pix_chave="PIX-SECRETA")
        self.assertEqual(resposta.url, f"{URL}?editar={sol.pk}")  # nenhuma alteração detectada
        self.enviar(igual, editar_id=sol.pk, forma_pagamento="PIX", pix_chave="PIX-SECRETA", centro_custo="Outro")
        item = sol.itens.get()
        self.assertEqual((item.valor, item.km), (50, Decimal("45.45")))
