from collections import Counter
from datetime import datetime
from decimal import Decimal
from xml.sax.saxutils import escape

from django.contrib.staticfiles import finders
from django.db.models import Q
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

from apps.logistica.models import Entrega
from apps.pedidos.models import Pedido
from apps.reportes.excel import construir_excel

COLUMNAS_PEDIDOS = ["Pedido", "Solicitado el", "Estado", "Entregado el", "Total del pedido (COP)"]
COLUMNAS_ENTREGAS = ["Entrega", "Pedido", "Vehículo", "Estado", "Destino", "Salida", "Entrega efectiva"]


def _fecha_excel(fecha):
    if fecha is not None and timezone.is_aware(fecha):
        return timezone.localtime(fecha).replace(tzinfo=None)
    return fecha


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


def generar_reporte_usuario(usuario):
    resumen, titulo_historial, columnas, filas, _ = _datos_reporte(usuario)
    return construir_excel(
        f"Reporte individual · {usuario.get_rol_display()}",
        [("Generado", _fecha_excel(timezone.now())), *resumen],
        columnas, filas, seccion=titulo_historial,
    )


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
        topMargin=82, bottomMargin=36, title="Reporte general del usuario",
    )
    logo = finders.find("img/Logo1.jpeg")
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
        if logo:
            canvas.drawImage(logo, documento.leftMargin, A4[1] - 67, width=62, height=44,
                             preserveAspectRatio=True, mask="auto")
        canvas.setFont("Helvetica-Bold", 13)
        canvas.setFillColor(colors.HexColor("#172B49"))
        canvas.drawString(documento.leftMargin + (72 if logo else 0), A4[1] - 48, "ConstruTrans")
        canvas.setStrokeColor(colors.HexColor("#F59E0B"))
        canvas.line(documento.leftMargin, A4[1] - 73, A4[0] - documento.rightMargin, A4[1] - 73)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#526477"))
        canvas.drawRightString(A4[0] - documento.rightMargin, 20, f"Página {documento.page}")

    doc.build(contenido, onFirstPage=pie_pagina, onLaterPages=pie_pagina)
