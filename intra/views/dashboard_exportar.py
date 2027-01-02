"""Dashboard em Excel e PowerPoint."""
import json
from base64 import b64decode
from io import BytesIO

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse, RawPostDataException
from django.utils.text import slugify
from django.utils.timezone import localtime, make_naive
from django.views.decorators.http import require_POST
from PIL.Image import DecompressionBombError
from pptx import Presentation
from pptx.util import Inches, Pt

from .. import contador, painel, relatorio_projeto
from ..catalogo import _tipos_despesa_labels
from ..comum import _is_gestor
from ..excel_dashboard import gerar_excel_dashboard
from ..filtros import Filtros, situacoes
from ..models import SolicitacaoReembolso
from ..pessoas import nome_de
from ..situacao import _get_status_descritivo, STATUS_ADMIN_LABELS
from ..textos import FORA_DO_XML

PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _so_do_financeiro(view):
    """Confere o papel e entrega o que a tela mandou. Conteúdo estranho é recusado, não dá erro no servidor."""
    @login_required
    @require_POST
    def conferida(request):
        if not _is_gestor(request.user):
            raise PermissionDenied("Acesso restrito a Gestores Administrativos.")
        try:
            return view(request, json.loads(request.body))
        except (
            ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError, DecompressionBombError,
            RawPostDataException,  # veio como formulário, que o Django já leu
        ):
            return HttpResponse("Requisição inválida.", status=400)

    return conferida


def _baixar(conteudo, tipo, extensao, comeco="dashboard_reembolsos"):
    nome = f"{comeco}_{localtime():%Y%m%d_%H%M%S}.{extensao}"
    return HttpResponse(conteudo, content_type=tipo, headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@_so_do_financeiro
def dashboard_export_pptx(request, dados):
    """Uma capa e um slide por gráfico escolhido. As imagens vêm prontas da tela."""
    apresentacao = Presentation()
    capa = apresentacao.slides.add_slide(apresentacao.slide_layouts[0])
    capa.shapes.title.text = FORA_DO_XML.sub("", dados["titulo_capa"])
    capa.placeholders[1].text = FORA_DO_XML.sub("", dados["subtitulo_capa"])

    for grafico in dados["charts"]:
        slide = apresentacao.slides.add_slide(apresentacao.slide_layouts[6])  # em branco
        titulo = slide.shapes.add_textbox(Inches(0.8), Inches(0.5), Inches(8.4), Inches(0.6))
        texto = titulo.text_frame.paragraphs[0].add_run()
        texto.text = FORA_DO_XML.sub("", grafico["title"])
        texto.font.size, texto.font.bold = Pt(20), True
        imagem = BytesIO(b64decode(grafico["image_data_url"].partition(",")[2]))
        figura = slide.shapes.add_picture(imagem, Inches(0.75), Inches(1.2), width=Inches(8))
        if figura.height > Inches(5.8):  # gráfico em pé, do celular: não pode passar da borda de baixo
            figura.width, figura.height = int(figura.width * Inches(5.8) / figura.height), Inches(5.8)
            figura.left = int((apresentacao.slide_width - figura.width) / 2)

    saida = BytesIO()
    apresentacao.save(saida)
    return _baixar(saida.getvalue(), PPTX, "pptx")


def _linhas(filtros):
    """Os pedidos que formam os números do dashboard e os itens deles."""
    por_situacao = situacoes(filtros.status)
    pedidos = SolicitacaoReembolso.objects.filter(
        filtros.q() & filtros.q_tipo(),
        por_situacao["concluido"] | por_situacao["em_processo"] | por_situacao["rejeitado"],
    ).select_related("user__perfil_solicitante").prefetch_related("itens").order_by("-criado_em", "-pk")
    tipos = _tipos_despesa_labels()

    def quando(data):  # a planilha não guarda fuso
        return make_naive(data) if data else None

    linhas_pedidos, linhas_itens = [], []
    for sol in pedidos:
        comeco = [sol.pk, nome_de(sol.user), sol.centro_custo]
        situacao = STATUS_ADMIN_LABELS.get(_get_status_descritivo(sol), sol.get_status_display())
        linhas_pedidos.append([
            *comeco, situacao, sol.valor_total, "Sim" if sol.pago else "Não", "Sim" if sol.concluido else "Não",
            quando(sol.criado_em), quando(sol.pago_em), quando(sol.concluido_em),
            sol.get_forma_pagamento_display() if sol.forma_pagamento else "",
        ])
        linhas_itens += [
            [
                *comeco, situacao, tipos.get(item.tipo_despesa, item.tipo_despesa), item.cod_despesa,
                item.data_despesa, item.descricao, item.valor, item.km,
            ]
            for item in sol.itens.all()
            if filtros.tipo_despesa in ("", item.tipo_despesa)
        ]
    return linhas_pedidos, linhas_itens


@_so_do_financeiro
def dashboard_export_excel(request, dados):
    """A planilha é calculada aqui, com os filtros que a tela aplicou."""
    filtros = Filtros.de(dados["filtros"])
    pedidos, itens = _linhas(filtros)
    return _baixar(gerar_excel_dashboard(painel.calcular(filtros), filtros, pedidos, itens), XLSX, "xlsx")


@_so_do_financeiro
def dashboard_contador(request, dados):
    """O que foi pago no período escolhido na janela. Os filtros do dashboard não entram."""
    try:
        conteudo = contador.gerar(str(dados.get("inicio") or ""), str(dados.get("fim") or ""))
    except contador.NaoDa as erro:
        return JsonResponse({"erro": str(erro)}, status=409)
    return _baixar(conteudo, XLSX, "xlsx", "contador")


@_so_do_financeiro
def dashboard_relatorio(request, dados):
    """O relatório de um projeto com os comprovantes. A tela pede a próxima parte até acabar."""
    filtros, numero = Filtros.de(dados["filtros"]), int(str(dados.get("parte") or 1))
    try:
        parte = relatorio_projeto.gerar(
            filtros, request.user, de=int(str(dados.get("de") or 0)), numero=numero, retrato=str(dados.get("retrato") or "")
        )
    except relatorio_projeto.NaoDa as erro:
        return JsonResponse({"erro": str(erro)}, status=409)
    nome = slugify(filtros.centro_custo) or "projeto"
    if numero > 1 or parte.proximo:
        nome += f"_parte_{numero}"
    return HttpResponse(parte.conteudo, content_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="relatorio_{nome}.pdf"',
        "Cache-Control": "private, no-store",
        "X-Proximo": parte.proximo or "",
        "X-Retrato": parte.retrato,
        "X-Sem-Abrir": parte.sem_abrir,
    })
