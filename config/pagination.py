from django.core.paginator import Paginator
from django.http import HttpResponse
from django.template.loader import render_to_string


def es_peticion_ajax(request) -> bool:
    """Detecta peticiones AJAX estándar sin depender de mayúsculas en el header."""
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("x-requested-with") == "XMLHttpRequest"
    )


def paginar_queryset(request, queryset, per_page: int = 15, param: str = "page"):
    """
    Pagina un QuerySet o lista en servidor para cargar solo la página visible.
    Adjunta `page_range_compact` y `page_param` al objeto Page para la plantilla.
    """
    try:
        per_page = max(1, min(int(request.GET.get("per_page") or per_page), 100))
    except (TypeError, ValueError):
        per_page = max(1, per_page)

    paginator = Paginator(queryset, per_page)
    page_number = request.GET.get(param) or 1
    page_obj = paginator.get_page(page_number)
    page_obj.page_param = param
    try:
        page_obj.page_range_compact = list(
            paginator.get_elided_page_range(number=page_obj.number, on_each_side=1, on_ends=1)
        )
    except Exception:
        page_obj.page_range_compact = list(paginator.page_range)
    return page_obj


def render_tabla_ajax(
    request,
    body_template: str,
    context: dict,
    *,
    tbody_id: str,
    page_obj,
    page_param: str = "page",
) -> HttpResponse:
    """
    Renderiza únicamente las filas `<tr>` de la página solicitada junto con un
    `<template data-ajax-pagination-sync>` que `filters-ajax.js` extrae para
    sincronizar la barra de paginación sin recargar la página completa.
    """
    rows_html = render_to_string(body_template, context, request=request)
    pag_html = render_to_string(
        "partials/ajax_pagination.html",
        {
            "page_obj": page_obj,
            "tbody_id": tbody_id,
            "page_param": page_param,
        },
        request=request,
    )
    payload = (
        f"{rows_html}\n"
        f'<template data-ajax-pagination-sync="{tbody_id}">{pag_html}</template>'
    )
    return HttpResponse(payload)
