from io import BytesIO
from xml.etree import ElementTree as ET

from django.core.paginator import Paginator
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from apps.usuarios.views import admin_required
from config.utils import registrar_actividad

from .centro import AREAS, REPORTES, celdas, preparar
from .centro_pdf import construir_pdf
from .excel import construir_excel

NAVEGACION = {
    "clientes": ("Clientes", "Identificación, contacto y estado.", "people", "clientes-centro"),
    "conductores": ("Conductores", "Disponibilidad y vehículos asignados.", "person-vcard", "conductores"),
    "inventario": ("Materiales e inventario", "Existencias, categorías y precios vigentes.", "box-seam", "existencias"),
    "comercial": ("Ventas", "Facturas, clientes y materiales vendidos.", "graph-up-arrow", "facturacion"),
    "logistica": ("Pedidos y logística", "Pedidos, entregas y asignaciones.", "truck", "ordenes"),
    "compras": ("Compras y proveedores", "Adquisiciones, proveedores y costos.", "bag-check", "adquisiciones"),
    "finanzas": ("Pagos", "Cobros de pedidos y facturas.", "wallet2", "pagos"),
    "auditoria": ("Auditoría", "Actividad del sistema y cambios de pedidos.", "shield-check", "actividad"),
}

INDICADORES_PRINCIPALES = {
    "facturacion": ("Valor vendido (COP)", "Ventas vigentes", "Clientes atendidos"),
    "existencias": ("Materiales", "Críticos", "Agotados"),
    "pagos-pedido": ("Importe recibido (COP)", "Pendientes de verificación", "Rechazados"),
    "pagos-factura": ("Importe recibido (COP)", "Pendientes de verificación", "Rechazados"),
}


def metadatos(reporte, form):
    datos = form.cleaned_data
    desde, hasta = datos.get("desde"), datos.get("hasta")
    if not reporte.fecha:
        periodo = "Inventario vigente" if reporte.modelo._meta.app_label == "catalogo" else "Asignaciones vigentes"
    elif desde and hasta:
        periodo = f"{desde:%d/%m/%Y} al {hasta:%d/%m/%Y}"
    elif desde:
        periodo = f"Desde {desde:%d/%m/%Y}"
    elif hasta:
        periodo = f"Hasta {hasta:%d/%m/%Y}"
    else:
        periodo = "Historial completo"
    filtros = []
    for clave in (*reporte.filtros, "agrupar"):
        if valor := datos.get(clave):
            campo = form.fields[clave]
            etiqueta = dict(getattr(campo, "choices", ())).get(valor, valor)
            filtros.append(f"{campo.label}: {etiqueta}")
    return periodo, ", ".join(filtros) or "Sin filtros específicos"


@admin_required
def centro_reportes(request):
    area = request.GET.get("area") or ("logistica" if request.GET else "")
    categorias = [(clave, *datos[:3]) for clave, datos in NAVEGACION.items()]
    if not area:
        return render(request, "reportes/centro.html", {"categorias": categorias})
    if area not in AREAS:
        raise Http404("Área no disponible.")
    opciones = {clave: reporte for clave, reporte in REPORTES.items() if reporte.area == area}
    tipo = request.GET.get("reporte") or NAVEGACION[area][3]
    filtros = request.GET.copy()
    for clave in ("area", "reporte", "page"):
        filtros.pop(clave, None)
    periodo_general = filtros.copy()
    for clave in tuple(periodo_general):
        if clave not in {"periodo", "desde", "hasta"}:
            periodo_general.pop(clave)
    titulo = NAVEGACION[area][0]
    contexto = dict(area=area, titulo_area=titulo, periodo_general=periodo_general.urlencode())
    if tipo not in opciones:
        raise Http404("Reporte no disponible en esta área.")
    reporte, form, resultado = preparar(tipo, request.GET)
    contexto.update(tipo=tipo, reporte=reporte, form=form,
                    filtros=filtros.urlencode(), titulo_vista=reporte.titulo)
    if resultado is not None:
        qs, columnas, indicadores, grafico = resultado
        origen_consulta = qs.db
        qs = qs.using(origen_consulta)
        pagina = Paginator(qs, 25).get_page(request.GET.get("page"))
        orden = INDICADORES_PRINCIPALES.get(tipo, tuple(indicadores))
        if tipo == "ordenes":
            orden = (next(iter(indicadores)), "Pendientes", "Entregados")
            if filtros.get("estado"):
                orden = orden[:1]
        destacados = {clave: indicadores[clave] for clave in orden[:3] if clave in indicadores}
        individuales = tipo in {"clientes-centro", "conductores"}
        celdas_pagina = celdas(pagina.object_list, columnas, tipo)
        if individuales:
            ids = pagina.object_list.values_list("pk", flat=True)
            filas = zip(celdas_pagina, ids, strict=True)
        else:
            filas = ((fila, None) for fila in celdas_pagina)
        filas_visual = (
            (zip(columnas, fila, strict=True), usuario_id, fila[1] if individuales else "")
            for fila, usuario_id in filas
        )
        contexto.update(columnas=columnas, indicadores=indicadores, grafico=grafico,
                        destacados=destacados, secundarios={k: v for k, v in indicadores.items() if k not in destacados},
                        pagina=pagina, filas=filas_visual, individuales=individuales,
                        origen_individual="remota" if origen_consulta == "remota" else "default",
                        periodo=metadatos(reporte, form)[0])
        if tipo.startswith("pagos"):
            contexto["columna_estado_pago"] = next(
                (indice for indice, (campo, _) in enumerate(columnas) if campo == "estado"), -1
            )
    plantilla = (
        "reportes/_centro_fragmento.html"
        if request.headers.get("X-Reportes-Fragmento") == "resultados"
        else "reportes/centro.html"
    )
    response = render(request, plantilla, contexto, status=400 if resultado is None else 200)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@admin_required
def exportar_centro(request, tipo, formato):
    if formato not in {"pdf", "excel", "xml"}:
        raise Http404("Formato no disponible.")
    reporte, form, resultado = preparar(tipo, request.GET)
    if resultado is None:
        return HttpResponse(form.errors.as_text(), status=400, content_type="text/plain")
    qs, columnas, indicadores, _ = resultado
    periodo, filtros = metadatos(reporte, form)
    generado = timezone.localtime()
    resumen = [
        ("Empresa", "ConstruTrans"), ("Reporte", reporte.titulo),
        ("Generado", generado.strftime("%d/%m/%Y %H:%M")), ("Período", periodo),
        ("Filtros", filtros), ("Registros", qs.count()), *indicadores.items(),
    ]
    encabezados = [label for _, label in columnas]
    filas = celdas(qs, columnas, tipo)
    salida = BytesIO()
    if formato == "excel":
        construir_excel(reporte.titulo, resumen[2:], encabezados, filas).save(salida)
        extension = "xlsx"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif formato == "xml":
        raiz = ET.Element("reporte", tipo=tipo)
        meta = ET.SubElement(raiz, "resumen")
        for etiqueta, valor in resumen:
            ET.SubElement(meta, "indicador", nombre=etiqueta).text = str(valor if valor is not None else "")
        registros = ET.SubElement(raiz, "registros")
        for fila in filas:
            registro = ET.SubElement(registros, "registro")
            for (campo, etiqueta), valor in zip(columnas, fila, strict=True):
                ET.SubElement(registro, "campo", clave=campo, nombre=etiqueta).text = str(valor)
        ET.ElementTree(raiz).write(salida, encoding="utf-8", xml_declaration=True)
        extension, mime = "xml", "application/xml"
    else:
        construir_pdf(salida, reporte.titulo, AREAS[reporte.area], resumen, columnas, filas)
        extension, mime = "pdf", "application/pdf"
    registrar_actividad(request, "otro", "reportes", None, f"{reporte.titulo} exportado a {formato.upper()}")
    response = HttpResponse(salida.getvalue(), content_type=mime)
    response["Content-Disposition"] = f'attachment; filename="reporte_{tipo}_{generado:%Y%m%d}.{extension}"'
    return response
