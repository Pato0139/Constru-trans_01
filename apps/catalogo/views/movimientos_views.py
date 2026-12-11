from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_POST

from apps.catalogo.models import MaterialConstruccion as Material
from apps.usuarios.views import admin_required

from ..models import MovimientoInventario
from ..services import KardexService


@admin_required
@require_POST
def registrar_entrada(request):
    material_id = request.POST.get("material_id")
    try:
        cantidad = int(request.POST.get("cantidad", 0))
    except (TypeError, ValueError):
        return JsonResponse({"error": "Cantidad inválida"}, status=400)

    if cantidad <= 0:
        return JsonResponse({"error": "Cantidad debe ser > 0"}, status=400)

    try:
        movimiento = KardexService.registrar_movimiento(
            material_id=material_id,
            tipo="entrada",
            cantidad=cantidad,
            observacion=request.POST.get("motivo", "entrada manual"),
            usuario=request.user,
        )
        return JsonResponse(
            {"status": "ok", "stock": movimiento.material.stock_info.cantidad_actual}
        )
    except Material.DoesNotExist:
        return JsonResponse({"error": "Material no existe"}, status=404)
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)


@admin_required
def movimientos_lista(request):
    query = request.GET.get("q")
    nombre_material = request.GET.get("material", "").strip()
    tipo = request.GET.get("tipo")
    fecha = request.GET.get("fecha")
    usuario = request.GET.get("usuario")

    movimientos = MovimientoInventario.objects.all().select_related("material", "usuario")

    if query:
        movimientos = movimientos.filter(
            Q(material__nombre__icontains=query) | Q(observacion__icontains=query)
        )

    if nombre_material:
        movimientos = movimientos.filter(material__nombre__icontains=nombre_material)

    if tipo:
        movimientos = movimientos.filter(tipo_movimiento=tipo)

    if fecha:
        movimientos = movimientos.filter(fecha__date=fecha)

    if usuario:
        movimientos = movimientos.filter(
            Q(usuario__username__icontains=usuario)
            | Q(usuario__nombres__icontains=usuario)
            | Q(usuario__apellidos__icontains=usuario)
            | Q(usuario__first_name__icontains=usuario)
            | Q(usuario__last_name__icontains=usuario)
        )

    from config.pagination import es_peticion_ajax, paginar_queryset, render_tabla_ajax

    movimientos_page = paginar_queryset(request, movimientos, per_page=15)

    if es_peticion_ajax(request):
        return render_tabla_ajax(
            request,
            "catalogo/_movimientos_body.html",
            {"movimientos": movimientos_page},
            tbody_id="movimientos-tbody",
            page_obj=movimientos_page,
        )

    materiales = Material.objects.all().order_by("nombre")
    filter_fields = [
        {
            "type": "text",
            "name": "material",
            "label": "Material",
            "placeholder": "Buscar por nombre de material",
            "value": nombre_material,
        },
        {
            "type": "select",
            "name": "tipo",
            "placeholder": "Tipo (Todos)",
            "value": tipo,
            "options": [
                {"value": "entrada", "label": "Entrada", "selected": tipo == "entrada"},
                {"value": "salida", "label": "Salida", "selected": tipo == "salida"},
            ],
        },
        {"type": "date", "name": "fecha", "value": fecha},
    ]
    context = {
        "movimientos": movimientos_page,
        "materiales": materiales,
        "query": query,
        "tipo_actual": tipo,
        "fecha": fecha,
        "usuario": usuario,
        "filter_fields": filter_fields,
    }

    return render(request, "catalogo/movimientos.html", context)
