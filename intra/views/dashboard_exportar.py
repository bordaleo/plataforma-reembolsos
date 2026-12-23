"""Dashboard em Excel e PowerPoint."""
import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.utils import timezone
from django.utils.timezone import localtime

from ..catalogo import _tipos_despesa_labels, CENTROS_CUSTO
from ..comum import _is_gestor
from ..filtros import Filtros, situacoes
from ..models import SolicitacaoReembolso
from ..situacao import _get_status_descritivo, STATUS_ADMIN_LABELS


@login_required
def dashboard_export_pptx(request):
    """
    Recebe via POST um JSON com:
      - titulo_capa (str)
      - subtitulo_capa (str)
      - charts: [{ "title": str, "image_data_url": "data:image/png;base64,..."}]
    Gera um PPTX com uma capa e um slide por gráfico (somente os selecionados).
    """
    import json
    from io import BytesIO
    from datetime import datetime
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except Exception:
        return HttpResponse("Biblioteca python-pptx não está instalada no servidor.", status=500)

    if request.method != "POST":
        return HttpResponse(status=405)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponse("Requisição inválida", status=400)

    charts = payload.get("charts", [])
    titulo_capa = payload.get("titulo_capa") or "Dashboard de Reembolsos"
    subtitulo_capa = payload.get("subtitulo_capa") or datetime.now().strftime("%d/%m/%Y %H:%M")

    prs = Presentation()
    # Capa
    try:
        title_slide_layout = prs.slide_layouts[0]  # Title
    except Exception:
        title_slide_layout = prs.slide_layouts[6]  # Blank
    slide = prs.slides.add_slide(title_slide_layout)
    if hasattr(slide.shapes, "title") and slide.shapes.title:
        slide.shapes.title.text = titulo_capa
        if slide.placeholders and len(slide.placeholders) > 1:
            try:
                slide.placeholders[1].text = subtitulo_capa
            except Exception:
                pass
    else:
        # Fallback em layout em branco
        tx_box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(1))
        tx_box.text_frame.text = titulo_capa
        sub_box = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(1))
        sub_box.text_frame.text = subtitulo_capa

    # Um slide por gráfico
    for chart in charts:
        title = (chart.get("title") or "Gráfico").strip()
        data_url = chart.get("image_data_url") or ""
        if not data_url.startswith("data:image"):
            # Ignorar entradas inválidas
            continue
        try:
            header, b64data = data_url.split(",", 1)
        except ValueError:
            continue
        import base64
        try:
            image_bytes = base64.b64decode(b64data)
        except Exception:
            continue

        slide = prs.slides.add_slide(prs.slide_layouts[6])  # Blank
        # Título
        tx = slide.shapes.add_textbox(Inches(0.8), Inches(0.5), Inches(8.4), Inches(0.6))
        tf = tx.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        run = p.add_run()
        run.text = title
        try:
            run.font.size = Pt(20)
            run.font.bold = True
        except Exception:
            pass
        # Imagem centralizada
        img_stream = BytesIO(image_bytes)
        left = Inches(0.75)
        top = Inches(1.2)
        width = Inches(8.0)
        slide.shapes.add_picture(img_stream, left, top, width=width)

    # Retornar PPTX
    out = BytesIO()
    prs.save(out)
    out.seek(0)
    filename = f"dashboard_reembolsos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pptx"
    response = HttpResponse(
        out.read(),
        content_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _querysets_dashboard_export(dados):
    """Os mesmos pedidos que o dashboard está mostrando, pelos filtros enviados."""
    filtros = Filtros.de(dados)
    por_situacao = situacoes(filtros.status)
    queryset = SolicitacaoReembolso.objects.filter(
        filtros.q() & filtros.q_tipo(),
        por_situacao["concluido"] | por_situacao["em_processo"] | por_situacao["rejeitado"],
    ).select_related("user", "user__perfil_solicitante").prefetch_related("itens").order_by("-criado_em")
    return queryset, filtros.tipo_despesa


def _linhas_export_dashboard(queryset, tipo_despesa_filtro=""):
    centro_labels = dict(CENTROS_CUSTO)
    tipo_labels = _tipos_despesa_labels()
    solicitacoes_rows = []
    itens_rows = []

    def _fmt_dt(valor):
        if not valor:
            return ""
        try:
            return localtime(valor).strftime("%d/%m/%Y %H:%M")
        except Exception:
            return valor.strftime("%d/%m/%Y %H:%M") if hasattr(valor, "strftime") else str(valor)

    def _fmt_date(valor):
        if not valor:
            return ""
        return valor.strftime("%d/%m/%Y")

    for sol in queryset:
        perfil = getattr(sol.user, "perfil_solicitante", None)
        nome = ""
        if perfil and getattr(perfil, "nome_solicitante", None):
            nome = perfil.nome_solicitante
        else:
            nome = sol.user.get_full_name() or sol.user.email or ""
        centro = centro_labels.get(sol.centro_custo, sol.centro_custo or "")
        status_desc = STATUS_ADMIN_LABELS.get(_get_status_descritivo(sol), sol.get_status_display())
        solicitacoes_rows.append([
            sol.pk,
            nome,
            centro,
            sol.get_status_display(),
            status_desc,
            float(sol.valor_total or 0),
            "Sim" if sol.pago else "Não",
            "Sim" if sol.concluido else "Não",
            _fmt_dt(sol.criado_em),
            _fmt_dt(sol.concluido_em),
            sol.get_forma_pagamento_display() if sol.forma_pagamento else "",
        ])
        for item in sol.itens.all():
            if tipo_despesa_filtro and item.tipo_despesa != tipo_despesa_filtro:
                continue
            itens_rows.append([
                sol.pk,
                nome,
                centro,
                sol.get_status_display(),
                tipo_labels.get(item.tipo_despesa, item.tipo_despesa or ""),
                item.cod_despesa or "",
                _fmt_date(item.data_despesa),
                (item.descricao or "").strip(),
                float(item.valor or 0),
                float(item.km) if item.km is not None else "",
            ])
    return solicitacoes_rows, itens_rows


@login_required
def dashboard_export_excel(request):
    """
    Gera um XLSX com dashboards (gráficos nativos) e abas de dados no formato planilha/CSV.
    Recebe via POST o recorte atual do dashboard (KPIs, áreas, tipos, meses e filtros).
    """
    if not _is_gestor(request.user):
        return HttpResponse("Acesso restrito a Gestores Administrativos.", status=403)
    if request.method != "POST":
        return HttpResponse(status=405)

    try:
        from ..excel_dashboard import gerar_excel_dashboard
    except Exception:
        return HttpResponse("Biblioteca openpyxl não está instalada no servidor.", status=500)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except Exception:
        return HttpResponse("Requisição inválida", status=400)

    filtros = payload.get("filtros") or {}
    kpis = payload.get("kpis") or {}
    insights = payload.get("insights") or {}
    areas = payload.get("areas") or []
    tipos = payload.get("tipos") or {"labels": [], "valores": []}
    meses = payload.get("meses") or {"labels": [], "concluidos": [], "em_processo": [], "rejeitados": []}

    queryset, tipo_despesa_filtro = _querysets_dashboard_export(filtros)
    solicitacoes_rows, itens_rows = _linhas_export_dashboard(queryset, tipo_despesa_filtro)

    agora = localtime(timezone.now())
    out = gerar_excel_dashboard(
        kpis=kpis,
        filtros=payload.get("filtros_label") or {},
        insights=insights,
        areas=areas,
        tipos=tipos,
        meses=meses,
        solicitacoes_rows=solicitacoes_rows,
        itens_rows=itens_rows,
        gerado_em=agora.strftime("%d/%m/%Y %H:%M"),
    )
    filename = f"dashboard_reembolsos_{agora.strftime('%Y%m%d_%H%M%S')}.xlsx"
    response = HttpResponse(
        out.read(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
