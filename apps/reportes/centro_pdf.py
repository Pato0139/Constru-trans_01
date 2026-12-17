from decimal import Decimal
from xml.sax.saxutils import escape

from django.contrib.staticfiles import finders
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

NAVY = colors.HexColor("#172033")
MUTED = colors.HexColor("#475569")
GOLD = colors.HexColor("#F59E0B")
PALE = colors.HexColor("#F1F5F9")
LINE = colors.HexColor("#DCE4EE")


def _valor_pdf(valor, etiqueta):
    if valor is None:
        return "Sin datos"
    if "COP" in etiqueta and isinstance(valor, (int, float, Decimal)):
        return "$ " + f"{valor:,.2f}".translate(str.maketrans(",.", ".,"))
    return str(valor)


def construir_pdf(salida, titulo, area, resumen, columnas, filas):
    doc = SimpleDocTemplate(salida, pagesize=landscape(letter), topMargin=80, bottomMargin=44,
                            leftMargin=36, rightMargin=36, title=titulo, author="ConstruTrans")
    logo = finders.find("img/Logo1.jpeg")

    def marco(canvas, documento):
        ancho, alto = documento.pagesize
        canvas.saveState()
        if logo:
            canvas.drawImage(logo, 36, alto - 62, width=64, height=42, preserveAspectRatio=True, mask="auto")
        inicio = 112 if logo else 36
        canvas.setFont("Helvetica-Bold", 15)
        canvas.setFillColor(NAVY)
        canvas.drawString(inicio, alto - 37, "ConstruTrans")
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 9)
        canvas.drawString(inicio, alto - 51, area)
        canvas.drawRightString(ancho - 36, alto - 45, "CENTRO DE REPORTES")
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(1.6)
        canvas.line(36, alto - 68, ancho - 36, alto - 68)
        canvas.setLineWidth(.5)
        canvas.setStrokeColor(LINE)
        canvas.line(36, 32, ancho - 36, 32)
        canvas.drawString(36, 19, titulo)
        canvas.drawRightString(ancho - 36, 19, f"Página {documento.page}")
        canvas.restoreState()

    cuerpo = ParagraphStyle("Cuerpo", fontName="Helvetica", fontSize=9, leading=12, textColor=NAVY)
    etiqueta = ParagraphStyle("Etiqueta", parent=cuerpo, fontSize=8, leading=10, textColor=MUTED)
    valor = ParagraphStyle("Valor", parent=cuerpo, fontName="Helvetica-Bold", fontSize=11, leading=14)
    importe = ParagraphStyle("Importe", parent=cuerpo, alignment=TA_RIGHT)
    encabezado = ParagraphStyle("Columna", parent=cuerpo, fontName="Helvetica-Bold", textColor=colors.white)
    titulo_estilo = ParagraphStyle("Título", parent=valor, fontSize=23, leading=27, spaceAfter=12)
    seccion = ParagraphStyle("Sección", parent=valor, spaceBefore=12, spaceAfter=7)

    def par(texto, estilo=cuerpo):
        return Paragraph(escape(str(texto)).replace("\n", "<br/>"), estilo)

    datos = dict(resumen)
    ancho = doc.width - 12
    contenido = [par(titulo, titulo_estilo)]
    ficha = Table([
        [[par(clave, etiqueta), par(datos[clave], valor)] for clave in ("Período", "Generado", "Registros")],
        [[par("Filtros aplicados", etiqueta), par(datos["Filtros"])], "", ""],
    ], colWidths=[ancho / 3] * 3, style=[
        ("SPAN", (0, 1), (2, 1)), ("BACKGROUND", (0, 0), (-1, -1), PALE),
        ("LINEABOVE", (0, 1), (-1, 1), .5, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ])
    contenido.append(ficha)

    indicadores = resumen[6:]
    if indicadores:
        contenido.append(par("Indicadores", seccion))
        for inicio in range(0, len(indicadores), 4):
            bloque = indicadores[inicio:inicio + 4]
            tarjetas = [[par(nombre, etiqueta), par(_valor_pdf(cifra, nombre), valor)] for nombre, cifra in bloque]
            tarjetas.extend([""] * (4 - len(tarjetas)))
            contenido.append(Table([tarjetas], colWidths=[ancho / 4] * 4, style=[
                ("BACKGROUND", (0, 0), (len(bloque) - 1, 0), PALE),
                ("LINEABOVE", (0, 0), (len(bloque) - 1, 0), 1, GOLD),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            contenido.append(Spacer(1, 4))

    contenido.append(par("Detalle del reporte", seccion))
    if not datos["Registros"]:
        contenido.append(par("No hay registros para los filtros seleccionados."))
    else:
        etiquetas = [nombre for _, nombre in columnas]
        pesos = [3 if campo == "descripcion" else 1.25 if len(nombre) > 14 else
                 .7 if nombre in {"ID", "Pago", "Pedido", "Compra"} else 1 for campo, nombre in columnas]
        tabla = LongTable([[par(nombre, encabezado) for nombre in etiquetas]] + [
            [par(_valor_pdf(celda, nombre), importe if "COP" in nombre else cuerpo)
             for celda, nombre in zip(fila, etiquetas, strict=True)]
            for fila in filas
        ], colWidths=[ancho * peso / sum(pesos) for peso in pesos], repeatRows=1, splitInRow=1)
        tabla.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("LINEBELOW", (0, 0), (-1, 0), 1, GOLD),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, PALE]),
            ("LINEBELOW", (0, -1), (-1, -1), .5, LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        contenido.append(tabla)
    doc.build(contenido, onFirstPage=marco, onLaterPages=marco)
