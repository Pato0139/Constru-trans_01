from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, router, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.catalogo.forms import FiltrosMaterialForm, MaterialForm, NuevoMaterialForm
from apps.catalogo.models import Catalogo, Stock
from apps.catalogo.models import MaterialConstruccion as Material
from apps.catalogo.services.kardex import calcular_nivel_alerta_stock
from apps.compras.models import ProveedorMaterial
from apps.usuarios.views import admin_required
from config.utils import registrar_actividad

from .api_views import acciones_material


@admin_required
def materiales_lista(request):
    material = request.GET.get("material", "").strip()
    tipo = request.GET.get("tipo", "").strip()
    material_id = request.GET.get("id", "").strip()

    usar_base = router.db_for_read(Material)
    tipos = Catalogo.objects.using(usar_base).order_by("nombre_empresa")
    tipos_unicos = []
    vistos = set()
    for tipo_item in tipos:
        clave = (tipo_item.nombre_empresa or "").strip().lower()
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        tipos_unicos.append(tipo_item)

    materiales = Material.objects.using(usar_base)
    total = materiales.count()

    filtros_producto = FiltrosMaterialForm(request.GET)
    filter_fields = [
        {
            "name": "material",
            "type": "text",
            "label": "Producto",
            "placeholder": "Buscar producto",
            "value": material,
            "suggestion_id": "catalogo-sugerencias-producto",
            "suggestions": materiales.exclude(nombre="").order_by("nombre").values_list("nombre", flat=True).distinct(),
        },
        {
            "name": "marca",
            "type": "text",
            "label": "Marca",
            "placeholder": "Buscar marca",
            "value": filtros_producto["marca"].value(),
            "suggestion_id": "catalogo-sugerencias-marca",
            "suggestions": materiales.filter(marca__isnull=False).exclude(marca__nombre="").order_by("marca__nombre").values_list("marca__nombre", flat=True).distinct(),
        },
        {
            "name": "tipo",
            "type": "select",
            "label": "Categoría",
            "placeholder": "Todas las categorías",
            "value": tipo,
            "options": [
                {
                    "value": t.codigo_catalogo,
                    "label": t.nombre_empresa,
                    "selected": t.codigo_catalogo == tipo,
                }
                for t in tipos_unicos
            ],
        },
    ]

    for nombre, label in (("precio_min", "Precio mínimo"), ("precio_max", "Precio máximo")):
        filter_fields.append({
            "name": nombre,
            "type": "number",
            "min": "0",
            "step": "0.01",
            "max": "9999999999.99",
            "label": label,
            "placeholder": label,
            "value": filtros_producto[nombre].value(),
        })
    for nombre, etiqueta, placeholder in (
        ("stock", "Stock", "Cualquier stock"),
        ("estado", "Estado", "Todos los estados"),
    ):
        filter_fields.append({
            "name": nombre,
            "type": "select",
            "placeholder": placeholder,
            "label": etiqueta,
            "options": [
                {"value": value, "label": label, "selected": value == filtros_producto[nombre].value()}
                for value, label in filtros_producto.fields[nombre].choices
            ],
        })

    context = {
        "material": material,
        "material_id": material_id,
        "catalogo_base": usar_base,
        "tipo_actual": tipo,
        "tipos": tipos_unicos,
        "total": total,
        "filter_fields": filter_fields,
    }

    return render(request, "catalogo/lista.html", context)


@admin_required
def crear_material(request):
    using = router.db_for_write(Material)
    proveedor_origen = request.GET.get("proveedor")
    advertir_similitud = False
    if request.method == "POST":
        form = NuevoMaterialForm(request.POST, using=using, proveedor_origen=proveedor_origen)
        if form.is_valid():
            advertir_similitud = bool(form.similitudes) and request.POST.get("confirmar_similitud") != "1"
            if not advertir_similitud:
                try:
                    with transaction.atomic(using=using):
                        material = form.save()
                        ProveedorMaterial.objects.using(using).create(
                            proveedor=form.cleaned_data["proveedor"],
                            material=material,
                            precio_actual=form.cleaned_data["costo_compra"],
                        )
                    registrar_actividad(
                        request,
                        "crear",
                        "catalogo",
                        material.pk,
                        f"Material creado: {material.nombre}",
                    )

                    success_msg = "Material creado correctamente."
                    if using == "local":
                        success_msg = "Material guardado en la base local."
                    url_producto = reverse("catalogo:materiales_lista") + "?" + urlencode({"id": material.pk})
                    next_url = request.GET.get("next", "")
                    if url_has_allowed_host_and_scheme(
                        next_url,
                        allowed_hosts={request.get_host()},
                        require_https=request.is_secure(),
                    ):
                        url_producto = next_url
                    if request.headers.get("x-requested-with") == "XMLHttpRequest":
                        return JsonResponse({"status": "success", "message": success_msg, "redirect_url": url_producto})
                    messages.success(request, success_msg)
                    return redirect(url_producto)
                except IntegrityError:
                    error_msg = "Ya existe un material con ese nombre y las características seleccionadas."
                    form.add_error("nombre", error_msg)
                    if request.headers.get("x-requested-with") == "XMLHttpRequest":
                        return JsonResponse({"status": "error", "message": error_msg}, status=400)
                except Exception as e:
                    error_msg = f"Error al crear material: {e}"
                    if request.headers.get("x-requested-with") == "XMLHttpRequest":
                        return JsonResponse({"status": "error", "message": error_msg}, status=500)
                    messages.error(request, error_msg)
    else:
        form = NuevoMaterialForm(using=using, proveedor_origen=proveedor_origen)
    context = {"form": form, "action": "crear", "advertir_similitud": advertir_similitud}

    return render(request, "catalogo/form.html", context)


@admin_required
def editar_material(request, id):
    material = get_object_or_404(Material, pk=id)
    advertir_similitud = False
    if request.method == "POST":
        form = MaterialForm(request.POST, instance=material)
        if form.is_valid():
            advertir_similitud = bool(form.similitudes) and request.POST.get("confirmar_similitud") != "1"
            if not advertir_similitud:
                try:
                    form.save()
                except IntegrityError:
                    form.add_error("nombre", "Ya existe un material con ese nombre y las características seleccionadas.")
                else:
                    registrar_actividad(
                        request, "editar", "catalogo", material.pk, f"Material editado: {material.nombre}"
                    )
                    messages.success(request, "Material actualizado correctamente.")
                    return redirect("catalogo:materiales_lista")
    else:
        form = MaterialForm(instance=material)
    context = {"form": form, "action": "editar", "advertir_similitud": advertir_similitud}

    return render(request, "catalogo/form.html", context)


@admin_required
@require_POST
def eliminar_material(request, id):
    material = get_object_or_404(Material, pk=id)
    nombre = material.nombre
    material.activo = False
    material.estado = "inactivo"
    material.save(update_fields=["activo", "estado"])
    registrar_actividad(request, "desactivar", "catalogo", id, f"Material inhabilitado: {nombre}")
    messages.success(request, f"Material {nombre} inhabilitado correctamente.")
    return redirect("catalogo:materiales_lista")


@admin_required
def cambiar_estado_material(request, id):
    if request.method != "POST":
        messages.error(request, "La actualización del estado requiere una solicitud POST.")
        return redirect("catalogo:materiales_lista")

    using = router.db_for_write(Material)
    destino = request.POST.get("estado")
    if destino is not None and destino not in {"activo", "inactivo"}:
        return JsonResponse({"error": "Estado de producto inválido."}, status=400)
    origen = request.POST.get("base", using)
    misma_sqlite = (
        {origen, using} == {"default", "local"}
        and all(
            settings.DATABASES.get(alias, {}).get("ENGINE") == "django.db.backends.sqlite3"
            for alias in (origen, using)
        )
        and settings.DATABASES[origen]["NAME"] == settings.DATABASES[using]["NAME"]
    )
    desde_espejo = (
        origen == "local" and using == "remota" and destino is not None
        and "local" in settings.DATABASES
        and getattr(settings, "LECTURA_RAPIDA_ESPEJO_LOCAL", True)
        and not getattr(settings, "AISLAR_BD_LOCAL", False)
    )
    if origen != using and not (misma_sqlite or desde_espejo):
        return JsonResponse({"error": "Cambió la base de datos. Recarga el catálogo."}, status=409)
    material = get_object_or_404(Material.objects.using(using), pk=id)
    if desde_espejo:
        identidad = ("nombre_normalizado", "catalogo_id", "marca_id", "unidad_medida_id")
        coincide = Material.objects.using("local").filter(
            pk=material.pk, sincronizado=True,
            **{campo: getattr(material, campo) for campo in identidad},
        ).exists()
        if not coincide:
            return JsonResponse({
                "error": "Este material todavía no coincide con el catálogo de la nube. Recarga el catálogo e inténtalo de nuevo.",
            }, status=409)
    material.activo = destino == "activo" if destino else not material.activo
    material.estado = "activo" if material.activo else "inactivo"
    material.save(using=using, update_fields=["activo", "estado"])
    estado = "habilitado" if material.activo else "inhabilitado"
    registrar_actividad(
        request, "actualizar", "catalogo", material.pk, f"Material {estado}: {material.nombre}"
    )
    if request.headers.get("x-requested-with") == "XMLHttpRequest" and destino:
        return JsonResponse({
            "activo": material.activo, "estado": material.estado,
            "acciones": acciones_material(material, get_token(request)),
        })
    messages.success(request, f"Material {material.nombre} {estado} correctamente.")
    return redirect("catalogo:materiales_lista")


@admin_required
def stock_lista(request):
    from django.db.models import F

    material = request.GET.get("material", "")
    ubicacion = request.GET.get("ubicacion", "")
    stock_actual = request.GET.get("stock_actual", "")
    estado = request.GET.get("estado", "").strip()
    q = request.GET.get("q", "")

    stocks = Stock.objects.all().select_related(
        "material", "material__unidad_medida", "material__marca", "material__catalogo"
    )

    if material:
        stocks = stocks.filter(material__nombre__icontains=material)
    if ubicacion:
        stocks = stocks.filter(ubicacion__icontains=ubicacion)
    if stock_actual and stock_actual.isdigit():
        stocks = stocks.filter(cantidad_actual=int(stock_actual))
    if estado == "disponible":
        stocks = stocks.filter(cantidad_actual__gt=F("stock_minimo"))
    elif estado == "bajo":
        stocks = stocks.filter(cantidad_actual__gt=0, cantidad_actual__lte=F("stock_minimo"))
    elif estado == "agotado":
        stocks = stocks.filter(cantidad_actual__lte=0)
    if q:
        stocks = stocks.filter(Q(material__nombre__icontains=q) | Q(ubicacion__icontains=q))

    filter_fields = [
        {"type": "text", "name": "material", "label": "Material", "placeholder": "Material", "value": material},
        {"type": "text", "name": "ubicacion", "label": "Ubicación", "placeholder": "Ubicación", "value": ubicacion},
        {
            "type": "text",
            "name": "stock_actual",
            "label": "Cantidad",
            "placeholder": "Stock exacto",
            "value": stock_actual,
        },
        {
            "type": "select",
            "name": "estado",
            "label": "Estado",
            "placeholder": "Estado (Todos)",
            "value": estado,
            "options": [
                {"value": "disponible", "label": "Disponible", "selected": estado == "disponible"},
                {"value": "bajo", "label": "Stock bajo", "selected": estado == "bajo"},
                {"value": "agotado", "label": "Agotado", "selected": estado == "agotado"},
            ],
        },
    ]

    stocks = list(stocks.order_by("material__nombre"))
    for item in stocks:
        item.nivel_alerta = calcular_nivel_alerta_stock(
            item.cantidad_actual, item.stock_minimo
        )
        item.diferencia_stock_minimo = max(0, item.stock_minimo - item.cantidad_actual)
        item.unidad_label = (
            item.material.unidad_medida.abreviatura
            or item.material.unidad_medida.nombre
            or "unidades"
        )

    conteo_alertas = list(
        Stock.objects.values_list("cantidad_actual", "stock_minimo")
    )
    total_stock_critico = sum(
        calcular_nivel_alerta_stock(actual, minimo) == "critico"
        for actual, minimo in conteo_alertas
    )
    total_stock_bajo = sum(
        calcular_nivel_alerta_stock(actual, minimo) == "bajo"
        for actual, minimo in conteo_alertas
    )

    context = {
        "stocks": stocks,
        "total_stock_critico": total_stock_critico,
        "total_stock_bajo": total_stock_bajo,
        "total_stock_alerta": total_stock_critico + total_stock_bajo,
        "material": material,
        "ubicacion": ubicacion,
        "stock_actual": stock_actual,
        "q": q,
        "filter_fields": filter_fields,
    }

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return render(request, "catalogo/_stock_body.html", context)

    return render(request, "catalogo/stock.html", context)


@admin_required
def editar_stock(request, id):
    stock = get_object_or_404(Stock, material_id=id)
    if request.method == "POST":
        ubicacion = request.POST.get("ubicacion", "").strip()
        try:
            cantidad = int(request.POST.get("cantidad", ""))
            stock_minimo = int(request.POST.get("stock_minimo", ""))
        except (ValueError, TypeError):
            messages.error(request, "El stock actual y su mínimo deben ser números enteros válidos.")
            return redirect("catalogo:stock_lista")
        if not 0 <= cantidad <= 100000 or stock_minimo < 0 or len(ubicacion) > 120:
            messages.error(request, "Las cantidades no pueden ser negativas y la ubicación debe ser válida.")
            return redirect("catalogo:stock_lista")
        stock.cantidad_actual = cantidad
        stock.stock_minimo = stock_minimo
        stock.ubicacion = ubicacion
        stock.save()
        messages.success(request, f"Stock actual y mínimo de {stock.material.nombre} actualizados.")
        return redirect("catalogo:stock_lista")
    context = {"stock": stock}

    return render(request, "catalogo/form_stock.html", context)


def buscar_materiales(query=None):
    if not query:
        return Material.objects.none()
    return Material.objects.filter(nombre__icontains=query)[:20]
