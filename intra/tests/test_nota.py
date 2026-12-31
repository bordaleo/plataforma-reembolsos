"""Leitura do XML da nota: preenche a despesa e serve de comprovante."""
import time
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth

from intra import comprovantes, leitura_pdf, nota
from intra.models import ConsultaDados, ItemReembolso
from intra.pdf_reembolso import gerar_pdf

from . import test_valores
from .base import S, BaseReembolso


ONTEM = timezone.localdate() - timedelta(days=1)


def com_digito(sem):
    return next(sem + str(d) for d in range(10) if nota.chave_valida(sem + str(d)))


def chave(cnpj="11222333000181", dia=ONTEM, modelo="55"):
    return com_digito(f"35{dia:%y%m}{cnpj}{modelo}001000000123100000012")


def nfe(valor="1234.56", dia=ONTEM, itens="", dest="<dest><CNPJ>99888777000100</CNPJ><xNome>Empresa &amp; Filhos</xNome></dest>", ide=None):
    ide = f"<ide><mod>55</mod><nNF>123</nNF><dhEmi>{dia}T10:00:00-03:00</dhEmi></ide>" if ide is None else ide
    itens = itens or "<det nItem='1'><prod><xProd>Almoço</xProd><qCom>2.0000</qCom><vProd>1234.56</vProd></prod></det>"
    return (
        '<?xml version="1.0" encoding="UTF-8"?><nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00"><NFe>'
        f'<infNFe Id="NFe{chave(dia=dia)}" versao="4.00">{ide}<emit><CNPJ>11222333000181</CNPJ><xNome>Restaurante Sol</xNome></emit>{dest}'
        f"{itens}<total><ICMSTot><vProd>1300.00</vProd><vNF>{valor}</vNF></ICMSTot></total></infNFe></NFe>"
        "<protNFe><infProt><nProt>135000000000001</nProt></infProt></protNFe></nfeProc>"
    ).encode()


NFSE_NACIONAL = f"""<NFSe xmlns="http://www.sped.fazenda.gov.br/nfse"><infNFSe Id="NFS{'1' * 50}"><nNFSe>77</nNFSe>
<emit><CNPJ>11222333000181</CNPJ><xNome>Hotel Mar</xNome></emit><valores><vLiq>350.00</vLiq></valores><DPS><infDPS>
<dhEmi>{ONTEM}T08:00:00-03:00</dhEmi><toma><CPF>52998224725</CPF><xNome>Ana Lima</xNome></toma>
<serv><cServ><xDescServ>Hospedagem</xDescServ></cServ></serv><valores><vServPrest><vServ>360.00</vServ></vServPrest></valores>
</infDPS></DPS></infNFSe></NFSe>""".encode()
ABRASF = f"""<ns2:CompNfse xmlns:ns2="http://www.abrasf.org.br/nfse.xsd"><ns2:Nfse><ns2:InfNfse Id="n1"><ns2:Numero>9</ns2:Numero>
<ns2:DataEmissao>{ONTEM}T08:00:00</ns2:DataEmissao><ns2:PrestadorServico><ns2:IdentificacaoPrestador><ns2:CpfCnpj>
<ns2:Cnpj>11222333000181</ns2:Cnpj></ns2:CpfCnpj></ns2:IdentificacaoPrestador><ns2:RazaoSocial>Táxi Já</ns2:RazaoSocial></ns2:PrestadorServico>
<ns2:DeclaracaoPrestacaoServico><ns2:Servico><ns2:Valores><ns2:ValorServicos>45.9</ns2:ValorServicos></ns2:Valores>
<ns2:Discriminacao>Corrida</ns2:Discriminacao></ns2:Servico><ns2:Tomador><ns2:RazaoSocial>Empresa X</ns2:RazaoSocial></ns2:Tomador>
</ns2:DeclaracaoPrestacaoServico></ns2:InfNfse></ns2:Nfse></ns2:CompNfse>""".encode()


class DoXmlTest(SimpleTestCase):
    def test_nfe(self):
        lida = nota.do_xml(nfe())
        self.assertEqual(
            (lida.valor, lida.data, lida.chave, lida.emitente, lida.documento_do_emitente, lida.destinatario,
             lida.documento_do_destinatario, lida.numero, lida.protocolo, lida.itens),
            (Decimal("1234.56"), ONTEM, chave(), "Restaurante Sol", "11222333000181", "Empresa & Filhos", "99888777000100", "123",
             "135000000000001", [("Almoço", "2.0000", "1234.56")]),
        )

    def test_nfse_nacional_e_abrasf(self):
        lida = nota.do_xml(NFSE_NACIONAL)
        self.assertEqual(
            (lida.valor, lida.data, lida.chave, lida.emitente, lida.documento_do_destinatario, lida.numero, lida.itens),
            (Decimal("350.00"), ONTEM, "1" * 50, "Hotel Mar", "52998224725", "77", [("Hospedagem", "", "")]),
        )
        lida = nota.do_xml(ABRASF)
        self.assertEqual(
            (lida.valor, lida.data, lida.chave, lida.emitente, lida.documento_do_emitente, lida.destinatario, lida.numero),
            (Decimal("45.90"), ONTEM, "", "Táxi Já", "11222333000181", "Empresa X", "9"),
        )

    def test_chave_que_nao_confere_nao_vale(self):
        self.assertEqual(nota.do_xml(nfe().replace(b'Id="NFe35', b'Id="NFe36')).chave, "")

    def test_outras_codificacoes(self):
        texto = nfe().decode().replace("Restaurante Sol", "Pão")
        for nome in ("utf-16", "iso-8859-1", "windows-1252", "utf-8-sig"):
            with self.subTest(nome):
                escrito = texto.replace("UTF-8", nome.removesuffix("-sig")).encode(nome)
                self.assertTrue(nota.eh_xml(escrito))
                self.assertEqual(nota.do_xml(escrito).emitente, "Pão")

    def test_o_que_nao_e_uma_nota(self):
        cheio = b"<a>" + b"<b>1</b>" * (nota.MAIS_CAMPOS + 1) + b"</a>"
        casos = {
            "outro xml": (b"<a><b>1</b></a>", nota.NAO_CONHECE), "pagina": (b"<html><br></html>", nota.NAO_CONHECE),
            "desenho": (b"<svg xmlns='x'/>", nota.NAO_CONHECE), "pela metade": (nfe()[:-30], nota.NAO_CONHECE),
            "frete": (b"<cteProc><CTe><infCte><infDoc>" + b"<infNFe><chave>1</chave></infNFe>" * 2 + b"</infDoc></infCte></CTe></cteProc>", nota.NAO_CONHECE),
            "sem valor": (nfe(valor="abc"), nota.SEM_VALOR), "zero": (nfe(valor="0.00"), nota.SEM_VALOR),
            "negativo": (nfe(valor="-5.00"), nota.SEM_VALOR), "enorme": (nfe(valor="9" * 5000), nota.SEM_VALOR),
            "codificacao": (nfe().replace(b"UTF-8", b"nao-existe"), nota.NAO_CONHECE),
            "duas": (b"<x>" + nfe().split(b"?>")[1] * 2 + b"</x>", nota.MAIS_DE_UMA),
            "grande": (b"<a>" + b" " * nota.MAIOR_XML + b"</a>", nota.XML_GRANDE), "campos demais": (cheio, nota.XML_GRANDE),
            "fundo": (b"<a>" * 50 + nfe().split(b"?>")[1] + b"</a>" * 50, nota.XML_GRANDE),
            "doctype": (b'<!DOCTYPE a [<!ENTITY x "y">]>' + nfe().split(b"?>")[1].replace(b"Restaurante", b"&x;"), nota.NAO_CONHECE),
        }
        for nome, (conteudo, motivo) in casos.items():
            with self.subTest(nome), self.assertRaisesMessage(nota.NaoLeu, motivo):
                nota.do_xml(conteudo)

    def test_a_cancelada_e_recusada(self):
        cancelada = ABRASF.replace(b"</ns2:Nfse>", b"</ns2:Nfse><ns2:NfseCancelamento><ns2:DataHora>x</ns2:DataHora></ns2:NfseCancelamento>")
        for conteudo in (cancelada, *(nfe().replace(b"<nProt>", b"<cStat>%d</cStat><nProt>" % n) for n in (101, 302))):
            with self.assertRaisesMessage(nota.NaoLeu, nota.CANCELADA):
                nota.do_xml(conteudo)
        antiga, nova = (b"<ns2:Nfse%s>10</ns2:Nfse%s>" % (n, n) for n in (b"Substituidora", b"Substituida"))
        with self.assertRaisesMessage(nota.NaoLeu, nota.SUBSTITUIDA):
            nota.do_xml(ABRASF.replace(b"</ns2:Nfse>", b"</ns2:Nfse>" + antiga))
        self.assertTrue(nota.do_xml(ABRASF.replace(b"<ns2:Numero>9", nova + b"<ns2:Numero>9")).valor)
        for evento, vale in ((b"110111", False), (b"110112", False), (b"110110", True)):  # 110110 é carta de correção
            junto = nfe().replace(b"</nfeProc>", b"<infEvento><tpEvento>" + evento + b"</tpEvento></infEvento></nfeProc>")
            with self.subTest(evento):
                if vale:
                    self.assertTrue(nota.do_xml(junto).valor)
                else:
                    self.assertRaisesMessage(nota.NaoLeu, nota.CANCELADA, nota.do_xml, junto)
        self.assertTrue(nota.do_xml(nfe().replace(b"<nProt>", b"<cStat>100</cStat><nProt>")).valor)
        self.assertTrue(nota.do_xml(ABRASF.replace(b"</ns2:Nfse>", b"</ns2:Nfse><ns2:NfseCancelamento/>")).valor)

    def test_liquido_zerado_vale_o_do_servico(self):
        zerado = ABRASF.replace(b"<ns2:Valores>", b"<ns2:Valores><ns2:ValorLiquidoNfse>0.00</ns2:ValorLiquidoNfse>")
        self.assertEqual(nota.do_xml(zerado).valor, Decimal("45.90"))

    def test_data_impossivel_ou_futura_fica_vazia(self):
        for dia in ("2026-13-40", "", "x" * 5000, "1999-12-31", str(timezone.localdate() + timedelta(days=2))):
            with self.subTest(dia[:12]):
                self.assertIsNone(nota.do_xml(nfe(ide=f"<ide><dhEmi>{dia}</dhEmi></ide>")).data)

    def test_texto_e_atributo_enormes(self):
        comeco = time.monotonic()
        lida = nota.do_xml(nfe(dest="<dest><xNome>" + "a" * 900_000 + "</xNome></dest>"))
        self.assertEqual(len(lida.destinatario), nota.MAIOR_TEXTO)
        self.assertEqual(nota.do_xml(nfe().replace(b"Id=", b"Id2='" + b"b" * 900_000 + b"' Id=")).chave, chave())
        self.assertLess(time.monotonic() - comeco, 5)


class ChaveTest(SimpleTestCase):
    def test_digito_modelo_e_mes(self):
        boa = chave()
        self.assertTrue(nota.chave_valida(boa))
        self.assertTrue(nota.chave_valida(chave(modelo="65")))
        self.assertTrue(nota.chave_valida(chave(cnpj="12ABC34501DE35")))
        for ruim in ("", boa[:-1], boa + "1", boa[:-1] + str((int(boa[-1]) + 1) % 10), boa[:4] + "13" + boa[6:], "1" * 44, "²" * 44):
            with self.subTest(ruim[:20]):
                self.assertFalse(nota.chave_valida(ruim))

    def test_conta_conferida_a_mao(self):
        # Exemplo do manual da NF-e: a soma dá 644, o resto da divisão por 11 é 6 e o dígito é 5.
        self.assertTrue(nota.chave_valida("52060433009911002506550120000007800267301615"))


class ComprovanteEmXmlTest(BaseReembolso):
    def texto(self, conteudo):
        return "\n".join(p.extract_text() for p in PdfReader(BytesIO(conteudo)).pages)

    def test_aceito_e_mostrado_no_documento(self):
        self.assertEqual(comprovantes.erro_do_arquivo(SimpleUploadedFile("nota.xml", nfe())), "")
        sol = self.solicitacao()
        item = sol.itens.get()
        item.anexo.save("nota.xml", SimpleUploadedFile("nota.xml", nfe()))
        texto = self.texto(gerar_pdf(sol))
        for parte in (
            "nota.xml", "R$ 1.234,56", f"{ONTEM:%d/%m/%Y}", "Restaurante Sol - CNPJ 11.222.333/0001-81",
            "Empresa & Filhos - CNPJ 99.888.777/0001-00", chave(), "1. Almoço | quantidade 2 | R$ 1.234,56",
        ):
            self.assertIn(parte, texto)
        self.assertEqual(sol.sem_mostrar, [])

    def test_texto_da_nota_nao_vira_marca_e_o_que_falta_e_dito(self):
        lida = nota.do_xml(nfe(dest="<dest><xNome>&lt;b&gt;Zé&lt;/b&gt; &lt;img src='x'/&gt; Łódź</xNome></dest>", ide="<ide/>"))
        texto = self.texto(nota.em_pdf(lida, "a.xml"))
        self.assertIn("<b>Zé</b> <img src='x'/> Lódz", texto)
        self.assertIn("Emissão: não consta", texto)

    def test_a_pagina_de_uma_nota_enorme_e_curta(self):
        item = "<det><prod><xProd>" + "W" * 480 + "</xProd><qCom>1</qCom><vProd>1.00</vProd></prod></det>"
        comeco = time.monotonic()
        pagina = comprovantes.em_pdf(nfe(itens=item * 990), "a.xml")
        self.assertIn(len(PdfReader(BytesIO(pagina)).pages), range(4, 8))
        texto = self.texto(pagina)
        self.assertIn(f"\n{nota.MAIS_ITENS}.\nWWW", texto)
        self.assertNotIn(f"\n{nota.MAIS_ITENS + 1}.", texto)
        self.assertIn("E mais 940, que estão no arquivo enviado.", texto)
        self.assertNotIn("W" * (nota.MAIOR_ITEM + 1), texto.replace("\n", "").replace(" ", ""))
        self.assertLess(time.monotonic() - comeco, 5)

    def test_muitas_paginas_nao_param_o_documento(self):
        item = "<det><prod><xProd>" + "&lt;" * 200 + "</xProd><qCom>1</qCom><vProd>1.00</vProd></prod></det>"
        lida, comeco = nota.do_xml(nfe(itens=item * 100)), time.monotonic()
        for _ in range(30):
            nota.em_pdf(lida, "a.xml")
        self.assertLess(time.monotonic() - comeco, 8)

    def test_nada_sai_da_folha(self):
        for texto in ("W" * 480, "i" * 480, "palavra " * 50 + "W" * 200, "<" * 300, "W" * 100 + "i" * 300, "x"):
            linhas = list(nota._em_linhas(texto, "Helvetica", 9))
            self.assertEqual("".join(linhas).replace(" ", ""), texto.replace(" ", ""))
            self.assertLessEqual(max(stringWidth(linha, "Helvetica", 9) for linha in linhas), nota.LARGURA)

    def test_sem_tempo_a_pagina_nao_e_montada(self):
        with self.assertRaises(comprovantes.Demorou):
            comprovantes.em_pdf(nfe(), "a.xml", leitura_pdf.Conta(-1))

    def test_o_envio_confere_o_xml_so_ate_o_prazo(self):
        with patch.object(nota, "do_xml") as ler, self.assertRaises(comprovantes.Demorou):
            comprovantes.conferir(nfe(), leitura_pdf.Conta(-1))
        ler.assert_not_called()

    def test_xml_grande_e_lido_depressa(self):
        item = "<det><prod>" + "<cProd>1</cProd>" * 20 + "<xProd>a</xProd></prod></det>"
        comeco = time.monotonic()
        nota.do_xml(nfe(itens=item * 2000))
        self.assertLess(time.monotonic() - comeco, 2)

    def test_xml_que_nao_e_nota_e_recusado_com_o_motivo(self):
        self.assertEqual(comprovantes.erro_do_arquivo(SimpleUploadedFile("a.xml", b"<a/>")), nota.NAO_CONHECE)

    def test_so_se_baixa(self):
        sol = self.solicitacao()
        item = sol.itens.get()
        item.anexo.save("nota.xml", SimpleUploadedFile("nota.xml", nfe()))
        resposta = self.entrar(self.dono).get(reverse("intra:item_anexo", args=[item.pk]))
        self.assertTrue(resposta["Content-Disposition"].startswith("attachment"))
        self.assertEqual(resposta["Content-Type"], "application/octet-stream")


class NaTelaTest(test_valores.ValoresTest):
    def ler(self, conteudo=None, nome="n.xml", **campos):
        dados = {"anexo": SimpleUploadedFile(nome, conteudo)} if conteudo is not None else {}
        return self.client.post(reverse("intra:ler_nota"), {**dados, **campos})

    def test_devolve_o_que_leu_e_nao_guarda_nada(self):
        self.entrar(self.dono)
        esperado = {"repetido": "", "nota_de": "", "valor": "1.234,56", "data": str(ONTEM), "emitente": "Restaurante Sol"}
        resposta = self.ler(nfe())
        self.assertEqual(resposta.json(), esperado)
        self.assertIn("no-store", resposta["Cache-Control"])
        self.assertFalse(S.objects.exists() or ItemReembolso.objects.exists() or ConsultaDados.objects.exists())

    def test_o_que_nao_se_le(self):
        self.entrar(self.dono)
        vazio = {"repetido": "", "nota_de": "", "valor": "", "data": "", "emitente": ""}
        for conteudo in (b"\x89PNG", b"<a/>", b"%PDF-1.4", b"<!-- %PDF- -->" + nfe().split(b"?>")[1], b"x"):
            self.assertEqual(self.ler(conteudo).json(), vazio)
        self.assertEqual(self.ler().json(), {})
        self.assertEqual(self.ler(anexo="texto").json(), {})
        with patch.object(nota, "MAIOR_XML", 10):
            self.assertEqual(self.ler(nfe()).json(), {})

    def test_quem_le(self):
        self.assertEqual(self.ler(nfe()).status_code, 302)
        for user in (self.dono, self.chefe, self.financeiro):
            self.assertEqual(self.entrar(user).post(reverse("intra:ler_nota")).status_code, 200)
            self.assertEqual(self.client.get(reverse("intra:ler_nota")).status_code, 405)

    def test_o_xml_e_enviado_como_comprovante(self):
        ruim = self.item(0, anexo=SimpleUploadedFile("nota.xml", b"<a/>"))
        self.assertRecusa(f"Comprovante do item 1: {nota.NAO_CONHECE}", ruim)
        self.enviar(self.item(0, anexo=SimpleUploadedFile("nota.xml", nfe())))
        self.assertTrue(ItemReembolso.objects.get().anexo.name.endswith(".xml"))


for _nome in [n for n in dir(test_valores.ValoresTest) if n.startswith("test_")]:
    setattr(NaTelaTest, _nome, None)
