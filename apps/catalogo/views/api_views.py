from html import escape

from django.conf import settings
from django.db import InterfaceError, OperationalError, router
from django.db.models import F
from django.db.models.functions import Coalesce
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.urls import reverse

from apps.catalogo.forms import FiltrosMaterialForm
from apps.catalogo.models import MaterialConstruccion as Material
from apps.usuarios.templatetags.currency_tags import currency
from apps.usuarios.views import admin_required
from config.datatables import apply_search, build_dt_response, get_dt_params
from config.db_preference import PREF_LOCAL, get_db_preference


def acciones_material(material, csrf_token):
    nombre_seguro = escape(material.nombre)
    return f'''
        <div class="d-flex justify-content-center gap-2">
            <a href="{reverse("catalogo:editar_material", args=[material.id])}" class="btn-action" title="Editar">
                <i class="bi bi-pencil"></i>
            </a>
            <form method="post" action="{reverse("catalogo:cambiar_estado_material", args=[material.id])}" class="d-inline" data-estado-material>
                <input type="hidden" name="csrfmiddlewaretoken" value="{csrf_token}">
                <input type="hidden" name="estado" value="{"inactivo" if material.activo else "activo"}">
                <button type="submit" class="btn-action {"btn-action--success" if material.activo else "btn-action--danger"}"
                        title="{"Inhabilitar" if material.activo else "Habilitar"} material"
                        aria-label="{"Inhabilitar" if material.activo else "Habilitar"} {nombre_seguro}">
                    <i class="bi {"bi-check-circle-fill" if material.activo else "bi-x-circle-fill"}"></i>
                </button>
            </form>
        </div>
    '''


@admin_required
def api_materiales(request):
    materiales = Material.objects.filter(stock_info__cantidad_actual__gt=0).select_related(
        "stock_info"
    )
    data = []
    for m in materiales:
        data.append(
            {
                "id": m.pk,
                "nombre": m.nombre,
                "precio": float(getattr(m, "precio_referencia", 0)),
                "stock": m.stock_info.cantidad_actual if hasattr(m, "stock_info") else 0,
                "tipo": getattr(m, "tipo", ""),
            }
        )
    return JsonResponse(data, safe=False)


@admin_required
def api_materiales_listado(request):
    using = request.GET.get("base") or router.db_for_read(Material)
    if (
        using not in {"default", "local", "remota"}
        or using not in settings.DATABASES
        or (using == "remota" and (settings.OFFLINE_MODE or get_db_preference() == PREF_LOCAL))
    ):
        return JsonResponse(
            {"error": "El origen del catálogo cambió. Recarga la página para actualizarlo."},
            status=409,
        )

    try:
        return _materiales_listado(request, using)
    except (InterfaceError, OperationalError):
        return JsonResponse(
            {"error": "La base de datos del catálogo no responde. Intenta de nuevo o recarga la página."},
            status=503,
        )


def _materiales_listado(request, using):
    params = get_dt_params(request)
    tipo = request.GET.get("tipo", "").strip()
    material_query = request.GET.get("material", "").strip()
    id_query = request.GET.get("id", "").strip()
    filtros = FiltrosMaterialForm(request.GET)
    if not filtros.is_valid():
        error = next(iter(filtros.errors.values()))[0]
        return JsonResponse({"error": error}, status=400)
    marca = filtros.cleaned_data["marca"]
    estado = filtros.cleaned_data["estado"]
    stock = filtros.cleaned_data["stock"]
    precio_min = filtros.cleaned_data["precio_min"]
    precio_max = filtros.cleaned_data["precio_max"]

    qs = Material.objects.using(using).select_related("stock_info", "catalogo", "marca", "unidad_medida")
    total = qs.count()

    has_filter = (
        bool(params["search"] or tipo or material_query or id_query or marca or estado or stock)
        or precio_min is not None
        or precio_max is not None
    )
    if params["search"]:
        qs = apply_search(qs, params["search"], ["nombre", "descripcion"])

    if tipo:
        qs = qs.filter(catalogo__codigo_catalogo=tipo)
    if material_query:
        qs = qs.filter(nombre__icontains=material_query)
    if marca:
        qs = qs.filter(marca__nombre__icontains=marca)
    if id_query:
        qs = qs.filter(pk=int(id_query)) if id_query.isascii() and id_query.isdecimal() and len(id_query) <= 10 else qs.none()

    if estado:
        qs = qs.filter(estado=estado)
    if precio_min is not None:
        qs = qs.filter(precio_referencia__gte=precio_min)
    if precio_max is not None:
        qs = qs.filter(precio_referencia__lte=precio_max)
    if stock:
        qs = qs.alias(
            existencias=Coalesce("stock_info__cantidad_actual", "stock"),
            umbral_stock=Coalesce("stock_info__stock_minimo", 0),
        )
        if stock == "agotado":
            qs = qs.filter(existencias=0)
        elif stock == "bajo":
            qs = qs.filter(existencias__gt=0, existencias__lte=F("umbral_stock"))
        else:
            qs = qs.filter(existencias__gt=F("umbral_stock"))

    filtrados = qs.count() if has_filter else total
    materiales = qs.order_by("nombre", "pk")[params["start"] : params["start"] + params["length"]]
    csrf_token = get_token(request)

    data = []
    for material in materiales:
        nombre_seguro = escape(material.nombre)
        stock_actual = (
            material.stock_info.cantidad_actual
            if hasattr(material, "stock_info")
            else material.stock
        )
        stock_minimo = material.stock_info.stock_minimo if hasattr(material, "stock_info") else 0
        data.append(
            {
                "id": material.id,
                "material": nombre_seguro,
                "marca": material.marca.nombre if material.marca else "-",
                "tipo": material.tipo or "-",
                "unidad": getattr(material.unidad_medida, "abreviatura", "-"),
                "precio": currency(material.precio_referencia),
                "stock": stock_actual,
                "stock_minimo": stock_minimo,
                "estado": material.estado,
                "activo": material.activo,
                "acciones": acciones_material(material, csrf_token),
            }
        )

    return build_dt_response(params["draw"], total, filtrados, data)
