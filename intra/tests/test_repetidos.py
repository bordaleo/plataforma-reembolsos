"""O mesmo comprovante em mais de uma despesa: quem pede e quem decide ficam sabendo, e nada é bloqueado."""
import time
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse
from openpyxl import load_workbook

from intra import privacidade, repetidos, situacao
from intra.models import ItemReembolso
from intra.nota import Nota

from . import test_valores
from .base import PDF, S
from .test_nota import ONTEM, chave, nfe

DE_NOVO = nfe() + b"\n"  # a mesma nota em outro arquivo
OUTRA = nfe(dia=ONTEM - timedelta(days=40))


class ComRepetidos(test_valores.ValoresTest):
    def pedir(self, user=None, conteudo=PDF, nome="nota.pdf", **campos):
        antes = set(S.objects.values_list("pk", flat=True))
        self.enviar(self.item(0, anexo=SimpleUploadedFile(nome, conteudo)), user=user, **campos)
        return S.objects.exclude(pk__in=antes).get()

    def avisos_de(self, sol, user):
        resposta = self.entrar(user).get(reverse("intra:reembolso_detalhe_gestor_json", args=[sol.pk]))
        return [item["repetido"] for item in resposta.json()["itens"]]

    def aviso_na_tela(self, user, conteudo=PDF, **campos):
        dados = {"anexo": SimpleUploadedFile("n.pdf", conteudo)} if conteudo else {}
        return self.entrar(user).post(reverse("intra:ler_nota"), {**dados, **campos}).json().get("repetido")


for _nome in [n for n in dir(test_valores.ValoresTest) if n.startswith("test_")]:
    setattr(ComRepetidos, _nome, None)


class MarcasTest(ComRepetidos):
    def test_guarda_o_arquivo_e_a_chave(self):
        item = self.pedir(conteudo=nfe(), nome="n.xml").itens.get()
        self.assertEqual((item.digital, item.chave_nota), (repetidos.digital(nfe()), chave()))
        with item.anexo.open("rb") as arquivo:
            self.assertEqual(arquivo.read(), nfe())

    def test_marca_vazia_nao_se_parece_com_nada(self):
        self.pedir()
        ItemReembolso.objects.update(digital="", chave_nota="")
        self.assertFalse(ItemReembolso.objects.filter(repetidos._iguais({""}, {""})).exists())
        self.assertEqual(repetidos.para_quem_pede(self.dono, "", ""), "")
        self.assertEqual(repetidos.para_o_financeiro("", "", None), "")

    def test_salvar_de_novo_mantem_a_marca_de_quem_ficou(self):
        sol = self.pedir(conteudo=nfe(), nome="n.xml", acao="rascunho")
        self.enviar(self.item(0, anexo=None), self.item(1), editar_id=sol.pk, acao="rascunho")
        self.assertEqual(
            list(sol.itens.values_list("digital", "chave_nota")),
            [(repetidos.digital(nfe()), chave()), (repetidos.digital(PDF), "")],
        )
        self.enviar(self.item(1, anexo=None), editar_id=sol.pk, acao="rascunho")  # o primeiro saiu
        self.assertEqual(sol.itens.get().digital, repetidos.digital(PDF))
        self.enviar(self.item(0, anexo=None), editar_id=sol.pk, acao="rascunho", remover_anexo_0="1")
        self.assertEqual((sol.itens.get().digital, sol.itens.get().chave_nota), ("", ""))


    def test_le_antes_da_transacao(self):
        """O teste já roda numa transação: conta quantas estão abertas quando a leitura começa."""
        abertas = []
        de_verdade = repetidos.nota.ler

        def ler(conteudo):
            abertas.append(len(connection.savepoint_ids))
            return de_verdade(conteudo)

        with patch.object(repetidos.nota, "ler", ler):
            fora = len(connection.savepoint_ids)
            sol = self.pedir(conteudo=nfe(), nome="n.xml", acao="rascunho")
            self.enviar(self.item(0), editar_id=sol.pk)
            sol.refresh_from_db()
            dados = {**self.item(0), "versao": situacao.versao(sol.pk), "centro_custo": sol.centro_custo, "nome_gestor": sol.nome_gestor,
                     "forma_pagamento": "PIX", "pix_chave": "x", "pix_banco": "B", "pix_cpf": "52998224725"}
            self.entrar(self.financeiro).post(reverse("intra:reembolso_admin_editar", args=[sol.pk]), dados)
        self.assertEqual(abertas, [fora] * 3)

    def test_o_prazo_e_um_so_para_o_envio(self):
        def ler(conteudo):
            time.sleep(0.3)
            return Nota(chave=chave())

        with patch.object(repetidos, "SEGUNDOS_PARA_LER", 0.2), patch.object(repetidos.nota, "ler", ler):
            self.enviar(*(self.item(n, anexo=SimpleUploadedFile("n.xml", nfe())) for n in range(3)))
        lidas = [(item.digital, item.chave_nota) for item in ItemReembolso.objects.order_by("pk")]
        marca = repetidos.digital(nfe())
        self.assertEqual(lidas, [(marca, chave()), (marca, ""), (marca, "")])  # sem tempo, resta o arquivo

    def test_arquivo_grande_demais_nem_e_lido(self):
        with patch("intra.comprovantes.MAIOR_ARQUIVO_MB", 0), patch.object(repetidos.nota, "ler") as ler:
            self.assertContains(self.enviar(self.item(0)), "passa de 0 MB")
        ler.assert_not_called()

    def test_saem_em_meus_dados(self):
        self.pedir(conteudo=nfe(), nome="n.xml")
        pacote = ZipFile(privacidade.copia(self.dono))
        aba = load_workbook(BytesIO(pacote.read("meus-dados.xlsx")))["Despesas"]
        linha = dict(zip(*([celula.value for celula in linha] for linha in aba.iter_rows())))
        self.assertEqual((linha["Marca do arquivo (SHA-256)"], linha["Chave da nota"]), (repetidos.digital(nfe()), chave()))
        self.assertContains(self.entrar(self.dono).get(reverse("intra:privacidade")), "Marca de cada comprovante")


class ParaQuemDecideTest(ComRepetidos):
    def test_dois_pdfs_diferentes_no_mesmo_pedido_nao_sao_a_mesma_nota(self):
        outro = SimpleUploadedFile("o.pdf", PDF + b"\n")
        self.enviar(self.item(0), self.item(1, anexo=outro))
        self.assertEqual(self.avisos_de(S.objects.get(), self.chefe), ["", ""])

    def test_gestor_ve_o_numero_e_o_financeiro_tambem_a_pessoa(self):
        primeiro, segundo = self.pedir(self.dono), self.pedir(self.colega)
        for sol, outro, nome in ((primeiro, segundo, "Colega"), (segundo, primeiro, "Dono")):
            self.assertEqual(self.avisos_de(sol, self.chefe), [f"O mesmo comprovante também está no pedido #{outro.pk}."])
            self.assertEqual(self.avisos_de(sol, self.financeiro), [f"O mesmo comprovante também está no pedido #{outro.pk} ({nome})."])
        self.assertContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "Comprovante repetido", 2)

    def test_em_mais_de_um(self):
        um, dois, tres = self.pedir(self.dono), self.pedir(self.dono), self.pedir(self.colega)
        self.assertEqual(self.avisos_de(tres, self.financeiro), [f"O mesmo comprovante também está nos pedidos #{um.pk}, #{dois.pk} (Dono)."])
        self.assertEqual(self.aviso_na_tela(self.dono), f"Este comprovante já está em outros pedidos seus: #{um.pk}, #{dois.pk}.")

    def test_a_mesma_nota_em_outro_arquivo(self):
        sol = self.pedir(conteudo=nfe(), nome="n.xml")
        outro = self.pedir(self.colega, conteudo=DE_NOVO, nome="n.xml")
        self.assertEqual(self.avisos_de(sol, self.chefe), [f"A mesma nota fiscal aparece também no pedido #{outro.pk}."])
        self.assertEqual(self.avisos_de(outro, self.financeiro), [f"A mesma nota fiscal aparece também no pedido #{sol.pk} (Dono)."])
        self.assertContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "Comprovante repetido", 2)
        terceiro = DE_NOVO + b"\n"
        self.assertEqual(self.aviso_na_tela(self.dono, terceiro), f"A nota fiscal deste comprovante já está em outro pedido seu: #{sol.pk}.")
        self.assertEqual(self.aviso_na_tela(self.chefe, terceiro), "A nota fiscal deste comprovante já está no pedido de outra pessoa.")

    def test_o_arquivo_num_pedido_e_so_a_nota_em_outro(self):
        um, dois = self.pedir(conteudo=nfe(), nome="n.xml"), self.pedir(self.colega, conteudo=DE_NOVO, nome="n.xml")
        tres = self.pedir(conteudo=nfe(), nome="n.xml")
        self.assertEqual(
            self.avisos_de(tres, self.chefe),
            [f"O mesmo comprovante também está no pedido #{um.pk}. A mesma nota fiscal aparece também no pedido #{dois.pk}."],
        )

    def test_o_mesmo_arquivo_nao_e_avisado_duas_vezes_pela_nota(self):
        self.enviar(*(self.item(n, anexo=SimpleUploadedFile("n.xml", nfe())) for n in range(2)), user=self.colega)
        sol = S.objects.get()
        self.assertEqual(self.avisos_de(sol, self.chefe)[0], "O mesmo comprovante também está neste pedido, item 2.")
        outro = self.pedir()
        self.assertEqual(
            self.aviso_na_tela(self.financeiro, nfe(), pedido=outro.pk), f"O mesmo comprovante também está no pedido #{sol.pk} (Colega).")

    def test_so_o_nome_de_quem_foi_citado(self):
        um, _, tres = self.pedir(self.dono), self.pedir(self.colega), self.pedir(self.colega)
        with patch.object(repetidos, "MAIS_CITADOS", 1), patch("intra.textos.MAIS_CITADOS", 1):
            self.assertEqual(self.avisos_de(tres, self.financeiro), [f"O mesmo comprovante também está nos pedidos #{um.pk} e mais 1 (Dono e mais 1 pessoa)."])

    def test_diz_quantas_pessoas_faltam(self):
        sol = self.pedir()
        molde = sol.itens.get()
        def mais(nomes):
            for nome in nomes:
                user = User.objects.create_user(nome.lower(), f"{nome.lower()}@e.example", first_name=nome)
                outro = S.objects.create(user=user, status=S.STATUS_PENDENTE, valor_total=1)
                ItemReembolso.objects.create(solicitacao=outro, tipo_despesa="X", descricao="x", valor=1, digital=molde.digital)
            return self.avisos_de(sol, self.financeiro)[0]
        self.assertTrue(mais("ABCDE").endswith("(A, B, C, D, E)."))
        self.assertTrue(mais("F").endswith("(A, B, C, D, E e mais 1 pessoa)."))
        self.assertTrue(mais("GH").endswith("(A, B, C, D, E e mais 3 pessoas)."))
        with patch.object(repetidos, "MAIS_CITADOS", 2), patch("intra.textos.MAIS_CITADOS", 2):
            self.assertTrue(self.avisos_de(sol, self.financeiro)[0].endswith(" e mais 6 (A, B e mais 6 pessoas)."))

    def test_de_pdf_e_foto_resta_o_arquivo(self):
        um, dois = self.pedir(), self.pedir(self.colega)
        for manda in ({}, {"conteudo": None, "digital": repetidos.digital(PDF)}):
            self.assertEqual(self.aviso_na_tela(self.chefe, **manda), "Este comprovante já está no pedido de outra pessoa.")
        self.assertEqual((um.itens.get().chave_nota, dois.itens.get().chave_nota), ("", ""))
        self.assertEqual(self.avisos_de(dois, self.chefe), [f"O mesmo comprovante também está no pedido #{um.pk}."])

    def test_centenas_de_despesas_iguais(self):
        """Quem envia muitas vezes o mesmo arquivo não pode deixar a tela de quem decide lenta."""
        sol = self.pedir()
        molde = sol.itens.get()
        pedidos = S.objects.bulk_create(
            [S(user=self.colega, nome_gestor=sol.nome_gestor, gestor=sol.gestor, status=S.STATUS_PENDENTE, valor_total=10) for _ in range(300)]
        )
        marcas = {"tipo_despesa": "X", "descricao": "x", "valor": 1, "digital": molde.digital, "chave_nota": chave()}
        ItemReembolso.objects.bulk_create([ItemReembolso(solicitacao=p, **marcas) for p in pedidos for _ in range(20)], batch_size=500)
        ItemReembolso.objects.bulk_create([ItemReembolso(solicitacao=sol, **marcas) for _ in range(200)])
        itens = list(sol.itens.all())
        comeco = time.monotonic()
        with self.assertNumQueries(5):  # os pares; e, para cada marca diferente, os nomes e quantas pessoas são
            avisos = repetidos.do_pedido(sol, itens, com_nomes=True)
        self.assertEqual(len(repetidos._pares_fora(sol, {molde.digital}, {chave()})), 300)  # e não 6 mil
        with self.assertNumQueries(3):
            repetidos.marcar([sol, *pedidos[:4]])
        repetidos.para_quem_pede(self.colega, molde.digital, chave())
        repetidos.para_o_financeiro(molde.digital, chave(), sol)
        self.assertLess(time.monotonic() - comeco, 4)
        self.assertTrue(sol.repetido)
        self.assertEqual(len(avisos), 201)
        self.assertIn(" e mais 280 (Colega) e neste pedido, item 2, 3,", avisos[molde.pk].replace(". O mesmo comprovante também está", " e"))
        self.assertIn(" e mais 180.", avisos[molde.pk])
        self.assertLess(len(avisos[molde.pk]), 600)

    def test_no_mesmo_pedido(self):
        self.enviar(self.item(0), self.item(1), self.item(2, anexo=SimpleUploadedFile("o.xml", OUTRA)))
        sol = S.objects.get()
        self.assertEqual(self.avisos_de(sol, self.chefe), [
            "O mesmo comprovante também está neste pedido, item 2.", "O mesmo comprovante também está neste pedido, item 1.", "",
        ])
        self.assertContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "Comprovante repetido", 1)

    def test_o_que_nao_conta(self):
        sol = self.pedir()
        self.pedir(self.colega, conteudo=OUTRA, nome="o.xml")
        self.pedir(self.colega, acao="rascunho")
        for campo in ("status_gestor", "status_gestor_admin"):
            S.objects.filter(pk=self.pedir(self.colega).pk).update(**{campo: S.STATUS_REJEITADO, "status": S.STATUS_REJEITADO, "gestor": None})
        self.assertEqual(self.avisos_de(sol, self.chefe), [""])
        self.assertNotContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "Comprovante repetido")

    def test_o_rejeitado_na_lista_tambem_diz_do_outro(self):
        sol, outro = self.pedir(), self.pedir(self.colega)
        S.objects.filter(pk=sol.pk).update(status_gestor=S.STATUS_REJEITADO, status=S.STATUS_REJEITADO)
        sol.refresh_from_db()
        repetidos.marcar([sol, outro])
        self.assertEqual((sol.repetido, outro.repetido), (True, False))

    def test_os_antigos_sem_marca_nao_se_parecem(self):
        sol, outro = self.pedir(), self.pedir(self.colega)
        ItemReembolso.objects.update(digital="", chave_nota="")
        self.assertEqual(self.avisos_de(sol, self.chefe), [""])
        ItemReembolso.objects.filter(solicitacao=outro).update(chave_nota=chave())
        self.assertEqual(self.avisos_de(sol, self.chefe), [""])
        self.assertNotContains(self.entrar(self.chefe).get(reverse("intra:aprovar_reembolsos")), "Comprovante repetido")

    def test_quem_pediu_nao_recebe_o_numero_do_outro(self):
        sol = self.pedir()
        self.pedir(self.colega)
        dados = self.entrar(self.dono).get(reverse("intra:reembolso_detalhe_json", args=[sol.pk])).json()
        self.assertNotIn("repetido", dados["itens"][0])
        self.assertEqual(self.avisos_de(sol, self.dono), [""])  # a janela de quem decide também abre para o dono

    def test_o_gestor_no_proprio_pedido_nao_ve_o_do_outro(self):
        sol = self.pedir()
        self.pedir(self.colega)
        S.objects.filter(pk=sol.pk).update(user=self.chefe)
        self.assertEqual(self.avisos_de(sol, self.chefe), [""])
        self.assertIn("(Colega)", self.avisos_de(sol, self.financeiro)[0])
        S.objects.filter(pk=sol.pk).update(user=self.financeiro)
        self.assertIn("(Colega)", self.avisos_de(sol, self.financeiro)[0])


class ParaQuemPedeTest(ComRepetidos):
    def test_o_proprio_pelo_numero_e_o_de_outro_sem_dizer_qual(self):
        self.assertEqual(self.aviso_na_tela(self.dono), "")
        sol = self.pedir()
        self.assertEqual(self.aviso_na_tela(self.dono), f"Este comprovante já está em outro pedido seu: #{sol.pk}.")
        self.assertEqual(self.aviso_na_tela(self.colega), "Este comprovante já está no pedido de outra pessoa.")

    def test_o_pedido_aberto_na_tela_nao_conta(self):
        sol = self.pedir()
        self.assertEqual(self.aviso_na_tela(self.dono, pedido=sol.pk), "")
        for estranho in ("", "abc", "9" * 5000, "-1"):
            self.assertIn(f"#{sol.pk}", self.aviso_na_tela(self.dono, pedido=estranho))

    def test_o_numero_do_pedido_de_outro_nao_muda_a_resposta(self):
        sol = self.pedir()
        for pedido in (sol.pk, sol.pk + 1, 999999):
            for user in (self.colega, self.chefe):
                self.assertEqual(self.aviso_na_tela(user, pedido=pedido), "Este comprovante já está no pedido de outra pessoa.")

    def test_em_modificar_o_financeiro_ve_de_quem_e(self):
        um, dois = self.pedir(), self.pedir()
        self.assertEqual(self.aviso_na_tela(self.financeiro, pedido=dois.pk), f"O mesmo comprovante também está no pedido #{um.pk} (Dono).")
        S.objects.filter(pk=um.pk).delete()
        self.assertEqual(self.aviso_na_tela(self.financeiro, pedido=dois.pk), "")

    def test_da_foto_vem_so_a_marca(self):
        self.pedir()
        marca = repetidos.digital(PDF)
        self.assertEqual(self.aviso_na_tela(self.colega, None, digital=marca), "Este comprovante já está no pedido de outra pessoa.")
        for errada in ("", marca[:-1], marca + "0", marca.upper(), "z" * 64, "0" * 5000):
            self.assertIsNone(self.aviso_na_tela(self.colega, None, digital=errada))

    def test_avisa_e_deixa_enviar(self):
        self.pedir()
        self.pedir()
        self.assertEqual(S.objects.filter(status=S.STATUS_PENDENTE).count(), 2)
