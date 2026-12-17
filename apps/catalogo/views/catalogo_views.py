from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models import Case, CharField, Count, Q, Value, When
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.catalogo.forms import CatalogoForm, MarcaForm, UnidadMedidaForm
from apps.catalogo.models import Catalogo, Marca, UnidadMedida
from apps.usuarios.views import admin_required
from config.utils import registrar_actividad


@admin_required
def tipos_material_lista(request):
    codigo = request.GET.get("codigo", "").strip()
    nombre = request.GET.get("nombre", "").strip()
    materiales_asociados = request.GET.get("materiales_asociados", "").strip()
    query = request.GET.get("q", "").strip()

    tipos = Catalogo.objects.annotate(
        num_materiales=Count("materiales"),
        boton_estado=Case(
            When(activo=True, then=Value("btn-action--success")),
            default=Value("btn-action--danger"),
            output_field=CharField(),
        ),
    )

    if codigo:
        tipos = tipos.filter(codigo_catalogo__icontains=codigo)
    if nombre:
        tipos = tipos.filter(nombre_empresa__icontains=nombre)
    estado = request.GET.get("estado", "").strip()
    if estado == "activo":
        tipos = tipos.filter(activo=True)
    elif estado == "inactivo":
        tipos = tipos.filter(activo=False)
    if materiales_asociados:
        try:
            numero = int(materiales_asociados)
            tipos = tipos.filter(num_materiales=numero)
        except ValueError:
            tipos = tipos.none()
    if query:
        tipos = tipos.filter(
            Q(codigo_catalogo__icontains=query) | Q(nombre_empresa__icontains=query)
        )

    tipos = tipos.order_by("codigo_catalogo")

    filter_fields = [
        {
            "type": "text",
            "name": "codigo",
            "label": "ID",
            "placeholder": "ID de categoría",
            "value": codigo,
            "size": "3",
            "filter_rule": "alnum",
        },
        {
            "type": "text",
            "name": "nombre",
            "label": "Nombre de la categoría",
            "placeholder": "Nombre de la categoría",
            "value": nombre,
            "size": "3",
        },
        {
            "type": "text",
            "name": "materiales_asociados",
            "label": "Productos",
            "placeholder": "Cantidad de productos",
            "value": materiales_asociados,
            "size": "2",
        },
        {
            "type": "select",
            "name": "estado",
            "label": "Estado",
            "placeholder": "Estado (Todos)",
            "value": estado,
            "size": "2",
            "options": [
                {"value": "activo", "label": "Activas", "selected": estado == "activo"},
                {"value": "inactivo", "label": "Inactivas", "selected": estado == "inactivo"},
            ],
        },
    ]

    context = {
        "tipos": tipos,
        "query": query,
        "codigo": codigo,
        "nombre": nombre,
        "materiales_asociados": materiales_asociados,
        "filter_fields": filter_fields,
        "has_filters": any([codigo, nombre, materiales_asociados, estado, query]),
    }

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return render(request, "catalogo/_tipos_body.html", context)

    return render(request, "catalogo/tipos_lista.html", context)


@admin_required
def crear_tipo_material(request):
    advertir_similitud = False
    if request.method == "POST":
        form = CatalogoForm(request.POST)
        if form.is_valid():
            advertir_similitud = bool(form.similitudes) and request.POST.get("confirmar_similitud") != "1"
            if not advertir_similitud:
                try:
                    tipo = form.save()
                except ValidationError as exc:
                    form.add_error(None, exc)
                except IntegrityError:
                    form.add_error(None, "El código o nombre ya existe. Actualiza la lista e intenta con otro valor.")
                else:
                    registrar_actividad(
                        request,
                        "crear",
                        "catalogo",
                        tipo.pk,
                        f"Tipo de material creado: {tipo.nombre_empresa}",
                    )
                    messages.success(request, "Tipo de material creado correctamente.")
                    return redirect("catalogo:tipos_material_lista")
    else:
        form = CatalogoForm()
    context = {"form": form, "action": "crear", "advertir_similitud": advertir_similitud}

    return render(request, "catalogo/form_tipo.html", context)


@admin_required
def editar_tipo_material(request, codigo):
    tipo = get_object_or_404(Catalogo, pk=codigo)
    advertir_similitud = False
    if request.method == "POST":
        form = CatalogoForm(request.POST, instance=tipo)
        if form.is_valid():
            advertir_similitud = bool(form.similitudes) and request.POST.get("confirmar_similitud") != "1"
            if not advertir_similitud:
                try:
                    form.save()
                except ValidationError as exc:
                    form.add_error(None, exc)
                except IntegrityError:
                    form.add_error(None, "El código o nombre ya existe. Actualiza la lista e intenta con otro valor.")
                else:
                    registrar_actividad(
                        request,
                        "editar",
                        "catalogo",
                        tipo.pk,
                        f"Tipo de material editado: {tipo.nombre_empresa}",
                    )
                    messages.success(request, "Tipo de material actualizado correctamente.")
                    return redirect("catalogo:tipos_material_lista")
    else:
        form = CatalogoForm(instance=tipo)
    context = {"form": form, "action": "editar", "tipo": tipo, "advertir_similitud": advertir_similitud}

    return render(request, "catalogo/form_tipo.html", context)


@admin_required
@require_POST
def cambiar_estado_tipo(request, codigo):
    tipo = get_object_or_404(Catalogo, pk=codigo)
    tipo.activo = not tipo.activo
    tipo.estado = "activo" if tipo.activo else "inactivo"
    tipo.save(update_fields=["activo", "estado"])
    estado = "habilitada" if tipo.activo else "inhabilitada"
    registrar_actividad(request, "actualizar", "catalogo", tipo.pk, f"Categoría {estado}: {tipo.nombre_empresa}")
    messages.success(request, f"Categoría {tipo.nombre_empresa} {estado} correctamente.")
    return redirect("catalogo:tipos_material_lista")


@admin_required
@require_POST
def eliminar_tipo_material(request, codigo):
    tipo = get_object_or_404(Catalogo, pk=codigo)
    nombre = tipo.nombre_empresa
    tipo.activo = False
    tipo.save(update_fields=["activo"])
    registrar_actividad(
        request, "desactivar", "catalogo", codigo, f"Tipo de material desactivado: {nombre}"
    )
    messages.success(request, f"Tipo de material '{nombre}' desactivado correctamente.")
    return redirect("catalogo:tipos_material_lista")


@admin_required
def unidades_medida_lista(request):
    codigo = request.GET.get("codigo", "").strip()
    nombre = request.GET.get("nombre", "").strip()
    abreviatura = request.GET.get("abreviatura", "").strip()
    materiales = request.GET.get("materiales", "").strip()
    estado = request.GET.get("estado", "").strip()

    unidades = UnidadMedida.objects.annotate(num_materiales=Count("materiales"))

    if codigo:
        unidades = unidades.filter(codigo__icontains=codigo)
    if nombre:
        unidades = unidades.filter(nombre__icontains=nombre)
    if abreviatura:
        unidades = unidades.filter(abreviatura__icontains=abreviatura)
    if materiales:
        try:
            unidades = unidades.filter(num_materiales=int(materiales))
        except ValueError:
            unidades = unidades.none()
    if estado == "activo":
        unidades = unidades.filter(activa=True)
    elif estado == "inactivo":
        unidades = unidades.filter(activa=False)

    unidades = unidades.order_by("orden", "nombre")

    filter_fields = [
        {
            "type": "text",
            "name": "codigo",
            "label": "Código",
            "placeholder": "Código",
            "value": codigo,
            "size": "2",
        },
        {
            "type": "text",
            "name": "nombre",
            "label": "Unidad",
            "placeholder": "Unidad",
            "value": nombre,
            "size": "3",
        },
        {
            "type": "text",
            "name": "abreviatura",
            "label": "Abreviatura",
            "placeholder": "Abreviatura",
            "value": abreviatura,
            "size": "2",
        },
        {
            "type": "select",
            "name": "estado",
            "label": "Estado",
            "placeholder": "Estado (Todos)",
            "value": estado,
            "size": "2",
            "options": [
                {"value": "activo", "label": "Activas", "selected": estado == "activo"},
                {"value": "inactivo", "label": "Inactivas", "selected": estado == "inactivo"},
            ],
        },
        {
            "type": "text",
            "name": "materiales",
            "label": "Materiales",
            "placeholder": "Cantidad",
            "value": materiales,
            "size": "2",
        },
    ]

    context = {
        "unidades": unidades,
        "codigo": codigo,
        "nombre": nombre,
        "abreviatura": abreviatura,
        "materiales": materiales,
        "estado": estado,
        "filter_fields": filter_fields,
        "has_filters": bool(codigo or nombre or abreviatura or materiales or estado),
    }
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return render(request, "catalogo/_unidades_body.html", context)

    return render(request, "catalogo/unidades_lista.html", context)


@admin_required
def crear_unidad_medida(request):
    if request.method == "POST":
        form = UnidadMedidaForm(request.POST)
        if form.is_valid():
            try:
                unidad = form.save()
                registrar_actividad(
                    request,
                    "crear",
                    "unidad_medida",
                    unidad.pk,
                    f"Unidad de medida creada: {unidad.nombre}",
                )
                messages.success(request, "Unidad de medida creada correctamente.")
                return redirect("catalogo:unidades_medida_lista")
            except Exception as e:
                messages.error(request, f"Error al crear unidad de medida: {e}")
    else:
        form = UnidadMedidaForm()
    context = {"form": form, "action": "crear"}
    return render(request, "catalogo/form_unidad.html", context)


@admin_required
def editar_unidad_medida(request, id):
    unidad = get_object_or_404(UnidadMedida, pk=id)
    if request.method == "POST":
        form = UnidadMedidaForm(request.POST, instance=unidad)
        if form.is_valid():
            unidad = form.save()
            registrar_actividad(
                request,
                "editar",
                "unidad_medida",
                unidad.pk,
                f"Unidad de medida editada: {unidad.nombre}",
            )
            messages.success(request, "Unidad de medida actualizada correctamente.")
            return redirect("catalogo:unidades_medida_lista")
    else:
        form = UnidadMedidaForm(instance=unidad)
    context = {"form": form, "action": "editar", "unidad": unidad}
    return render(request, "catalogo/form_unidad.html", context)


@admin_required
def cambiar_estado_unidad_medida(request, id):
    if request.method != "POST":
        messages.error(request, "El estado de la unidad debe actualizarse mediante POST.")
        return redirect("catalogo:unidades_medida_lista")

    unidad = get_object_or_404(UnidadMedida, pk=id)
    unidad.activa = not unidad.activa
    unidad.save(update_fields=["activa"])
    estado = "habilitada" if unidad.activa else "inhabilitada"
    registrar_actividad(
        request, "actualizar", "unidad_medida", unidad.pk, f"Unidad {estado}: {unidad.nombre}"
    )
    messages.success(request, f"Unidad de medida '{unidad.nombre}' {estado} correctamente.")
    return redirect("catalogo:unidades_medida_lista")


@admin_required
@require_POST
def eliminar_unidad_medida(request, id):
    unidad = get_object_or_404(UnidadMedida, pk=id)
    nombre = unidad.nombre
    unidad.activa = False
    unidad.save(update_fields=["activa"])
    registrar_actividad(
        request, "desactivar", "unidad_medida", id, f"Unidad de medida desactivada: {nombre}"
    )
    messages.success(request, f"Unidad de medida '{nombre}' desactivada correctamente.")
    return redirect("catalogo:unidades_medida_lista")


# ============================================================
# MARCAS
# ============================================================


@admin_required
def marcas_lista(request):
    query = request.GET.get("q", "").strip()
    materiales = request.GET.get("materiales", "").strip()

    marcas = Marca.objects.annotate(
        num_materiales=Count("materiales"),
        boton_estado=Case(
            When(activo=True, then=Value("btn-action--success")),
            default=Value("btn-action--danger"),
            output_field=CharField(),
        ),
    )

    estado = request.GET.get("estado", "").strip()
    if query:
        marcas = marcas.filter(nombre__icontains=query)
    if materiales:
        try:
            marcas = marcas.filter(num_materiales=int(materiales))
        except ValueError:
            marcas = marcas.none()
    if estado == "activo":
        marcas = marcas.filter(activo=True)
    elif estado == "inactivo":
        marcas = marcas.filter(activo=False)

    marcas = marcas.order_by("nombre")

    filter_fields = [
        {
            "type": "text",
            "name": "q",
            "label": "Buscar",
            "placeholder": "Buscar marca...",
            "value": query,
            "size": "4",
        },
        {
            "type": "text",
            "name": "materiales",
            "label": "Materiales",
            "placeholder": "Cantidad de materiales",
            "value": materiales,
            "size": "2",
        },
        {
            "type": "select",
            "name": "estado",
            "label": "Estado",
            "placeholder": "Estado (Todos)",
            "value": estado,
            "size": "3",
            "options": [
                {"value": "activo", "label": "Activas", "selected": estado == "activo"},
                {"value": "inactivo", "label": "Inactivas", "selected": estado == "inactivo"},
            ],
        },
    ]

    context = {
        "marcas": marcas,
        "query": query,
        "materiales": materiales,
        "estado": estado,
        "filter_fields": filter_fields,
        "has_filters": bool(query or materiales or estado),
    }
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return render(request, "catalogo/_marcas_body.html", context)

    return render(request, "catalogo/marcas_lista.html", context)


@admin_required
def crear_marca(request):
    if request.method == "POST":
        form = MarcaForm(request.POST)
        if form.is_valid():
            try:
                marca = form.save()
                registrar_actividad(
                    request,
                    "crear",
                    "marca",
                    marca.pk,
                    f"Marca creada: {marca.nombre}",
                )
                messages.success(request, "Marca creada correctamente.")
                return redirect("catalogo:marcas_lista")
            except Exception as e:
                messages.error(request, f"Error al crear la marca: {e}")
    else:
        form = MarcaForm()
    context = {"form": form, "action": "crear"}
    return render(request, "catalogo/form_marca.html", context)


@admin_required
def editar_marca(request, id):
    marca = get_object_or_404(Marca, pk=id)
    if request.method == "POST":
        form = MarcaForm(request.POST, instance=marca)
        if form.is_valid():
            form.save()
            registrar_actividad(
                request,
                "editar",
                "marca",
                marca.pk,
                f"Marca editada: {marca.nombre}",
            )
            messages.success(request, "Marca actualizada correctamente.")
            return redirect("catalogo:marcas_lista")
    else:
        form = MarcaForm(instance=marca)
    context = {"form": form, "action": "editar", "marca": marca}
    return render(request, "catalogo/form_marca.html", context)


@admin_required
@require_POST
def cambiar_estado_marca(request, id):
    marca = get_object_or_404(Marca, pk=id)
    marca.activo = not marca.activo
    marca.estado = "activo" if marca.activo else "inactivo"
    marca.save(update_fields=["activo", "estado"])
    estado = "habilitada" if marca.activo else "inhabilitada"
    registrar_actividad(
        request,
        "actualizar",
        "marca",
        marca.pk,
        f"Marca {estado}: {marca.nombre}",
    )
    messages.success(request, f"Marca {estado} correctamente.")
    return redirect("catalogo:marcas_lista")


@admin_required
@require_POST
def eliminar_marca(request, id):
    marca = get_object_or_404(Marca, pk=id)
    nombre = marca.nombre
    marca.activa = False
    marca.save(update_fields=["activa"])
    registrar_actividad(request, "desactivar", "marca", id, f"Marca desactivada: {nombre}")
    messages.success(request, f"Marca '{nombre}' desactivada correctamente.")
    return redirect("catalogo:marcas_lista")
