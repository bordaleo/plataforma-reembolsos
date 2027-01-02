"""Site de apresentação, antes do login: quem vê, para onde vai o pedido e o que acontece quando ele não sai."""
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from smtplib import SMTPException
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core import mail
from django.db import connection, transaction
from django.test import Client, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from .. import site, tentativas
from ..models import PerfilSolicitante, TentativaAcesso
from .base import SENHA, BaseReembolso

PAGINAS = ("/planos/", "/quero-assinar/", "/demonstracao/", "/privacidade-do-site/")
ASSINAR, DEMONSTRACAO = "/quero-assinar/", "/demonstracao/"
NUMERO = "5511900000000"


@override_settings(SITE_ATIVO=True, SITE_EMAIL="vendas@reeflua.example", SITE_WHATSAPP=NUMERO)
class ComSite(BaseReembolso):
    def pedido(self, url=ASSINAR, **campos):
        dados = {"nome": "Helena Exemplo", "email": "helena@organizacao.example", "empresa": "Organização Exemplo"}
        dados.update({"plano": "acompanhado"} if url == ASSINAR else {"pessoas": site.FAIXAS[0]})
        dados.update(campos)
        return self.client.post(url, dados)


class QuemVeTest(ComSite):
    def test_visitante_ve_o_site_e_chega_ao_login(self):
        inicio = self.client.get("/")
        self.assertTemplateUsed(inicio, "site/inicio.html")
        for url in ("/planos/", "/demonstracao/", "/privacidade-do-site/", "/login/"):
            self.assertContains(inicio, f'href="{url}"')
        for url in PAGINAS:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertContains(self.client.get("/login/"), "Conhecer a Reeflua")

    def test_planos_na_inicial_e_na_pagina_deles(self):
        inicio, planos = self.client.get("/"), self.client.get("/planos/")
        self.assertContains(inicio, "<h1", count=1)
        for plano in site.PLANOS:
            for resposta in (inicio, planos):
                self.assertContains(resposta, f"<small>{plano.antes} </small>{plano.numero}")
                self.assertContains(resposta, plano.comeco)
            self.assertContains(planos, f'href="/quero-assinar/?plano={plano.codigo}"')
        for resposta in (inicio, planos):
            self.assertContains(resposta, "pessoas que pedem<", count=3)

    def test_inicio_tem_as_sete_partes_na_ordem(self):
        inicio = self.client.get("/").content.decode()
        self.assertEqual(re.findall(r'<section [^>]*aria-labelledby="([^"]+)"', inicio),
                         ["t-ab", "t-ca", "t-ce", "t-fn", "t-pr", "t-se", "t-fe"])
        self.assertEqual(inicio.count("<section"), 7)

    def trecho(self, comeco, fim):
        inicio = self.client.get("/").content.decode()
        return inicio[inicio.index(comeco):].split(fim)[0]

    def test_gestor_ve_os_tres_recibos_completos(self):
        for recibo, linhas in (
            ("alm", ("Restaurante Exemplo", "Cupom da mesa 12", "2 pratos do dia</span><span>104,00", "2 sucos</span><span>21,60",
                     "Serviço</span><span>12,60", "Total</span><strong>138,20", "cp-bar")),
            ("oni", ("Viação Modelo", "Ida</span><span>45,00", "Volta</span><span>45,00", "Total</span><strong>90,00")),
            ("tax", ("Recibo de táxi", "Bandeirada</span><span>6,50", "Percurso</span><span>78,00", "Total</span><strong>84,50")),
        ):
            papel = self.trecho(f'data-cp="{recibo}"', "</div>")
            for linha in linhas:
                self.assertIn(linha, papel)

    def test_celular_da_ana_tem_a_barra_do_sistema_e_o_historico(self):
        celular = self.trecho('<div class="fone"', "</section>")
        for certo in ("fone-menu", "marca/nome-claro.svg", "fone-sino", "Meus reembolsos", "O celular da Ana, agora.",
                      "Pedido #131", "Aguarda gestor", "Pedido #112", "Pedido #98"):
            self.assertIn(certo, celular)

    def test_correcao_no_celular_da_ana_segue_a_regra_do_sistema(self):
        """O motivo do exemplo pede para mudar a despesa: o pedido corrigido passa de novo pelo gestor."""
        self.assertContains(self.client.get("/"), 'value="Falta o nome do cliente."')
        with open(finders.find("site/site.js"), encoding="utf-8") as arquivo:
            reenviado = re.search(r"^ *reenviado: .*$", arquivo.read(), re.M).group()
        for certo in ("Vez de Bruno", "ACOES.gestor", "Aguarda gestor", "Com Bruno Modelo."):
            self.assertIn(certo, reenviado)
        self.assertNotIn("${", reenviado)

    def test_painel_do_financeiro_completo(self):
        painel = self.trecho('<div class="cartao da"', '<ul class="fn-l">')
        for certo in ("Painel de dezembro", "Excel e PowerPoint", "55 pedidos", "R$ 3.828,18", "R$ 4.259,93", "R$ 776,48",
                      "Centro de custo", "Tipo de despesa", "Comercial", "Hospedagem"):
            self.assertIn(certo, painel)

    def test_planos_da_inicial_com_o_texto_inteiro_e_o_botao(self):
        planos = self.trecho('id="planos"', "</section>")
        for certo in ("Só conta quem pede reembolso.", "Mensalidade fixa, pedidos sem limite. Quem só aprova, paga ou consulta não conta.",
                      "120 funcionários, 40 na rua.</b> Conta&nbsp;40.", "O sistema é inteiro nos três.</b> Muda a ajuda no começo. O valor vai na proposta.",
                      'href="/quero-assinar/">Quero contratar</a>'):
            self.assertIn(certo, planos)
        for sobra in ("R$", "Valor na proposta"):
            self.assertNotIn(sobra, planos)

    def test_pagina_de_planos_explica_a_conta_e_lista_o_que_vem(self):
        self.assertContains(self.client.get("/"), 'href="/planos/">Ver os planos completos e as dúvidas</a>')
        planos = self.client.get("/planos/")
        for certo in ("120 funcionários, 40 pedem reembolso. Conta&nbsp;40: plano Acompanhado.", "Limite por tipo de despesa",
                      "Aviso de comprovante repetido", "planilha para o contador", "CPF, chave PIX, conta e comprovantes"):
            self.assertContains(planos, certo)
        self.assertContains(planos, "Nada é cobrado pelo site, e o pedido não obriga a contratar.", count=1)

    def test_menu_da_inicial(self):
        menu = self.trecho('<nav class="menu"', "</nav>")
        self.assertEqual(re.findall(r'href="([^"]+)">([^<]+)</a>', menu), [
            ("/#como-funciona", "Como funciona"), ("/#financeiro", "Para o financeiro"), ("#planos", "Planos"),
            ("/#seguranca", "Segurança"), ("/login/", "Entrar"), ("/demonstracao/", "Agendar demonstração")])
        inicio = self.client.get("/")
        for sobra in ("quem-responde", "Quem responde", "Dono da Reeflua", "falta preencher", "CNPJ"):
            self.assertNotContains(inicio, sobra)

    def test_todo_o_site_conta_so_quem_pede_e_chama_o_botao_de_quero_contratar(self):
        self.assertEqual(site.FAIXAS, ["Até 30", "De 31 a 120", "Mais de 120"])
        self.pedido()
        paginas = {url: self.client.get(url) for url in ("/", *PAGINAS, "/pedido-recebido/")}
        with self.settings(DEMO=True):
            paginas |= {f"{url} sem formulário": self.client.get(url) for url in (ASSINAR, DEMONSTRACAO)}
        for nome, resposta in paginas.items():
            texto = re.sub(r"</?(span|small|strong|b)[^>]*>", "", resposta.content.decode()).lower()
            for fora in ("quero assinar", "pedido de assinatura", "vão usar", "número de pessoas", "pessoas na equipe", "tamanho da equipe",
                         "todos os planos", "até 150", "151 a", "mais de 500"):
                self.assertNotIn(fora, texto, nome)
        for url in (ASSINAR, f"{ASSINAR} sem formulário"):
            self.assertContains(paginas[url], "<small>que pedem</small>", count=3)
            self.assertContains(paginas[url], "pedem reembolso")
        self.assertContains(paginas[DEMONSTRACAO], "Pessoas que pedem reembolso")
        self.assertContains(paginas[f"{DEMONSTRACAO} sem formulário"], "quantas pessoas pedem reembolso")
        self.assertContains(paginas["/planos/"], "Quero contratar<span", count=3)

    def test_todo_link_do_site_leva_a_algum_lugar(self):
        self.pedido()
        paginas = {url: self.client.get(url).content.decode() for url in ("/", *PAGINAS, "/pedido-recebido/")}
        for url, texto in paginas.items():
            self.assertEqual(texto.count("<h1"), 1, url)
            for link in set(re.findall(r'<a [^>]*href="([^"]*)"', texto)):
                if link.startswith(("mailto:", "https://wa.me/")):
                    continue
                destino, _, ancora = link.partition("#")
                chegada = paginas.get(destino or url)
                if chegada is None:
                    resposta = self.client.get(destino)
                    self.assertEqual(resposta.status_code, 200, f"{url}: {link}")
                    chegada = resposta.content.decode()
                if ancora or not destino:
                    self.assertIn(f'id="{ancora}"', chegada, f"{url}: {link}")

    def test_os_planos_vem_de_um_lugar_so(self):
        atuais = site.PLANOS
        outros = tuple(
            replace(p, nome=f"Nome {n}", antes=f"antes {n}", numero=f"77{n}", comeco=f"Começo {n}.", preco=f"R$ {n},00")
            for n, p in enumerate(atuais))
        with patch.object(site, "PLANOS", outros):
            for url in ("/", "/planos/", ASSINAR):
                resposta = self.client.get(url)
                for novo, velho in zip(outros, atuais):
                    certos = {"/": [novo.comeco], "/planos/": [novo.comeco, novo.preco], ASSINAR: []}[url]
                    for certo in (novo.nome, novo.antes, novo.numero, *certos):
                        self.assertContains(resposta, certo)
                    for sobra in (velho.nome, velho.comeco):
                        self.assertNotContains(resposta, sobra)

    def test_o_site_fala_de_centro_de_custo_e_de_um_exemplo_so(self):
        self.pedido()
        paginas = {url: self.client.get(url) for url in ("/", *PAGINAS, "/pedido-recebido/")}
        self.client = Client()
        paginas["confirmação da demonstração"] = self.client.post(DEMONSTRACAO, {
            "nome": "Helena", "email": "h@o.example", "empresa": "O", "pessoas": site.FAIXAS[0]}, follow=True)
        paginas["erro"] = self.pedido(nome="", plano="", email="x")
        for nome, resposta in paginas.items():
            texto = resposta.content.decode().lower()
            for fora in ("projeto", "oficinas de leitura", "educadores", "\u2014"):
                self.assertNotIn(fora, texto, nome)

    def test_pasta_do_site_nao_guarda_arquivo_sem_uso(self):
        pasta = settings.BASE_DIR / "intra"
        fontes = [*(pasta / "templates/site").glob("*.html"), pasta / "static/site/site.css"]
        texto = "".join(f.read_text(encoding="utf-8") for f in fontes)
        do_site = pasta / "static/site"
        textos_legais = {"CREDITOS.md", *(f"letras/OFL-{letra}.txt" for letra in ("bricolage", "instrument", "plexmono"))}
        for nome in textos_legais:
            self.assertTrue((do_site / nome).is_file(), nome)
        for letra in ("bricolage", "instrument", "plexmono"):
            licenca = (do_site / f"letras/OFL-{letra}.txt").read_text(encoding="utf-8")
            self.assertIn("SIL OPEN FONT LICENSE Version 1.1", licenca)
        # A licença da IBM Plex não deixa uma versão reduzida usar o nome dela.
        self.assertEqual([a.name for a in (do_site / "letras").glob("*.woff2") if "plex" in a.name.lower()], [])
        for arquivo in (a for a in do_site.rglob("*") if a.is_file()):
            nome = arquivo.relative_to(do_site).as_posix()
            if nome not in textos_legais:
                self.assertIn(nome, texto)
        for caminho in re.findall(r"{% static '([^']+)' %}", texto):
            self.assertIsNotNone(finders.find(caminho), caminho)
        for caminho in re.findall(r"url\(([^)]+)\)", fontes[-1].read_text(encoding="utf-8")):
            self.assertIsNotNone(finders.find(f"site/{caminho}"), caminho)

    def test_quem_ja_entrou_volta_ao_sistema_pelo_site(self):
        self.entrar(self.dono)
        self.assertContains(self.client.get("/planos/"), "Voltar ao sistema")

    def test_quem_ja_entrou_continua_na_tela_inicial(self):
        for pessoa in (self.dono, self.chefe, self.financeiro):
            self.assertTemplateUsed(self.entrar(pessoa).get("/"), "intra/home.html")

    def test_entrar_pelo_site_leva_ao_sistema(self):
        resposta = self.client.post("/login/", {"email": self.dono.email, "password": SENHA}, follow=True)
        self.assertTemplateUsed(resposta, "intra/home.html")

    def test_as_outras_telas_continuam_fechadas(self):
        self.assertRedirects(self.client.get("/dashboard/"), "/login/?next=/dashboard/")
        self.assertRedirects(self.client.post("/"), "/login/")

    def test_cadastro_incompleto_nao_prende_quem_olha_o_site(self):
        PerfilSolicitante.objects.filter(user=self.dono).update(chave_pix="")
        self.entrar(self.dono)
        for url in PAGINAS:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertRedirects(self.pedido(), "/pedido-recebido/")

    def test_navegador_nao_guarda_o_que_muda_com_quem_olha(self):
        self.pedido()
        for url in ("/", ASSINAR, DEMONSTRACAO, "/pedido-recebido/"):
            self.assertIn("no-store", self.client.get(url)["Cache-Control"], url)

    @override_settings(SITE_ATIVO=False)
    def test_desligado_o_site_nao_existe(self):
        raiz = self.client.get("/")
        self.assertRedirects(raiz, "/login/?next=/")
        self.assertNotIn("Cache-Control", raiz)  # igual a antes de o site existir
        self.assertNotContains(self.client.get("/login/"), "Conhecer a Reeflua")
        for url in (*PAGINAS, "/pedido-recebido/"):
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual((self.pedido().status_code, self.pedido(DEMONSTRACAO).status_code), (404, 404))
        self.assertEqual(mail.outbox, [])


class WhatsAppTest(ComSite):
    def links(self, resposta):
        """Os endereços, depois de conferir que cada botão abre em outra aba e diz para onde vai."""
        achados = re.findall(r'<a ([^>]*href="(https://wa\.me/[^"]*)"[^>]*)>(.*?)</a>', resposta.content.decode(), re.S)
        for atributos, _, texto in achados:
            self.assertIn('target="_blank" rel="noopener"', atributos)
            self.assertIn("WhatsApp", texto)
        for _, endereco, _ in achados:
            self.assertRegex(endereco, r"^https://wa\.me/\d+\?text=[\w%.~-]+$")  # espaço e acento sempre codificados
        return [endereco for _, endereco, _ in achados]

    def test_cada_pagina_abre_a_conversa_com_a_sua_mensagem(self):
        conhecer, demonstracao, contratar = (
            "Olá! Quero conhecer a Reeflua.", "Olá! Quero agendar uma demonstração da Reeflua.", "Olá! Quero contratar a Reeflua.")
        casos = {"/": (conhecer, 3), "/planos/": (conhecer, 2), "/privacidade-do-site/": (conhecer, 1),
                 DEMONSTRACAO: (demonstracao, 2), ASSINAR: (contratar, 2)}
        for url, (mensagem, quantos) in casos.items():
            links = self.links(self.client.get(url))
            self.assertEqual(len(links), quantos, url)
            for link in links:
                partes = urlsplit(link)
                self.assertEqual((partes.netloc, partes.path), ("wa.me", f"/{NUMERO}"))
                self.assertEqual(parse_qs(partes.query), {"text": [mensagem]}, url)
        for url in (ASSINAR, DEMONSTRACAO):
            self.assertContains(self.client.get(url), "Prefere conversar?")

    def test_confirmacao_oferece_a_conversa_sem_levar_dado_da_pessoa(self):
        for url in (ASSINAR, DEMONSTRACAO):
            links = self.links(self.client.get(self.pedido(url).url))
            self.assertEqual(len(links), 2)
            for link in links:
                self.assertEqual(parse_qs(urlsplit(link).query), {"text": ["Olá! Acabei de mandar um pedido pelo site da Reeflua."]})

    def test_erro_de_envio_oferece_o_whatsapp(self):
        aviso = 'chame no WhatsApp<span class="so-leitor">'
        with patch("django.core.mail.EmailMessage.send", side_effect=SMTPException):
            resposta = self.pedido()
        self.assertContains(resposta, "mailto:vendas@reeflua.example")
        self.assertContains(resposta, aviso)
        self.assertEqual(len(self.links(resposta)), 3)

    def test_sem_envio_de_email_o_whatsapp_entra_no_lugar_do_formulario(self):
        for ajuste, email in (({"SITE_EMAIL": ""}, False), ({"DEMO": True}, True)):
            with self.settings(**ajuste):
                assinar, demonstracao = self.client.get(ASSINAR + "?plano=acompanhado"), self.client.get(DEMONSTRACAO)
                for resposta in (assinar, demonstracao):
                    self.assertNotContains(resposta, "<form")
                    self.assertNotContains(resposta, "por e&#8209;mail")
                    self.assertEqual("mailto:vendas@reeflua.example" in resposta.content.decode(), email)
                textos = [parse_qs(urlsplit(link).query)["text"][0] for link in self.links(assinar)]
                # o botão principal já leva o plano escolhido; sem escolha, a tela pede para tocar no plano
                self.assertContains(assinar, "<h2>Plano Acompanhado</h2>")
                self.assertContains(assinar, "De 31 a 120 pessoas que pedem reembolso.")
                self.assertContains(assinar, "Pedir a proposta no WhatsApp", count=1)
                self.assertEqual(textos.pop(0), "Olá! Quero contratar a Reeflua. Plano Acompanhado (de 31 a 120 pessoas que pedem reembolso).")
                for url in (ASSINAR, ASSINAR + "?plano=nao-existe"):
                    sem_plano = self.client.get(url)
                    self.assertContains(sem_plano, "<h2>Toque no plano</h2>")
                    self.assertNotContains(sem_plano, "Pedir a proposta")
                    self.assertEqual([parse_qs(urlsplit(link).query)["text"][0] for link in self.links(sem_plano)], textos)
                self.assertEqual(textos, [
                    "Olá! Quero contratar a Reeflua. Plano Essencial (até 30 pessoas que pedem reembolso).",
                    "Olá! Quero contratar a Reeflua. Plano Acompanhado (de 31 a 120 pessoas que pedem reembolso).",
                    "Olá! Quero contratar a Reeflua. Plano Sob medida (mais de 120 pessoas que pedem reembolso).",
                    "Olá! Quero contratar a Reeflua.", "Olá! Quero contratar a Reeflua."])
                self.assertContains(assinar, 'class="on"', count=1)
                self.assertContains(assinar, "Plano escolhido.", count=1)  # não só pela cor
                self.assertEqual(len(self.links(demonstracao)), 2)

    @override_settings(DEMO=True, SITE_WHATSAPP="")
    def test_sem_whatsapp_sobra_o_email_e_sem_os_dois_a_tela_diz(self):
        for url in (ASSINAR, DEMONSTRACAO):
            self.assertContains(self.client.get(url), 'class="botao" href="mailto:vendas@reeflua.example"')
            with self.settings(SITE_EMAIL=""):
                resposta = self.client.get(url)
            self.assertContains(resposta, "ainda não está ligado")
            self.assertNotContains(resposta, "mailto:")

    def test_privacidade_so_fala_do_whatsapp_quando_ele_existe(self):
        frase = "com o seu número visível para nós e pelas regras do próprio WhatsApp"
        self.assertContains(self.client.get("/privacidade-do-site/"), frase)
        with self.settings(SITE_WHATSAPP=""):
            self.assertNotContains(self.client.get("/privacidade-do-site/"), frase)

    def test_privacidade_diz_o_que_acontece_com_e_sem_formulario(self):
        com = self.client.get("/privacidade-do-site/")
        for certo in ("Nome, e-mail de trabalho, empresa", "dura uma hora", "até seis meses depois"):
            self.assertContains(com, certo)
        with self.settings(DEMO=True):
            for url in ("/", *PAGINAS):
                self.client = Client()
                self.assertEqual(dict(self.client.get(url).cookies), {}, url)  # o que o aviso promete
            sem = self.client.get("/privacidade-do-site/")
        for certo in ("As páginas do site não criam cookies", "até seis meses depois"):
            self.assertContains(sem, certo)
        self.assertNotContains(sem, "formulário")

    @override_settings(DEMO=True)
    def test_privacidade_so_cita_o_canal_que_existe(self):
        for whats, email, texto in ((NUMERO, "a@b.example", ", no WhatsApp ou no e-mail."), (NUMERO, "", ", no WhatsApp."),
                                    ("", "a@b.example", ", no e-mail."), ("", "", ".")):
            with self.settings(SITE_WHATSAPP=whats, SITE_EMAIL=email):
                self.assertContains(self.client.get("/privacidade-do-site/"), f"Na própria conversa{texto} O serviço")

    @override_settings(SITE_WHATSAPP="")
    def test_sem_a_variavel_nada_aparece(self):
        with patch("django.core.mail.EmailMessage.send", side_effect=SMTPException):
            paginas = [self.pedido()]
        self.pedido()
        paginas += [self.client.get(url) for url in ("/", *PAGINAS, "/pedido-recebido/")]
        for resposta in paginas:
            texto = resposta.content.decode().lower()
            self.assertNotIn("whatsapp", texto)
            self.assertNotIn("wa.me", texto)
            self.assertNotIn("prefere conversar", texto)

    def test_nenhum_arquivo_do_site_tem_numero_ou_email_fixo(self):
        pasta = settings.BASE_DIR / "intra"
        arquivos = [pasta / "site.py", pasta / "views/site.py", *(pasta / "templates/site").glob("*.html"),
                    *(pasta / "static/site").glob("site.*")]
        for arquivo in arquivos:
            texto = arquivo.read_text(encoding="utf-8")
            self.assertNotRegex(texto, r"wa\.me/\+?\d|(?<!\d)(55)?[1-9]{2}\s?9\d{4}-?\d{4}(?!\d)", arquivo.name)
            self.assertNotRegex(texto, r"[\w.]+@[\w-]+\.\w", arquivo.name)


class PedidoTest(ComSite):
    def test_pedido_de_assinatura_chega_e_da_para_responder(self):
        resposta = self.pedido(telefone="11 99999-0000", recado="Somos 200.\nTemos 6 projetos.")
        self.assertRedirects(resposta, "/pedido-recebido/")
        [carta] = mail.outbox
        self.assertEqual((carta.to, carta.reply_to), (["vendas@reeflua.example"], ["helena@organizacao.example"]))
        for certo in ("Plano: Acompanhado (de 31 a 120 pessoas que pedem reembolso)", "Empresa ou organização: Organização Exemplo",
                      "Seu nome: Helena Exemplo", "Telefone: 11 99999-0000", "Recado: Somos 200.\nTemos 6 projetos."):
            self.assertIn(certo, carta.body)
        self.assertContains(self.client.get("/pedido-recebido/"), "Pedido de contratação")
        self.assertEqual(carta.subject, "Reeflua: pedido de contratação")

    def test_pedido_de_demonstracao(self):
        self.pedido(DEMONSTRACAO)
        self.assertEqual(mail.outbox[0].subject, "Reeflua: pedido de demonstração")
        self.assertIn("Pessoas que pedem reembolso: Até 30", mail.outbox[0].body)
        self.assertContains(self.client.get("/pedido-recebido/"), "Pedido de demonstração")

    def test_o_botao_do_plano_ja_marca_o_plano(self):
        marcado = 'value="sob-medida" required checked'
        self.assertContains(self.client.get("/planos/"), "/quero-assinar/?plano=sob-medida")
        self.assertContains(self.client.get("/quero-assinar/?plano=sob-medida"), marcado)
        self.assertNotContains(self.client.get("/quero-assinar/?plano=outro"), "checked")

    def test_confirmacao_so_para_quem_enviou(self):
        self.assertRedirects(self.client.get("/pedido-recebido/"), "/")

    def test_campo_errado_nao_envia_nem_apaga_o_que_foi_escrito(self):
        for campo, valor in (("nome", " \u200b "), ("empresa", ""), ("email", "sem@arroba"), ("plano", "gratis"), ("plano", "")):
            resposta = self.pedido(**{campo: valor, "recado": "Seis projetos."})
            self.assertContains(resposta, "Nada foi enviado ainda")
            self.assertContains(resposta, "Seis projetos.")
            self.assertTrue(resposta.context["form"].errors[campo])
        self.assertEqual(mail.outbox, [])

    def test_campo_vazio_diz_o_que_falta(self):
        nome, email, empresa = "Escreva o seu nome.", "Escreva o seu e-mail.", "Escreva o nome da empresa."
        for url, proprio in ((ASSINAR, "Escolha um plano."), (DEMONSTRACAO, "Escolha quantas pessoas pedem reembolso.")):
            vazio = self.client.post(url, {"nome": ""})
            for frase in (nome, email, empresa, proprio):
                self.assertContains(vazio, frase)
            self.assertNotContains(vazio, "Este campo é obrigatório")
        invisivel = self.pedido(nome=" \u200b ", empresa="\u200b")
        self.assertContains(invisivel, nome)
        self.assertContains(invisivel, empresa)

    def test_os_dois_formularios_pedem_na_mesma_ordem(self):
        for url, proprio in ((ASSINAR, "plano"), (DEMONSTRACAO, "pessoas")):
            resposta = self.client.get(url)
            comuns = ["nome", "email", "empresa", "telefone", "recado", "confirmacao"]
            na_tela = list(dict.fromkeys(re.findall(r'<(?:input|select|textarea)[^>]* name="(\w+)"', resposta.content.decode())))
            self.assertEqual([n for n in na_tela if n not in (proprio, "csrfmiddlewaretoken")], comuns, url)
            self.assertEqual([n for n in resposta.context["form"].fields if n != proprio], comuns, url)

    def test_quebra_de_linha_nao_cria_campo_falso_nem_cabecalho(self):
        self.pedido(nome="Helena\r\nBcc: todos@empresa.example", empresa="Org\nPlano: Outro", telefone="11\r\nPlano: Outro")
        carta = mail.outbox[0]
        self.assertIn("Seu nome: Helena Bcc: todos@empresa.example\n", carta.body)
        self.assertIn("Telefone: 11 Plano: Outro", carta.body)
        self.assertNotIn("\nPlano: Outro", carta.body)
        self.assertEqual(carta.recipients(), ["vendas@reeflua.example"])
        self.assertEqual(self.pedido(email="a@b.example\nBcc: c@d.example").status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    def test_marca_invisivel_no_email_sai_e_o_pedido_chega(self):
        for n, email in enumerate(("helena@org.example\u200e", "helena@org.example\u202c", "\u200ehelena@org\u2060.example ")):
            self.assertRedirects(self.pedido(email=email, recado=str(n)), "/pedido-recebido/")
            self.assertEqual(mail.outbox[-1].reply_to, ["helena@org.example"])

    def test_email_que_o_envio_recusaria_e_erro_do_campo(self):
        resposta = self.pedido(email="helena@" + "é" * 62 + ".example")
        self.assertEqual(resposta.context["form"].errors["email"], ["Informe um e-mail válido, como nome@empresa.com.br."])
        self.assertRedirects(self.pedido(email="helena@organização.example"), "/pedido-recebido/")

    def test_texto_malicioso_aparece_como_texto(self):
        resposta = self.pedido(nome='"><script>alert(1)</script>', email="errado")
        self.assertNotContains(resposta, "<script>alert(1)")

    def test_quebra_de_linha_conta_como_no_navegador(self):
        self.assertRedirects(self.pedido(recado="a" * 499 + "\r\n" + "b" * 500), "/pedido-recebido/")
        self.assertContains(self.pedido(recado="a" * 1001), "Nada foi enviado ainda")

    def test_sem_plano_o_erro_fica_ligado_as_opcoes(self):
        resposta = self.pedido(plano="")
        self.assertContains(resposta, 'aria-describedby="id_plano_error"')
        self.assertContains(resposta, 'id="id_plano_error"')

    def test_aviso_de_erro_leva_ao_campo(self):
        errado = self.pedido(email="helena@empresa")
        self.assertContains(errado, '<a href="#id_email">E-mail de trabalho</a>')
        self.assertNotContains(errado, 'href="#id_nome"')
        for url in (ASSINAR, DEMONSTRACAO):
            vazio = self.client.post(url, {"nome": ""}).content.decode()
            campos = re.findall(r'<a href="#(id_\w+)">', vazio)
            self.assertEqual(len(campos), 4, url)
            for campo in campos:
                self.assertEqual(vazio.count(f'id="{campo}"'), 1, campo)

    def test_confirmacao_tem_um_contato_para_quem_errou_o_email(self):
        self.pedido()
        self.assertContains(self.client.get("/pedido-recebido/"), "mailto:vendas@reeflua.example")

    def test_confirmacao_mostra_o_dia_do_envio(self):
        with patch("intra.views.site.localdate", return_value=date(2026, 3, 9)):
            self.pedido()
        self.assertContains(self.client.get("/pedido-recebido/"), "09/03/2026")

    def test_robo_que_preenche_o_campo_escondido(self):
        resposta = self.pedido(confirmacao="x")
        for certo in ("Não conseguimos enviar", "mailto:vendas@reeflua.example", "chame no WhatsApp"):  # se for gente, tem saída
            self.assertContains(resposta, certo)
        self.assertEqual(mail.outbox, [])

    def test_envio_de_outro_site_e_recusado(self):
        self.client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.pedido().status_code, 403)
        self.assertEqual(mail.outbox, [])


class QuandoNaoSaiTest(ComSite):
    def recusa(self, texto, **campos):
        resposta = self.pedido(**campos)
        self.assertContains(resposta, texto)
        self.assertContains(resposta, "Helena Exemplo")  # o que a pessoa escreveu continua na tela
        self.assertRedirects(self.client.get("/pedido-recebido/"), "/")

    def test_sem_endereco_ou_na_demonstracao_nada_e_enviado_nem_confirmado(self):
        for ajuste in ({"SITE_EMAIL": ""}, {"DEMO": True}):
            with self.settings(**ajuste):
                self.assertNotContains(self.pedido(), "<form")
                self.assertRedirects(self.client.get("/pedido-recebido/"), "/")
        self.assertEqual(mail.outbox, [])
        self.assertFalse(TentativaAcesso.objects.exists())

    def test_correio_fora_avisa_e_deixa_tentar_de_novo(self):
        with patch("django.core.mail.EmailMessage.send", side_effect=SMTPException):
            self.recusa("Não conseguimos enviar")
            self.assertContains(self.pedido(), "mailto:vendas@reeflua.example")
        with patch("django.core.mail.EmailMessage.send", return_value=0):
            self.recusa("Não conseguimos enviar")
        # O que não saiu não gasta o limite da pessoa nem segura o próximo, mas conta no total
        self.assertEqual(list(TentativaAcesso.objects.values_list("chave", flat=True)), ["falhou"] * 3)
        self.assertRedirects(self.pedido(), "/pedido-recebido/")
        self.assertEqual(len(mail.outbox), 1)

    def test_o_mesmo_pedido_duas_vezes_manda_um_email(self):
        self.pedido()
        self.assertRedirects(self.pedido(), "/pedido-recebido/")
        self.assertEqual(len(mail.outbox), 1)
        self.pedido(recado="Corrigindo: somos 300.")
        self.assertEqual(len(mail.outbox), 2)

    def test_segundo_clique_enquanto_o_primeiro_ainda_sai(self):
        enviar, respostas = mail.EmailMessage.send, []

        def lento(carta, **opcoes):
            if not respostas:
                respostas.append(None)
                respostas.append(self.pedido())  # chega no meio do envio
            return enviar(carta, **opcoes)

        with patch("django.core.mail.EmailMessage.send", lento):
            self.assertRedirects(self.pedido(), "/pedido-recebido/")
        self.assertContains(respostas[1], site.SAINDO)
        self.assertEqual(len(mail.outbox), 1)

    def test_envio_interrompido_no_meio_nao_segura_o_proximo(self):
        with patch("django.core.mail.EmailMessage.send", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.pedido()
        TentativaAcesso.objects.update(criada_em=timezone.now() - timedelta(seconds=61))
        self.assertRedirects(self.pedido(), "/pedido-recebido/")
        self.assertEqual(len(mail.outbox), 1)

    def test_com_o_correio_parado_as_falhas_enchem_o_total(self):
        with patch.object(tentativas, "SITE_TOTAL", 3), \
                patch("django.core.mail.EmailMessage.send", side_effect=SMTPException) as enviar:
            for n in range(5):
                self.pedido(email=f"p{n}@o.example")
            self.assertEqual(enviar.call_count, 3)

    def test_a_confirmacao_nao_usa_sessao_vence_em_uma_hora_e_nao_aceita_cookie_inventado(self):
        resposta = self.pedido()
        self.assertNotIn(settings.SESSION_COOKIE_NAME, resposta.cookies)
        cookie = resposta.cookies["pedido_do_site"]
        self.assertEqual((cookie["max-age"], cookie["path"], cookie["httponly"]), (3600, "/pedido-recebido/", True))
        self.assertNotIn("helena", cookie.value.lower())
        with patch("django.core.signing.time.time", return_value=time.time() + 3601):
            self.assertRedirects(self.client.get("/pedido-recebido/"), "/")
        self.client.cookies["pedido_do_site"] = "assinar 01/01/2026"
        self.assertRedirects(self.client.get("/pedido-recebido/"), "/")

    def test_limite_por_pessoa_e_no_total(self):
        with patch.object(tentativas, "SITE_POR_EMAIL", 2), patch.object(tentativas, "SITE_TOTAL", 3):
            for n in range(2):
                self.pedido(recado=str(n))
            self.client = Client()  # a confirmação do pedido anterior fica no cookie
            self.recusa(site.CHEIO, recado="mais um", email="HELENA@organizacao.example")
            self.pedido(email="outra@organizacao.example")
            self.client = Client()
            self.recusa(site.CHEIO, email="terceira@organizacao.example")
            self.assertEqual(len(mail.outbox), 3)
            TentativaAcesso.objects.update(criada_em=timezone.now() - timedelta(minutes=61))
            self.assertRedirects(self.pedido(recado="depois"), "/pedido-recebido/")
        self.assertEqual(TentativaAcesso.objects.count(), 1)  # os antigos foram apagados

    def test_guarda_so_marcas_e_nao_mexe_no_limite_de_senha(self):
        self.pedido(email=self.dono.email)
        [linha] = TentativaAcesso.objects.all()
        self.assertEqual((linha.tipo, len(linha.chave)), (tentativas.SITE, 64))
        self.assertNotIn("@", linha.chave)


@skipUnlessDBFeature("has_select_for_update")
class PedidosJuntosTest(TransactionTestCase):
    def test_o_igual_espera_o_primeiro_gravar_e_e_recusado(self):
        """O segundo começa com o primeiro ainda não gravado: sem esperar, não o veria, e sairiam dois e-mails."""
        respostas = []

        def segundo():
            try:
                respostas.append(tentativas.anotar_pedido_do_site("h@o.example", "igual"))
            finally:
                connection.close()

        outro = threading.Thread(target=segundo)
        with transaction.atomic():
            anotado, recusa = tentativas.anotar_pedido_do_site("h@o.example", "igual")
            outro.start()
            outro.join(1)
            self.assertEqual(respostas, [])
        outro.join(10)
        self.assertTrue(anotado)
        self.assertEqual((recusa, respostas), ("", [(None, tentativas.SITE_SAINDO)]))
        self.assertEqual(TentativaAcesso.objects.count(), 1)


class ConfiguracaoTest(BaseReembolso):
    def subir(self, **ambiente):
        return subprocess.run(
            [sys.executable, "-c", "from base import settings as s; print(s.SITE_ATIVO, s.SITE_EMAIL, s.SITE_WHATSAPP)"],
            env={**os.environ, "DJANGO_DEBUG": "True", "DATABASE_URL": "", "DADOS_CHAVE": "", "SITE_WHATSAPP": "", **ambiente},
            cwd=settings.BASE_DIR, capture_output=True, text=True,
        )

    def test_valor_errado_impede_de_subir(self):
        self.assertEqual(self.subir(SITE_ATIVO="", SITE_EMAIL="").stdout.split(), ["False"])
        self.assertEqual(self.subir(SITE_ATIVO=" TRUE ", SITE_EMAIL="a@b.example").stdout.split(), ["True", "a@b.example"])
        self.assertIn("SITE_ATIVO precisa", self.subir(SITE_ATIVO="sim").stderr)
        self.assertIn("SITE_EMAIL precisa", self.subir(SITE_EMAIL="a@b.example, c@d.example").stderr)

    def test_whatsapp_guarda_so_os_numeros_e_recusa_o_que_abriria_outra_conversa(self):
        for certo in (NUMERO, " +55 (11) 90000-0000 "):
            self.assertEqual(self.subir(SITE_ATIVO="", SITE_EMAIL="", SITE_WHATSAPP=certo).stdout.split(), ["False", NUMERO])
        for errado in ("11900000000", "55119000", f"{NUMERO}, {NUMERO}", "wa.me/5511900000000"):
            self.assertIn("SITE_WHATSAPP precisa", self.subir(SITE_WHATSAPP=errado).stderr, errado)

    def test_os_enderecos_do_site_sao_os_que_o_cadastro_incompleto_pode_ver(self):
        self.assertEqual(
            {reverse(f"intra:site_{n}") for n in ("planos", "assinar", "demonstracao", "privacidade")}, set(PAGINAS))
