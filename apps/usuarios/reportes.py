from collections import Counter
from datetime import datetime
from decimal import Decimal
from xml.sax.saxutils import escape

from django.db.models import Q
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from apps.logistica.models import Entrega
from apps.pedidos.models import Pedido

FORMATO_FECHA = "dd/mm/yyyy hh:mm"
FORMATO_COP = '"$"#,##0.00'
COLUMNAS_PEDIDOS = ["Pedido", "Solicitado el", "Estado", "Entregado el", "Total del pedido (COP)"]
COLUMNAS_ENTREGAS = ["Entrega", "Pedido", "Vehículo", "Estado", "Destino", "Salida", "Entrega efectiva"]


def _fecha_excel(fecha):
    if fecha is not None and timezone.is_aware(fecha):
        return timezone.localtime(fecha).replace(tzinfo=None)
    return fecha


def _formatear_hoja(hoja, anchos):
    for celda, ancho in zip(hoja[1], anchos, strict=True):
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill(fill_type="solid", fgColor="4472C4")
        hoja.column_dimensions[celda.column_letter].width = ancho
    hoja.freeze_panes = "A2"


def _datos_reporte_cliente(usuario):
    pedidos = (
        Pedido.objects.using(usuario._state.db)
        .filter(usuario=usuario)
        .prefetch_related("entregas")
        .order_by("-fecha_solicitud", "-pk")
    )
    estados = Counter()
    total_entregado = Decimal("0")

    historial = []
    for pedido in pedidos.iterator(chunk_size=500):
        estados[pedido.estado] += 1
        fecha_entrega = None
        if pedido.estado == Pedido.ENTREGADO:
            total_entregado += pedido.total
            fecha_entrega = pedido.fecha_entrega_completada
        historial.append([
            pedido.codigo_pedido,
            _fecha_excel(pedido.fecha_solicitud),
            pedido.get_estado_display(),
            _fecha_excel(fecha_entrega),
            pedido.total,
        ])
    total_pedidos = sum(estados.values())
    entregados = estados[Pedido.ENTREGADO]
    cancelados = estados[Pedido.CANCELADO]
    resumen = [
        ("Pedidos realizados", total_pedidos),
        ("Entregados con éxito", entregados),
        ("Cancelados", cancelados),
        ("En proceso", total_pedidos - entregados - cancelados),
        ("Importe de pedidos entregados (COP)", total_entregado),
    ]
    return resumen, historial


def _datos_reporte_conductor(usuario):
    entregas = (
        Entrega.objects.using(usuario._state.db)
        .filter(
            Q(conductor__usuario_id=usuario.pk)
            | Q(conductor__isnull=True, conductor_usuario_id=usuario.pk)
        )
        .select_related("vehiculo", "pedido")
        .order_by("-id_entrega")
    )
    estados = Counter()
    historial = []
    for entrega in entregas.iterator(chunk_size=500):
        estados[entrega.estado] += 1
        historial.append([
            entrega.pk, entrega.pedido_id, entrega.vehiculo.placa if entrega.vehiculo else "",
            entrega.get_estado_display(),
            entrega.direccion_entrega.strip() or entrega.pedido.direccion_destino.strip() or "Sin registrar",
            _fecha_excel(entrega.fecha_salida),
            _fecha_excel(entrega.fecha_entrega),
        ])
    return [
        ("Entregas asignadas", len(historial)),
        ("Entregadas con éxito", estados["entregado"]),
        ("Canceladas", estados["cancelado"]),
        ("En ruta", estados["en_ruta"]),
        ("Pendientes", estados["pendiente"]),
    ], historial


def _datos_reporte(usuario):
    resumen = [
        ("Usuario", usuario.nombre_mostrar),
        ("ID del usuario", usuario.pk),
        ("Rol", usuario.get_rol_display()),
        ("Correo electrónico", usuario.email),
        ("Teléfono", usuario.telefono),
        ("Documento", f"{usuario.tipo_documento} {usuario.documento}"),
        ("Estado", usuario.get_estado_display()),
        ("Fecha de registro", _fecha_excel(usuario.date_joined)),
    ]
    if usuario.rol == "cliente":
        indicadores, historial = _datos_reporte_cliente(usuario)
        return resumen + indicadores, "Pedidos", COLUMNAS_PEDIDOS, historial, (50, 100, 145, 100, 116)
    if usuario.rol == "conductor":
        indicadores, historial = _datos_reporte_conductor(usuario)
        return resumen + indicadores, "Entregas", COLUMNAS_ENTREGAS, historial, (47, 42, 54, 60, 136, 86, 86)
    return resumen, "", [], [], ()


def _agregar_fila_excel(hoja, fila):
    hoja.append(fila)
    for celda in hoja[hoja.max_row]:
        if isinstance(celda.value, str):
            celda.data_type = "s"
        elif isinstance(celda.value, datetime):
            celda.number_format = FORMATO_FECHA
        elif isinstance(celda.value, Decimal):
            celda.number_format = FORMATO_COP


def generar_reporte_usuario(usuario):
    datos_resumen, titulo_historial, columnas, datos_historial, _ = _datos_reporte(usuario)
    libro = Workbook()
    resumen = libro.active
    resumen.title = "Resumen"
    resumen.append(["Indicador", "Valor"])
    for fila in datos_resumen:
        _agregar_fila_excel(resumen, fila)
    _formatear_hoja(resumen, (41, 46))
    if titulo_historial:
        historial = libro.create_sheet(titulo_historial)
        historial.append(columnas)
        for fila in datos_historial:
            _agregar_fila_excel(historial, fila)
        _formatear_hoja(historial, (27,) * len(columnas))
        if "Destino" in columnas:
            destino = historial[1][columnas.index("Destino")].column_letter
            historial.column_dimensions[destino].width = 48
            for celda in historial[destino][1:]:
                celda.alignment = Alignment(wrap_text=True, vertical="center")
        historial.auto_filter.ref = historial.dimensions
    return libro


def _fecha_pdf(fecha):
    return fecha.strftime("%d/%m/%Y %H:%M") if fecha else "-"


def _importe_pdf(importe):
    return f"${importe:,.2f}".translate(str.maketrans(",.", ".,"))


def _tabla_pdf(filas, anchos):
    tabla = LongTable(filas, colWidths=anchos, repeatRows=1, hAlign="LEFT")
    tabla.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#24466A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#EDF3F8"), colors.white]),
    ]))
    return tabla


def _valor_pdf(valor):
    if isinstance(valor, datetime):
        return _fecha_pdf(valor)
    if isinstance(valor, Decimal):
        return _importe_pdf(valor)
    return "-" if valor is None or valor == "" else valor


def generar_reporte_usuario_pdf(usuario, destino):
    resumen, titulo_historial, columnas, historial, anchos = _datos_reporte(usuario)
    estilos = getSampleStyleSheet()
    doc = SimpleDocTemplate(
        destino, pagesize=A4, leftMargin=36, rightMargin=36,
        topMargin=36, bottomMargin=36, title="Reporte general del usuario",
    )
    filas_resumen = [["Indicador", "Valor"]]
    for etiqueta, valor in resumen:
        if isinstance(valor, str):
            valor = Paragraph(escape(valor), estilos["BodyText"])
        filas_resumen.append([etiqueta, _valor_pdf(valor)])
    contenido = [
        Paragraph("Reporte general del usuario", estilos["Title"]),
        Spacer(1, 12),
        _tabla_pdf(filas_resumen, [245, 266]),
    ]
    if titulo_historial:
        contenido.extend([
            Spacer(1, 12),
            Paragraph(f"Historial de {titulo_historial.lower()}", estilos["Heading2"]),
        ])
    if historial:
        filas = [columnas, *[[_valor_pdf(valor) for valor in fila] for fila in historial]]
        if "Destino" in columnas:
            indice = columnas.index("Destino")
            estilo_destino = ParagraphStyle("Destino", fontSize=9, leading=11)
            for fila in filas[1:]:
                fila[indice] = Paragraph(escape(fila[indice]), estilo_destino)
        contenido.append(_tabla_pdf(filas, anchos))
    elif titulo_historial:
        contenido.append(Paragraph("Aún no hay registros.", estilos["BodyText"]))

    def pie_pagina(canvas, documento):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#526477"))
        canvas.drawRightString(A4[0] - documento.rightMargin, 20, f"Página {documento.page}")

    doc.build(contenido, onFirstPage=pie_pagina, onLaterPages=pie_pagina)
