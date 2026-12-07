import xml.etree.ElementTree as ET
from calendar import monthrange
from decimal import Decimal
from io import BytesIO
from textwrap import wrap
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import openpyxl
from django import forms
from django.contrib.staticfiles import finders
from django.core.exceptions import BadRequest
from django.db.models import Max, Min, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils.dates import MONTHS
from django.utils.timezone import localtime, now
from openpyxl.drawing.image import Image as ExcelImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table as ExcelTable
from openpyxl.worksheet.table import TableStyleInfo
from PIL import Image as RasterImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.catalogo.models import MaterialConstruccion as Material
from apps.catalogo.services.kardex import calcular_nivel_alerta_stock
from apps.logistica.models import Vehiculo
from apps.pedidos.models import Pedido
from apps.usuarios.models import Usuario
from apps.usuarios.views import admin_required
from config.utils import registrar_actividad

REPORT_FIELDS = {
    "clientes": [
        ("id", "ID"),
        ("nombre", "Nombre"),
        ("email", "Correo"),
        ("telefono", "Teléfono"),
        ("estado", "Estado"),
        ("fecha_registro", "Fecha y hora de registro"),
    ],
    "materiales": [
        ("id", "ID"),
        ("nombre", "Nombre"),
        ("tipo", "Tipo"),
        ("precio", "Precio"),
        ("stock", "Stock"),
    ],
    "ventas": [
        ("id", "ID"),
        ("cliente", "Cliente"),
        ("fecha", "Fecha"),
        ("total", "Total"),
        ("estado", "Estado"),
    ],
    "pedidos": [
        ("id", "ID"),
        ("cliente", "Cliente"),
        ("fecha", "Fecha"),
        ("materiales", "Materiales"),
        ("total", "Total"),
        ("estado", "Estado"),
    ],
}


class PeriodoReporteForm(forms.Form):
    consulta = forms.ChoiceField(
        choices=[("fechas", "Reporte por fechas"), ("general", "Reporte general")],
        required=False,
        error_messages={"invalid_choice": "Selecciona un tipo de reporte válido."},
    )
    mes = forms.DateField(
        label="Mes y año", required=False, input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month", "class": "form-control", "required": True}),
        error_messages={"invalid": "Selecciona un mes válido."},
    )
    desde = forms.DateField(
        label="Fecha inicial", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
        error_messages={"invalid": "Selecciona una fecha inicial válida."},
    )
    hasta = forms.DateField(
        label="Fecha final", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
        error_messages={"invalid": "Selecciona una fecha final válida."},
    )

    def clean(self):
        cleaned = super().clean()
        mes, desde, hasta = (cleaned.get(campo) for campo in ("mes", "desde", "hasta"))
        if cleaned.get("consulta") == "general" and (mes or desde or hasta):
            raise forms.ValidationError("El reporte general incluye todo el historial y se consulta sin fechas.")
        if mes and (desde or hasta):
            raise forms.ValidationError("Elige un mes o un rango de fechas.")
        if desde and hasta and desde > hasta:
            raise forms.ValidationError("La fecha inicial debe ser anterior o igual a la final.")
        if mes:
            cleaned["desde"] = mes
            cleaned["hasta"] = mes.replace(day=monthrange(mes.year, mes.month)[1])
        return cleaned


def _filtrar_fechas(queryset, campo, periodo):
    if periodo.get("desde"):
        queryset = queryset.filter(**{f"{campo}__date__gte": periodo["desde"]})
    if periodo.get("hasta"):
        queryset = queryset.filter(**{f"{campo}__date__lte": periodo["hasta"]})
    return queryset


def _pedidos_del_periodo(periodo):
    pedidos = Pedido.objects.all()
    if periodo.get("desde") or periodo.get("hasta"):
        pedidos = pedidos.alias(fecha_reporte=Coalesce("fecha", "fecha_solicitud"))
    return _filtrar_fechas(pedidos, "fecha_reporte", periodo)


def _report_data(tipo, filtros):
    fields = REPORT_FIELDS.get(tipo)
    if fields is None:
        raise Http404("Tipo de reporte no disponible.")

    form = PeriodoReporteForm(filtros)
    if not form.is_valid():
        raise BadRequest("El período del reporte no es válido.")
    periodo = form.cleaned_data
    if periodo.get("consulta") == "fechas" and not (periodo.get("desde") or periodo.get("hasta")):
        raise BadRequest("Selecciona un mes o indica al menos una fecha.")
    if tipo == "materiales" and (periodo.get("desde") or periodo.get("hasta")):
        raise BadRequest("El inventario vigente está disponible en Reporte general.")

    if tipo == "clientes":
        records = [
            {
                "id": user.id,
                "nombre": f"{user.nombres} {user.apellidos}".strip(),
                "email": user.email,
                "telefono": user.telefono or "N/A",
                "estado": user.estado,
                "fecha_registro": localtime(user.date_joined).isoformat(sep=" ", timespec="seconds"),
            }
            for user in _filtrar_fechas(Usuario.objects.filter(rol="cliente"), "date_joined", periodo)
        ]
    elif tipo == "materiales":
        records = [
            {
                "id": material.id,
                "nombre": material.nombre,
                "tipo": material.tipo or "N/A",
                "precio": material.precio or Decimal("0"),
                "stock": material.stock,
            }
            for material in Material.objects.select_related("catalogo").all()
        ]
    else:
        pedidos = _pedidos_del_periodo(periodo).select_related("cliente__usuario")
        if tipo == "pedidos":
            pedidos = pedidos.prefetch_related("detalles__material")

        records = []
        for pedido in pedidos:
            cliente = pedido.cliente.usuario if pedido.cliente_id else None
            cliente_nombre = f"{cliente.nombres} {cliente.apellidos}".strip() if cliente else "N/A"
            fecha = pedido.fecha or pedido.fecha_solicitud
            record = {
                "id": pedido.id,
                "cliente": cliente_nombre,
                "fecha": localtime(fecha).date().isoformat() if fecha else "N/A",
                "total": pedido.total or pedido.precio or Decimal("0"),
                "estado": pedido.estado,
            }
            if tipo == "pedidos":
                detalles = list(pedido.detalles.all())
                record["materiales"] = (
                    ", ".join(
                        f"{detalle.cantidad} x {detalle.material.nombre}" for detalle in detalles
                    )
                    or "Sin materiales"
                )
                record["detalles"] = detalles
            records.append(record)

    return fields, records, periodo


def _etiqueta_periodo(periodo):
    desde, hasta = periodo.get("desde"), periodo.get("hasta")
    if desde and hasta:
        return f"{desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
    if desde:
        return f"Desde {desde:%d/%m/%Y}"
    if hasta:
        return f"Hasta {hasta:%d/%m/%Y}"
    return "Historial completo"


def _format_money(value):
    amount = Decimal(str(value or 0))
    return f"{amount:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


@admin_required
def reportes_admin(request):
    form = PeriodoReporteForm(request.GET)
    periodo_valido = form.is_valid()
    fechas = {campo: form[campo].value() for campo in ("mes", "desde", "hasta") if form[campo].value()}
    modo_consulta = form["consulta"].value() or ("fechas" if fechas else "")
    editar = modo_consulta == "fechas" and request.GET.get("editar") == "1"
    if periodo_valido and modo_consulta == "fechas" and request.GET.get("generar") == "1" and not fechas:
        form.add_error(None, "Selecciona un mes o indica al menos una fecha para generar la consulta.")
        periodo_valido = False

    generado = periodo_valido and not editar and (
        modo_consulta == "general" or (modo_consulta == "fechas" and bool(fechas))
    )
    context = {
        "periodo_form": form,
        "meses_consulta": MONTHS.items(),
        "modo_consulta": modo_consulta,
        "generado": generado,
    }
    if not generado:
        return render(request, "reportes/lista.html", context, status=200 if periodo_valido else 400)

    periodo = form.cleaned_data
    pedidos = _pedidos_del_periodo(periodo)
    usuarios = _filtrar_fechas(Usuario.objects.all(), "date_joined", periodo)
    total = pedidos.count()
    pendientes = pedidos.filter(estado="pendiente").count()
    en_ruta = pedidos.filter(estado="en_ruta").count()
    entregadas = pedidos.filter(estado="entregado").count()
    otros = max(0, total - pendientes - en_ruta - entregadas)
    distribucion_ordenes = [
        {"label": "Pendientes", "value": pendientes, "color": "#f59e0b"},
        {"label": "En Ruta", "value": en_ruta, "color": "#3b82f6"},
        {"label": "Entregadas", "value": entregadas, "color": "#10b981"},
        {"label": "Otros", "value": otros, "color": "#94a3b8"},
    ]

    # Calcular porcentajes
    pct_pendientes = (pendientes * 100 / total) if total > 0 else 0
    pct_en_ruta = (en_ruta * 100 / total) if total > 0 else 0
    pct_entregadas = (entregadas * 100 / total) if total > 0 else 0

    # Materiales con stock crítico
    materiales = Material.objects.all()
    stock_critico = [
        material
        for material in materiales.filter(stock_info__isnull=False).select_related(
            "stock_info", "unidad_medida"
        )
        if calcular_nivel_alerta_stock(
            material.stock_info.cantidad_actual, material.stock_info.stock_minimo
        ) == "critico"
    ] if modo_consulta == "general" else []

    totales_pedidos = {"total": Sum("total")}
    historial = []
    if modo_consulta == "general":
        fecha_pedido = Coalesce("fecha", "fecha_solicitud")
        totales_pedidos.update(primero=Min(fecha_pedido), ultimo=Max(fecha_pedido))
        for rol, etiqueta in (("cliente", "Clientes"), ("conductor", "Conductores")):
            extremos = usuarios.filter(rol=rol).aggregate(primero=Min("date_joined"), ultimo=Max("date_joined"))
            historial.append({"label": etiqueta, **extremos})
    resumen_pedidos = pedidos.aggregate(**totales_pedidos)
    if modo_consulta == "general":
        historial.append({
            "label": "Ventas y pedidos",
            "primero": resumen_pedidos["primero"],
            "ultimo": resumen_pedidos["ultimo"],
        })

    context.update({
        "fecha_generacion": now(),
        "historial": historial,
        "query_exportacion": urlencode({**fechas, "consulta": modo_consulta}),
        "query_editar": urlencode({"consulta": "fechas", "editar": 1, **fechas}),
        # Resumen de Órdenes
        "total_ordenes": total,
        "pendientes": pendientes,
        "en_ruta": en_ruta,
        "entregadas": entregadas,
        "otros": otros,
        "distribucion_ordenes": distribucion_ordenes,
        "pct_pendientes": pct_pendientes,
        "pct_en_ruta": pct_en_ruta,
        "pct_entregadas": pct_entregadas,
        # Resumen de Usuarios
        "total_clientes": usuarios.filter(rol="cliente").count(),
        "total_conductores": usuarios.filter(rol="conductor").count(),
        # Resumen de Inventario y Vehículos
        "total_materiales": materiales.count() if modo_consulta == "general" else None,
        "total_vehiculos": Vehiculo.objects.count() if modo_consulta == "general" else None,
        # Financiero
        "total_ingresos": resumen_pedidos["total"] or 0,
        # Stock Crítico
        "stock_critico": stock_critico,
    })
    return render(request, "reportes/lista.html", context)


@admin_required
def exportar_reporte_pdf(request, tipo):
    fields, records, periodo = _report_data(tipo, request.GET)
    generated_at = localtime(now())
    response = HttpResponse(content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="reporte_{tipo}_{generated_at.strftime("%Y%m%d")}.pdf"'
    )

    doc = SimpleDocTemplate(
        response,
        pagesize=landscape(letter),
        leftMargin=32,
        rightMargin=32,
        topMargin=30,
        bottomMargin=42,
    )
    elements = []
    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="BrandTitle",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=19,
            leading=23,
            textColor=colors.HexColor("#172033"),
            alignment=0,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportCell",
            parent=styles["BodyText"],
            fontName="Helvetica",
            fontSize=8,
            leading=11,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportHeader",
            parent=styles["BodyText"],
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=11,
            textColor=colors.white,
        )
    )

    logo_path = finders.find("img/Logo1.jpeg")
    if not logo_path:
        raise FileNotFoundError("No se encontró el logo estático img/Logo1.jpeg.")

    brand = Paragraph(
        "<font size='8' color='#F59E0B'>CONSTRU TRANS</font><br/>"
        "<font size='7' color='#64748B'>GESTIÓN DE CONSTRUCCIÓN Y TRANSPORTE</font>",
        styles["Normal"],
    )
    brand_header = Table(
        [[Image(logo_path, width=76, height=42, kind="proportional"), brand]],
        colWidths=[96, doc.width - 96],
    )
    brand_header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, -1), 2, colors.HexColor("#F59E0B")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ]
        )
    )
    elements.append(brand_header)
    elements.append(Spacer(1, 18))
    elements.append(
        Paragraph(f"Reporte de {tipo.replace('_', ' ').capitalize()}", styles["BrandTitle"])
    )
    elements.append(Spacer(1, 5))
    elements.append(
        Paragraph(
            f"Período: {'Inventario vigente' if tipo == 'materiales' else _etiqueta_periodo(periodo)}<br/>"
            f"Generado: {generated_at.isoformat(sep=' ', timespec='minutes')} "
            f"&nbsp;&nbsp;|&nbsp;&nbsp; Registros: {len(records)}",
            styles["Normal"],
        )
    )
    elements.append(Spacer(1, 18))

    if records:
        data = [[Paragraph(escape(label), styles["ReportHeader"]) for _, label in fields]]
        for record in records:
            row = []
            for key, _ in fields:
                value = record[key]
                if key in {"precio", "total"}:
                    value = _format_money(value)
                row.append(Paragraph(escape(str(value)), styles["ReportCell"]))
            data.append(row)

        column_widths = {
            "clientes": [35, 135, 175, 95, 70, 160],
            "materiales": [35, 180, 160, 110, 100],
            "ventas": [35, 165, 100, 115, 100],
            "pedidos": [35, 125, 85, 330, 90, 63],
        }[tipo]
        table = Table(data, colWidths=column_widths, repeatRows=1, splitByRow=1, splitInRow=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#172033")),
                    (
                        "ROWBACKGROUNDS",
                        (0, 1),
                        (-1, -1),
                        [
                            colors.white,
                            colors.HexColor("#F1F5F9"),
                        ],
                    ),
                    ("TEXTCOLOR", (0, 0), (-1, -1), colors.HexColor("#1E293B")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ALIGN", (0, 0), (0, -1), "CENTER"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    ("TOPPADDING", (0, 0), (-1, -1), 7),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                    ("LINEBELOW", (0, 0), (-1, 0), 1, colors.HexColor("#F59E0B")),
                    ("GRID", (0, 1), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                ]
            )
        )
        elements.append(table)
    else:
        elements.append(Paragraph("No hay registros para el período seleccionado.", styles["Normal"]))

    def draw_footer(canvas, _doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#CBD5E1"))
        canvas.line(doc.leftMargin, 30, landscape(letter)[0] - doc.rightMargin, 30)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawString(doc.leftMargin, 18, "ConstruTrans · Reporte administrativo")
        canvas.drawRightString(
            landscape(letter)[0] - doc.rightMargin,
            18,
            f"Página {canvas.getPageNumber()}",
        )
        canvas.restoreState()

    doc.build(elements, onFirstPage=draw_footer, onLaterPages=draw_footer)

    registrar_actividad(request, "otro", "reportes", None, f"Reporte de {tipo} exportado a PDF")

    return response


@admin_required
def exportar_reporte_excel(request, tipo):
    fields, records, periodo = _report_data(tipo, request.GET)
    generado = localtime()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"Reporte {tipo.capitalize()}"
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = "F59E0B"

    ultima_columna = get_column_letter(len(fields))
    fila_encabezados = 8
    ws.merge_cells(f"B2:{ultima_columna}2")
    ws.merge_cells(f"B3:{ultima_columna}3")
    ws.merge_cells("A5:C5")
    ws.merge_cells(f"D5:{ultima_columna}5")
    ws.merge_cells(f"A6:{ultima_columna}6")
    ws["B2"] = f"Reporte de {tipo.capitalize()}"
    ws["B3"] = "ConstruTrans"
    ws["B2"].font = Font(name="Calibri", size=14, bold=True, color="172033")
    ws["B3"].font = Font(name="Calibri", size=10, bold=True, color="92400E")
    ws["A5"] = f"Período: {'Inventario vigente' if tipo == 'materiales' else _etiqueta_periodo(periodo)}"
    ws["D5"] = f"Registros: {len(records)}"
    ws["A6"] = f"Generado: {generado:%d/%m/%Y %H:%M}"
    for referencia in ("A5", "D5", "A6"):
        ws[referencia].font = Font(name="Calibri", size=10, color="475569")
        ws[referencia].alignment = Alignment(vertical="center")
    for cell in ws[3]:
        cell.border = Border(bottom=Side(style="medium", color="F59E0B"))
    for row, height in {2: 25, 3: 19, 4: 7, 5: 18, 6: 18, 7: 7, 8: 23}.items():
        ws.row_dimensions[row].height = height

    logo_path = finders.find("img/Logo1.jpeg")
    if logo_path:
        logo_bytes = BytesIO()
        with RasterImage.open(logo_path) as logo:
            logo.thumbnail((120, 96))
            logo.save(logo_bytes, format="PNG")
        logo_bytes.seek(0)
        imagen = ExcelImage(logo_bytes)
        escala = min(1, 62 / imagen.width, 50 / imagen.height)
        imagen.width *= escala
        imagen.height *= escala
        ws.add_image(imagen, "A2")

    anchos = {"id": 11, "nombre": 28, "cliente": 28, "email": 36, "telefono": 19,
              "estado": 24, "fecha_registro": 30, "fecha": 15, "materiales": 52,
              "tipo": 24, "total": 20, "precio": 20, "stock": 13}
    for col, (key, label) in enumerate(fields, start=1):
        ws.column_dimensions[get_column_letter(col)].width = anchos[key]
        cell = ws.cell(fila_encabezados, col, label)
        cell.font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="172033")
        cell.alignment = Alignment(horizontal="center", vertical="center")

    body_font = Font(name="Calibri", size=10, color="172033")
    alternate_fill = PatternFill("solid", fgColor="F1F5F9")
    for index, record in enumerate(records, start=1):
        row = fila_encabezados + index
        lineas = 1
        for col, (key, _) in enumerate(fields, start=1):
            value = record[key]
            cell = ws.cell(row, col, value)
            if isinstance(value, str):
                cell.data_type = "s"
                lineas = max(lineas, len(wrap(value, width=anchos[key] - 3)))
            cell.font = body_font
            if index % 2 == 0:
                cell.fill = alternate_fill
            cell.alignment = Alignment(
                horizontal="right" if key in {"id", "total", "precio", "stock"} else "left",
                vertical="center",
                wrap_text=True,
                indent=1,
            )
            if key in {"total", "precio"}:
                cell.number_format = '"$"#,##0.00'
        ws.row_dimensions[row].height = min(409, 14 * lineas)

    ws.freeze_panes = f"A{fila_encabezados + 1}"
    if records:
        tabla = ExcelTable(
            displayName=f"Reporte{tipo.capitalize()}",
            ref=f"A{fila_encabezados}:{ultima_columna}{ws.max_row}",
        )
        tabla.tableStyleInfo = TableStyleInfo(
            showFirstColumn=False, showLastColumn=False, showRowStripes=False, showColumnStripes=False
        )
        ws.add_table(tabla)
    ws.print_area = f"A1:{ultima_columna}{ws.max_row}"
    ws.print_title_rows = f"1:{fila_encabezados}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0

    salida = BytesIO()
    wb.save(salida)
    response = HttpResponse(
        salida.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = (
        f'attachment; filename="reporte_{tipo}_{generado:%Y%m%d}.xlsx"'
    )
    registrar_actividad(request, "otro", "reportes", None, f"Reporte de {tipo} exportado a Excel")
    return response


@admin_required
def exportar_reporte_xml(request, tipo):
    fields, records, _ = _report_data(tipo, request.GET)
    root = ET.Element("reporte")
    root.set("tipo", tipo)
    root.set("fecha_generacion", now().strftime("%Y-%m-%d %H:%M:%S"))

    item_names = {
        "clientes": "cliente",
        "materiales": "material",
        "ventas": "venta",
        "pedidos": "pedido",
    }
    for record in records:
        item = ET.SubElement(root, item_names[tipo])
        for key, _ in fields:
            value = record[key]
            if key in {"precio", "total"}:
                value = str(value or 0)
            ET.SubElement(item, key).text = str(value)
        if tipo == "pedidos":
            details = ET.SubElement(item, "detalles")
            for detail in record["detalles"]:
                detail_node = ET.SubElement(details, "detalle")
                ET.SubElement(detail_node, "material").text = detail.material.nombre
                ET.SubElement(detail_node, "cantidad").text = str(detail.cantidad)

    # Convertir a string indentado
    from xml.dom import minidom

    xmlstr = minidom.parseString(ET.tostring(root)).toprettyxml(indent="   ")

    response = HttpResponse(xmlstr, content_type="application/xml")
    response["Content-Disposition"] = (
        f'attachment; filename="reporte_{tipo}_{now().strftime("%Y%m%d")}.xml"'
    )

    registrar_actividad(request, "otro", "reportes", None, f"Reporte de {tipo} exportado a XML")
    return response
