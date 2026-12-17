from datetime import datetime
from decimal import Decimal
from textwrap import wrap

from django.conf import settings
from django.contrib.staticfiles import finders
from openpyxl import Workbook
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

NAVY = "172B49"
TEXT = "172033"
MUTED = "475569"
PALE = "EEF3F9"
GOLD = "F59E0B"


def _valor(celda, valor, etiqueta=""):
    celda.value = valor
    if isinstance(valor, str):
        celda.data_type = "s"
    elif isinstance(valor, datetime):
        celda.number_format = "dd/mm/yyyy hh:mm"
    elif isinstance(valor, (Decimal, int, float)) and "COP" in etiqueta:
        celda.number_format = '"$"#,##0.00'


def _estilo(celda, *, negrita=False, fondo=None, color=TEXT, tamano=11, sangria=1):
    celda.font = Font(name="Calibri", size=tamano, bold=negrita, color=color)
    celda.alignment = Alignment(vertical="center", wrap_text=True, indent=sangria)
    if fondo:
        celda.fill = PatternFill("solid", fgColor=fondo)


def _lineas(valor, ancho):
    if not isinstance(valor, str):
        return 1
    return sum(max(1, len(wrap(parrafo, width=max(8, ancho - 4)))) for parrafo in valor.split("\n"))


def construir_excel(titulo, resumen, encabezados=(), filas=(), *, seccion="Detalle del reporte"):
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Reporte"
    hoja.sheet_view.showGridLines = False
    hoja.sheet_properties.tabColor = GOLD
    logo = finders.find("img/Logo1.jpeg") or settings.BASE_DIR / "static" / "img" / "Logo1.jpeg"
    imagen = Image(logo)
    escala = min(68 / imagen.width, 52 / imagen.height)
    imagen.width *= escala
    imagen.height *= escala
    hoja.add_image(imagen, "A2")

    cantidad = max(2, len(encabezados))
    anchos = [max(17, min(34, len(etiqueta) + 5)) for etiqueta in encabezados] or [42, 65]
    for indice, etiqueta in enumerate(encabezados):
        nombre = etiqueta.lower()
        if "correo" in nombre:
            anchos[indice] = 40
        elif any(palabra in nombre for palabra in ("materiales", "destino", "motivo", "conductores", "detalle")):
            anchos[indice] = 44
        elif nombre in {"nombre", "apellidos", "cliente", "proveedor", "conductor"}:
            anchos[indice] = 25
    if cantidad == 2:
        anchos[1] = max(anchos[1], 42)
    for col, ancho in enumerate(anchos, 1):
        hoja.column_dimensions[get_column_letter(col)].width = ancho

    for fila, texto, tamano in ((2, titulo, 19), (3, "ConstruTrans", 11)):
        if cantidad > 2:
            hoja.merge_cells(start_row=fila, start_column=2, end_row=fila, end_column=cantidad)
        celda = hoja.cell(fila, 2)
        _valor(celda, texto)
        _estilo(celda, negrita=True, color=NAVY, tamano=tamano, sangria=0)
        hoja.row_dimensions[fila].height = (
            max(29, 23 * _lineas(texto, int(sum(anchos[1:]) * .7))) if fila == 2 else 20
        )
    for celda in hoja[4][:cantidad]:
        celda.border = Border(bottom=Side(style="medium", color=GOLD))
    hoja.row_dimensions[4].height = 6

    etiquetas = 2 if cantidad >= 4 else 1
    fila = 6
    for nombre, valor in resumen:
        fondo = PALE if fila % 2 == 0 else "FFFFFF"
        if etiquetas > 1:
            hoja.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=etiquetas)
        if etiquetas + 1 < cantidad:
            hoja.merge_cells(start_row=fila, start_column=etiquetas + 1, end_row=fila, end_column=cantidad)
        for col, dato in ((1, nombre), (etiquetas + 1, valor)):
            celda = hoja.cell(fila, col)
            _valor(celda, dato, nombre)
            _estilo(celda, negrita=col == 1, fondo=fondo, color=MUTED if col == 1 else TEXT)
        for col in range(1, cantidad + 1):
            hoja.cell(fila, col).fill = PatternFill("solid", fgColor=fondo)
        lineas = max(_lineas(nombre, sum(anchos[:etiquetas])), _lineas(valor, sum(anchos[etiquetas:])))
        hoja.row_dimensions[fila].height = min(405, 6 + 15 * lineas)
        fila += 1

    if encabezados:
        fila += 1
        hoja.merge_cells(start_row=fila, start_column=1, end_row=fila, end_column=cantidad)
        _valor(hoja.cell(fila, 1), seccion)
        _estilo(hoja.cell(fila, 1), negrita=True, color=NAVY, tamano=13, sangria=0)
        fila += 1
        cabecera = fila
        for col, etiqueta in enumerate(encabezados, 1):
            celda = hoja.cell(cabecera, col, etiqueta)
            _estilo(celda, negrita=True, fondo=NAVY, color="FFFFFF")
            celda.border = Border(bottom=Side(style="medium", color=GOLD))
        hoja.row_dimensions[cabecera].height = min(405, 8 + 15 * max(
            _lineas(etiqueta, ancho) for etiqueta, ancho in zip(encabezados, anchos, strict=True)
        ))
        for fila, valores in enumerate(filas, cabecera + 1):
            fondo = PALE if (fila - cabecera) % 2 == 0 else "FFFFFF"
            altura = 1
            for col, valor in enumerate(valores, 1):
                celda = hoja.cell(fila, col)
                _valor(celda, valor, encabezados[col - 1])
                _estilo(celda, fondo=fondo)
                altura = max(altura, _lineas(valor, anchos[col - 1]))
            hoja.row_dimensions[fila].height = min(405, 6 + 15 * altura)
        if fila == cabecera:
            hoja.cell(cabecera + 1, 1, "No hay registros.")
        hoja.print_title_rows = f"{cabecera}:{cabecera}"

    hoja.freeze_panes = "A5"
    hoja.print_area = f"A1:{get_column_letter(cantidad)}{hoja.max_row}"
    hoja.sheet_properties.pageSetUpPr.fitToPage = True
    hoja.page_setup.orientation = "landscape" if cantidad > 4 else "portrait"
    hoja.page_setup.fitToWidth = 1
    hoja.page_setup.fitToHeight = 0
    return libro
