import logging
import unicodedata
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, router, transaction
from django.db.models import F, OuterRef, Prefetch, Q, Subquery
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.auditoria.models import Historial
from apps.catalogo.models import MaterialConstruccion, Stock
from apps.catalogo.models.movimientos import MovimientoInventario
from apps.logistica.models import ConductorVehiculo, Entrega, Vehiculo
from apps.logistica.services import (
    asignar_conductor_y_vehiculo,
    cambiar_transporte_complementario,
    cancelar_envio_pedido,
    confirmar_preparacion_e_iniciar_ruta,
    marcar_pedido_entregado,
    obtener_vehiculo_activo_conductor,
    priorizar_vehiculo_habitual,
    recursos_transporte_complementario,
    verificar_y_cancelar_pedidos_por_vencimiento_correccion_pago,
)
from apps.usuarios.models import Conductor, Usuario
from apps.usuarios.views import admin_required
from config.db_preference import debe_usar_bd_remota
from config.db_utils import select_for_update_if_supported
from config.errors import formatear_errores
from config.security import (
    _respuesta_no_autorizada,
    obtener_ip,
    registrar_evento,
    registrar_warning,
    role_required,
)
from config.utils import registrar_actividad

from .forms import AgregarMaterialForm, FiltroPedidosForm
from .models import DetallePedido, DetalleSolicitudPedido, Pedido, SolicitudPedido
from .utils import (
    eliminar_pedidos_checkout_incompletos,
    filtrar_pedidos_con_pago_recibido,
    liberar_vehiculo_pedido,
    pedido_tiene_pago_recibido,
    revertir_stock_pedido,
)


def _mensajes_error(request, origen):
    for d in formatear_errores(origen):
        messages.error(request, d["mensaje"])

logger = logging.getLogger(__name__)


@admin_required
def calcular_total(request, id):
    orden = get_object_or_404(Pedido, codigo_pedido=id)
    total = orden.calcular_total()
    return JsonResponse({"total": float(total)})


@admin_required
@require_POST
def eliminar_detalle(request, id):
    detalle = get_object_or_404(DetallePedido, id_detalle_pedido=id)
    orden = detalle.pedido
    if orden.estado != Pedido.PENDIENTE:
        messages.error(request, "Solo se pueden modificar pedidos pendientes.")
        return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
    db_alias = orden._state.db or ("remota" if debe_usar_bd_remota() else "default")

    with transaction.atomic(using=db_alias):
        orden = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(pk=orden.pk)
        if orden.estado != Pedido.PENDIENTE:
            messages.error(request, "Solo se pueden modificar pedidos pendientes.")
            return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
        detalle = get_object_or_404(orden.detalles.using(db_alias), pk=detalle.pk)
        if orden.stock_reservado:
            stock_obj = select_for_update_if_supported(Stock.objects.using(db_alias), db_alias).get(
                material=detalle.material
            )
            stock_obj.cantidad_actual = F("cantidad_actual") + detalle.cantidad
            stock_obj.save(using=db_alias)

            MovimientoInventario.objects.using(db_alias).create(
                material=detalle.material,
                tipo_movimiento="entrada",
                cantidad=detalle.cantidad,
                observacion=f"Eliminación detalle pedido #{orden.codigo_pedido}",
                pedido=orden,
                usuario=request.user,
            )

        detalle.delete(using=db_alias)
        orden.calcular_total(using=db_alias)

    messages.success(request, "Material eliminado de la orden.")
    return redirect("pedidos:agregar_materiales", id=orden.codigo_pedido)


@admin_required
def agregar_materiales(request, id):
    orden = get_object_or_404(Pedido, codigo_pedido=id)
    if orden.estado != Pedido.PENDIENTE:
        messages.error(request, "Solo se pueden modificar pedidos pendientes.")
        return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
    materiales = MaterialConstruccion.objects.filter(activo=True, estado="activo")
    detalles = orden.detalles.all()

    if request.method == "POST":
        form = AgregarMaterialForm(request.POST)
        if not form.is_valid():
            _mensajes_error(request, form.errors)
            return redirect("pedidos:agregar_materiales", id=orden.codigo_pedido)
        cantidad = form.cleaned_data["cantidad"]
        material = get_object_or_404(MaterialConstruccion, pk=form.cleaned_data["material"])
        if not material.activo or material.estado != "activo":
            messages.error(
                request,
                f"El material {material.nombre} está desactivado y no puede agregarse al pedido.",
            )
            return redirect("pedidos:agregar_materiales", id=orden.codigo_pedido)

        with transaction.atomic():
            orden = Pedido.objects.select_for_update().get(pk=orden.pk)
            if orden.estado != Pedido.PENDIENTE:
                messages.error(request, "Solo se pueden modificar pedidos pendientes.")
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
            stock_obj = Stock.objects.select_for_update().get(material=material)
            if stock_obj.cantidad_actual < cantidad:
                messages.error(request, "Stock insuficiente")
                return redirect("pedidos:agregar_materiales", id=orden.codigo_pedido)

            detalle, created = DetallePedido.objects.get_or_create(
                pedido=orden,
                material=material,
                defaults={
                    "cantidad": cantidad,
                    "precio_unitario": material.precio_referencia,
                },
            )
            if not created:
                detalle.cantidad += cantidad
                detalle.full_clean(exclude=["pedido", "material"])
                detalle.save()

            if orden.stock_reservado:
                stock_obj.cantidad_actual = F("cantidad_actual") - cantidad
                stock_obj.save()

                MovimientoInventario.objects.create(
                    material=material,
                    tipo_movimiento="salida",
                    cantidad=cantidad,
                    observacion=f"Agregado a pedido #{orden.codigo_pedido}",
                    pedido=orden,
                    usuario=request.user,
                )

            orden.calcular_total()
            messages.success(request, f"Se agregaron {cantidad} de {material.nombre}")

        return redirect("pedidos:agregar_materiales", id=orden.codigo_pedido)

    context = {"orden": orden, "materiales": materiales, "detalles": detalles}
    return render(request, "pedidos/agregar_materiales.html", context)


def buscar_pedidos_admin(cliente_query=None, fecha_query=None, q=None, estado=None, destino_query=None):
    pedidos = (
        Pedido.objects.all()
        .select_related(
            "usuario", "cliente__usuario", "conductor__usuario", "conductor_usuario_legacy", "pago"
        )
        .prefetch_related(
            "detalles__material",
            "pago__detalles",
            "entregas__conductor__usuario",
            "entregas__vehiculo",
            "entregas__confirmado_salida_por",
            "entregas__entregado_por",
        )
        .order_by("-fecha_solicitud")
    )

    if cliente_query:
        pedidos = pedidos.filter(
            Q(cliente__usuario__nombres__icontains=cliente_query)
            | Q(cliente__usuario__apellidos__icontains=cliente_query)
            | Q(cliente__usuario__username__icontains=cliente_query)
            | Q(usuario__nombres__icontains=cliente_query)
            | Q(usuario__apellidos__icontains=cliente_query)
            | Q(usuario__username__icontains=cliente_query)
        )

    if destino_query:
        pedidos = pedidos.filter(direccion_destino__icontains=destino_query)

    if fecha_query:
        pedidos = pedidos.filter(fecha_solicitud__date=fecha_query)

    if q:
        pedidos = pedidos.filter(
            Q(codigo_pedido__icontains=q)
            | Q(direccion_destino__icontains=q)
            | Q(cliente__usuario__nombres__icontains=q)
            | Q(cliente__usuario__apellidos__icontains=q)
            | Q(usuario__nombres__icontains=q)
            | Q(usuario__apellidos__icontains=q)
        )

    if estado:
        pedidos = pedidos.filter(estado=estado)

    return pedidos


def _normalizar_busqueda_conductor(texto):
    return "".join(
        letra for letra in unicodedata.normalize("NFD", texto.casefold())
        if not unicodedata.combining(letra)
    )


@admin_required
def _render_lista_por_estado(
    request,
    estado,
    titulo,
    *,
    solo_autorizados_despacho=False,
    es_historial=False,
    exigir_pago_recibido=False,
    mostrar_filtro_conductor=False,
):
    from apps.pagos.models import Pago

    if request.headers.get("X-Requested-With") != "XMLHttpRequest":
        from django.core.cache import cache as _cache

        if not _cache.get("pedidos:vencimiento_check_ok"):
            verificar_y_cancelar_pedidos_por_vencimiento_correccion_pago()
            _cache.set("pedidos:vencimiento_check_ok", True, 60)

        if exigir_pago_recibido and not _cache.get("pedidos:checkout_cleanup_ok"):
            db_alias = "remota" if debe_usar_bd_remota() else "default"
            pedidos_eliminados = eliminar_pedidos_checkout_incompletos(
                using=db_alias,
                usuario=request.user,
            )
            _cache.set("pedidos:checkout_cleanup_ok", True, 60)
            for codigo in pedidos_eliminados:
                registrar_actividad(
                    request,
                    "eliminar",
                    "pedidos",
                    codigo,
                    f"Pedido #{codigo} eliminado automáticamente por no completar el pago o comprobante dentro del plazo.",
                )

    filtro = FiltroPedidosForm(request.GET)
    if filtro.is_valid():
        datos = filtro.cleaned_data
    else:
        _mensajes_error(request, filtro.errors)
        datos = {k: v for k, v in (filtro.cleaned_data or {}).items()}
    cliente_query = datos.get("cliente") or ""
    conductor_query = (datos.get("conductor_nombre") or "") if mostrar_filtro_conductor else ""
    vehiculo_query = datos.get("vehiculo") or ""
    destino_query = datos.get("destino") or ""
    fecha_valor = datos.get("fecha")
    fecha_query = fecha_valor.isoformat() if fecha_valor else ""
    q = datos.get("q") or ""
    estado_query = datos.get("estado") or ""

    pedidos = buscar_pedidos_admin(
        cliente_query=cliente_query,
        fecha_query=fecha_valor,
        q=q,
        destino_query=destino_query,
    )
    if estado:
        if isinstance(estado, (list, tuple, set)):
            pedidos = pedidos.filter(estado__in=estado)
        else:
            pedidos = pedidos.filter(estado=estado)
    if exigir_pago_recibido:
        pedidos = pedidos.filter(
            Q(pago__metodo=Pago.METODO_CONTRAENTREGA)
            | Q(pago__comprobante__gt="")
        )
    if solo_autorizados_despacho:
        pedidos = pedidos.exclude(
            pago__estado__in=[Pago.PENDIENTE, Pago.RECHAZADO]
        ).exclude(estado__in=[Pedido.PENDIENTE, Pedido.CANCELADO])
    if estado_query:
        if estado_query == "pendiente_correccion_pago":
            pedidos = pedidos.filter(estado=Pedido.PENDIENTE, pago__estado=Pago.RECHAZADO)
        elif (solo_autorizados_despacho or exigir_pago_recibido) and estado_query in {
            "pendiente_asignacion", Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO,
        }:
            # Usar el mismo envío que Pedido.envio_actual para clasificar la fila.
            envio = Entrega.objects.filter(pedido_id=OuterRef("pk"))
            pedidos = pedidos.filter(
                estado__in=[Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO]
            ).alias(
                envio_vehiculo=Subquery(envio.values("vehiculo_id")[:1]),
                envio_conductor=Subquery(envio.values("conductor_id")[:1]),
                envio_conductor_legacy=Subquery(envio.values("conductor_usuario_id")[:1]),
            )
            transporte_asignado = Q(envio_vehiculo__isnull=False) & (
                Q(envio_conductor__isnull=False)
                | Q(envio_conductor_legacy__isnull=False)
                | Q(conductor__isnull=False)
                | Q(conductor_usuario_legacy__isnull=False)
            )
            if estado_query == "pendiente_asignacion":
                pedidos = pedidos.exclude(transporte_asignado)
            else:
                pedidos = pedidos.filter(transporte_asignado)
        elif estado_query == Pedido.AUTORIZADO_DESPACHO:
            pedidos = pedidos.filter(
                estado__in=[Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO]
            )
        else:
            pedidos = pedidos.filter(estado=estado_query)

    if exigir_pago_recibido:
        pedidos = filtrar_pedidos_con_pago_recibido(pedidos)

    from config.pagination import es_peticion_ajax, paginar_queryset, render_tabla_ajax

    has_filters = bool(
        cliente_query or conductor_query or vehiculo_query or destino_query or fecha_query or q or estado_query
    )
    if conductor_query or vehiculo_query:
        pedidos_list = list(pedidos)
        palabras_conductor = _normalizar_busqueda_conductor(conductor_query).split() if conductor_query else []
        palabras_vehiculo = _normalizar_busqueda_conductor(vehiculo_query).split() if vehiculo_query else []
        coincidencias = []
        for pedido in pedidos_list:
            if palabras_conductor:
                conductor = pedido.conductor_usuario
                if not conductor:
                    continue
                nombre = _normalizar_busqueda_conductor(f"{conductor.nombres} {conductor.apellidos}")
                if not all(palabra in nombre for palabra in palabras_conductor):
                    continue
            if palabras_vehiculo:
                veh = pedido.vehiculo_asignado_actual
                if not veh:
                    continue
                texto_veh = _normalizar_busqueda_conductor(f"{veh.placa} {veh.marca} {veh.modelo}")
                if not all(palabra in texto_veh for palabra in palabras_vehiculo):
                    continue
            coincidencias.append(pedido)
        pedidos_page = paginar_queryset(request, coincidencias, per_page=15)
    else:
        # Paginar directo en SQL (LIMIT/OFFSET) sin traer todos los pedidos de Neon
        pedidos_page = paginar_queryset(request, pedidos, per_page=15)

    total_resultados = pedidos_page.paginator.count

    if es_peticion_ajax(request):
        return render_tabla_ajax(
            request,
            "pedidos/_lista_body.html",
            {
                "pedidos": pedidos_page,
                "solo_autorizados_despacho": solo_autorizados_despacho,
                "es_historial": es_historial,
            },
            tbody_id="pedidos-tbody",
            page_obj=pedidos_page,
        )

    context = {
        "pedidos": pedidos_page,
        "cliente_query": cliente_query,
        "conductor_query": conductor_query,
        "vehiculo_query": vehiculo_query,
        "mostrar_filtro_conductor": mostrar_filtro_conductor,
        "destino_query": destino_query,
        "fecha_query": fecha_query,
        "q": q,
        "estado_query": estado_query,
        "titulo_panel": titulo,
        "has_filters": has_filters,
        "total_resultados": total_resultados,
        "estado_actual": estado,
        "solo_autorizados_despacho": solo_autorizados_despacho,
        "es_historial": es_historial,
    }
    return render(request, "pedidos/lista.html", context)


@admin_required
def lista_pedidos_admin(request):
    return _render_lista_por_estado(
        request,
        [
            Pedido.PENDIENTE,
            Pedido.AUTORIZADO_DESPACHO,
            Pedido.VEHICULO_ASIGNADO,
        ],
        "Gestión de Pedidos",
        exigir_pago_recibido=True,
        mostrar_filtro_conductor=True,
    )


@admin_required
def lista_entregas_admin(request):
    return _render_lista_por_estado(
        request,
        [
            Pedido.AUTORIZADO_DESPACHO,
            Pedido.VEHICULO_ASIGNADO,
            Pedido.EN_RUTA,
            Pedido.ENTREGADO,
        ],
        "Control de Entregas y Envíos",
        solo_autorizados_despacho=True,
        mostrar_filtro_conductor=True,
    )


@admin_required
def historial_pedidos_admin(request):
    return _render_lista_por_estado(
        request,
        [
            Pedido.ENTREGADO,
            Pedido.CANCELADO,
        ],
        "Historial de Pedidos (Entregados y Cancelados)",
        es_historial=True,
        mostrar_filtro_conductor=True,
    )


def _obtener_recursos_transporte_para_pedido(orden):
    """
    Devuelve la tupla (conductores, vehiculos) disponibles para asignar a `orden`.
    Asegura que los usuarios con rol conductor activos tengan perfil Conductor
    y excluye recursos ocupados en otros envíos activos.
    """

    alias = orden._state.db or "default"
    for u in Usuario.objects.using(alias).filter(
        rol="conductor",
        estado="activo",
        is_active=True,
        perfil_conductor__isnull=True,
    ):
        try:
            Conductor.ensure_for_user(u, using=alias)
        except Exception:
            pass

    # Los conductores en ruta pueden recibir pedidos pendientes con su mismo vehículo.
    conductores = list(
        Usuario.objects.using(alias).filter(
            rol="conductor",
            estado="activo",
            is_active=True,
            perfil_conductor__estado="activo",
        )
        .select_related("perfil_conductor")
        .prefetch_related(
            Prefetch(
                "perfil_conductor__asignaciones_vehiculo",
                queryset=ConductorVehiculo.objects.using(alias).filter(fecha_fin__isnull=True).select_related("vehiculo").order_by("fecha_asignacion", "pk"),
                to_attr="asignaciones_activas",
            )
        )
        .order_by("nombres", "apellidos")
    )

    # Mapa: conductor_usuario_id -> primer vehículo activo en entregas sin finalizar
    entregas_activas = priorizar_vehiculo_habitual(
        Entrega.objects.using(alias).filter(
            estado__in=["pendiente", "en_ruta"],
            vehiculo__isnull=False,
        )
        .exclude(pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO])
        .exclude(pedido=orden)
        .select_related("conductor__usuario", "vehiculo")
    )

    vehiculo_activo_por_conductor_uid = {}
    conductor_uid_por_vehiculo_id = {}
    vehiculos_ocupados_ids = set()
    for ent in entregas_activas:
        vehiculos_ocupados_ids.add(ent.vehiculo_id)
        cond_uid = ent.conductor.usuario_id if ent.conductor_id and ent.conductor else ent.conductor_usuario_id
        if cond_uid:
            conductor_uid_por_vehiculo_id.setdefault(ent.vehiculo_id, cond_uid)
        if cond_uid and cond_uid not in vehiculo_activo_por_conductor_uid:
            vehiculo_activo_por_conductor_uid[cond_uid] = ent.vehiculo

    reservas = dict(ConductorVehiculo.objects.using(alias).filter(fecha_fin__isnull=True).values_list(
        "vehiculo_id", "conductor__usuario_id"
    ))
    for vehiculo_id, conductor_id in reservas.items():
        conductor_uid_por_vehiculo_id.setdefault(vehiculo_id, conductor_id)

    # Anotar cada conductor disponible con su vehículo activo (si tiene entregas pendientes)
    vehiculos_propios_conductores_ids = set()
    for c in conductores:
        veh_activo = vehiculo_activo_por_conductor_uid.get(c.id)
        c.vehiculo_activo_id = veh_activo.id_vehiculo if veh_activo else None
        c.vehiculo_activo_placa = veh_activo.placa if veh_activo else ""
        asignaciones = c.perfil_conductor.asignaciones_activas
        reservado = asignaciones[0].vehiculo if asignaciones else None
        c.vehiculo_reservado_id = reservado.pk if reservado and reservado.estado == "disponible" else None
        if c.vehiculo_reservado_id:
            vehiculos_propios_conductores_ids.add(c.vehiculo_reservado_id)
        if veh_activo:
            vehiculos_propios_conductores_ids.add(veh_activo.id_vehiculo)

    vehiculo_orden_actual_id = (
        Entrega.objects.using(alias).filter(pedido=orden, estado__in=["pendiente", "en_ruta"])
        .values_list("vehiculo_id", flat=True)
        .first()
    )
    vehiculos_ocupados_ids.discard(vehiculo_orden_actual_id)

    vehiculos_libres_ids = set(
        Vehiculo.objects.using(alias).filter(
            Q(estado="disponible", capacidad_carga__gte=5)
            | Q(entregas__pedido=orden, entregas__estado__in=["pendiente", "en_ruta"])
        )
        .exclude(pk__in=vehiculos_ocupados_ids)
        .exclude(pk__in=reservas.keys() - {vehiculo_orden_actual_id})
        .values_list("pk", flat=True)
    )

    vehiculos = list(
        Vehiculo.objects.using(alias).filter(
            pk__in=(vehiculos_libres_ids | vehiculos_propios_conductores_ids)
        )
        .distinct()
        .order_by("placa")
    )
    for v in vehiculos:
        v.conductor_activo_id = conductor_uid_por_vehiculo_id.get(v.id_vehiculo)
        v.libre_para_asignar = v.pk in vehiculos_libres_ids

    return conductores, vehiculos


@login_required
def ver_pedido_admin(request, id):
    orden = Pedido.objects.filter(codigo_pedido=id).first()
    if orden is None:
        usuario_actual = request.user
        is_super = getattr(usuario_actual, "is_superuser", False) or getattr(
            usuario_actual, "es_superadmin", False
        )
        es_admin = is_super or getattr(usuario_actual, "rol", "") == "admin"
        messages.warning(
            request,
            f"El pedido #{id} ya no existe o fue eliminado automáticamente porque no se completó su pago con comprobante.",
        )
        if es_admin:
            return redirect("pedidos:lista_pedidos_admin")
        if getattr(usuario_actual, "rol", "") == "cliente":
            return redirect("clientes:mis_pedidos")
        return redirect("usuarios:panel")
    verificar_y_cancelar_pedidos_por_vencimiento_correccion_pago(pedido=orden)
    orden.refresh_from_db()
    usuario_actual = request.user
    is_super = getattr(usuario_actual, "is_superuser", False) or getattr(
        usuario_actual, "es_superadmin", False
    )
    es_admin = is_super or usuario_actual.rol == "admin"

    if (
        es_admin
        and orden.estado == Pedido.PENDIENTE
        and not pedido_tiene_pago_recibido(orden)
    ):
        messages.info(
            request,
            "El pedido no está disponible para gestión hasta que se registre contraentrega o se reciba un comprobante válido.",
        )
        return redirect("pedidos:lista_pedidos_admin")

    cliente_dueno = orden.usuario_id == usuario_actual.pk or (
        orden.cliente is not None
        and orden.cliente.usuario_id is not None
        and orden.cliente.usuario_id == usuario_actual.pk
    )
    perfil_conductor = (
        usuario_actual.conductor_profile if usuario_actual.rol == "conductor" else None
    )
    conductor_asignado = bool(
        orden.conductor_usuario_legacy_id == usuario_actual.pk
        or (
            perfil_conductor is not None
            and (
                orden.conductor_id == perfil_conductor.pk
                or orden.entregas.filter(conductor_id=perfil_conductor.pk).exists()
            )
        )
    )

    if not es_admin:
        if usuario_actual.rol == "cliente" and not cliente_dueno:
            ip = obtener_ip(request)
            registrar_warning(ip)
            registrar_evento(
                request,
                "role_violation",
                gravedad="high",
                detalles={
                    "causa": "ver_pedido_ajeno",
                    "codigo_pedido": orden.codigo_pedido,
                    "rol_usuario": "cliente",
                    "cliente_pedido_id": orden.cliente_id,
                },
            )
            return _respuesta_no_autorizada(
                request,
                detalles={
                    "rol_requerido": ["admin"],
                    "permiso_alternativo": "propietario del pedido",
                    "codigo_pedido": orden.codigo_pedido,
                },
            )
        if usuario_actual.rol == "conductor" and not conductor_asignado:
            ip = obtener_ip(request)
            registrar_warning(ip)
            registrar_evento(
                request,
                "role_violation",
                gravedad="high",
                detalles={
                    "causa": "conductor_ver_pedido_no_asignado",
                    "codigo_pedido": orden.codigo_pedido,
                    "rol_usuario": "conductor",
                },
            )
            return _respuesta_no_autorizada(
                request,
                detalles={
                    "rol_requerido": ["admin"],
                    "permiso_alternativo": "conductor asignado al pedido",
                    "codigo_pedido": orden.codigo_pedido,
                },
            )
        if usuario_actual.rol not in ("admin", "cliente", "conductor"):
            ip = obtener_ip(request)
            registrar_warning(ip)
            registrar_evento(
                request,
                "role_violation",
                gravedad="high",
                detalles={
                    "causa": "rol_no_autorizado_ver_pedido",
                    "codigo_pedido": orden.codigo_pedido,
                    "rol_usuario": usuario_actual.rol,
                },
            )
            return _respuesta_no_autorizada(
                request,
                detalles={
                    "rol_requerido": ["admin", "cliente", "conductor"],
                    "rol_usuario": usuario_actual.rol,
                },
            )

    entregas_del_rol = orden.entregas.all()
    if usuario_actual.rol == "conductor" and not es_admin:
        filtro_conductor = Q(conductor_usuario_id=usuario_actual.pk)
        if perfil_conductor is not None:
            filtro_conductor |= Q(conductor_id=perfil_conductor.pk)
        entregas_del_rol = entregas_del_rol.filter(filtro_conductor)
    entrega = (
        entregas_del_rol.select_related(
            "conductor__usuario",
            "vehiculo",
            "confirmado_salida_por",
            "entregado_por",
        ).first()
    )
    conductor_usuario = (
        (entrega.conductor.usuario if entrega and entrega.conductor else None)
        or orden.conductor_usuario
    )
    vehiculo = (entrega.vehiculo if entrega else None) or orden.vehiculo_asignado_actual
    if request.method == "GET" and request.GET.get("imprimir") == "1":
        respuesta = render(
            request,
            "pedidos/orden_imprimible.html",
            {
                "orden": orden,
                "cliente": orden.cliente_usuario,
                "entrega": entrega,
                "conductor": conductor_usuario,
                "vehiculo": vehiculo,
                "pago": orden.pago_actual,
                "materiales": orden.detalles.select_related("material__unidad_medida"),
                "estado": orden.estado_admin_display if es_admin else orden.estado_gestion_display,
            },
        )
        respuesta["Cache-Control"] = "private, no-store"
        return respuesta

    transporte_asignado = bool(
        (
            entrega
            and (entrega.conductor_id or entrega.conductor_usuario_id)
            and entrega.vehiculo_id
        )
        or (
            (orden.conductor_id or orden.conductor_usuario_legacy_id)
            and orden.vehiculo_asignado_actual
        )
        or orden.estado == Pedido.EN_RUTA
    )

    if request.method == "POST":
        accion = request.POST.get("accion")
        if accion in ("agregar_transporte_complementario", "quitar_transporte_complementario"):
            if not es_admin:
                return _respuesta_no_autorizada(request)
            try:
                apoyo = cambiar_transporte_complementario(
                    orden,
                    quitar=accion == "quitar_transporte_complementario",
                    conductor_id=request.POST.get("conductor_complementario") or None,
                    vehiculo_id=request.POST.get("vehiculo_complementario") or None,
                    entrega_id=request.POST.get("entrega_complementaria_id") or None,
                )
            except (TypeError, ValueError):
                messages.error(request, "Selecciona un conductor y un vehículo válidos.")
            except ValidationError as exc:
                _mensajes_error(request, exc)
            else:
                cambio = "retirado" if accion == "quitar_transporte_complementario" else "asignado"
                registrar_actividad(request, "editar", "pedido", orden.pk, f"Transporte complementario {cambio}: envío #{apoyo.pk}.")
                messages.success(request, f"Transporte complementario {cambio}.")
            return redirect("pedidos:ver_pedido_admin", id=orden.pk)

        if usuario_actual.rol == "conductor" and not es_admin:
            if accion in ("iniciar_ruta", "confirmar", "cancelar") and not conductor_asignado:
                ip = obtener_ip(request)
                registrar_warning(ip)
                registrar_evento(
                    request,
                    "role_violation",
                    gravedad="high",
                    detalles={
                        "causa": "conductor_modificar_pedido_no_asignado",
                        "codigo_pedido": orden.codigo_pedido,
                        "accion": accion,
                    },
                )
                return _respuesta_no_autorizada(
                    request,
                    detalles={
                        "rol_requerido": ["admin"],
                        "permiso_alternativo": "conductor asignado",
                        "codigo_pedido": orden.codigo_pedido,
                    },
                )
            if accion == "iniciar_ruta":
                try:
                    confirmar_preparacion_e_iniciar_ruta(entrega or orden, request.user)
                    registrar_actividad(
                        request,
                        "iniciar_entrega",
                        "pedidos",
                        orden.codigo_pedido,
                        f"Conductor {request.user.username} confirmó preparación e inició ruta del pedido #{orden.codigo_pedido}",
                    )
                    messages.success(
                        request,
                        f"Preparación confirmada. El pedido #{orden.codigo_pedido} está ahora «En Ruta».",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

            if accion == "confirmar":
                observacion = request.POST.get("observacion", "").strip()[:2000]
                try:
                    marcar_pedido_entregado(entrega or orden, request.user, observacion=observacion)
                    registrar_actividad(
                        request,
                        "confirmar_entrega",
                        "pedidos",
                        orden.codigo_pedido,
                        "Conductor confirmó entrega exitosa"
                        + (f". Observación: {observacion}" if observacion else ""),
                    )
                    messages.success(
                        request,
                        f"¡Entrega del pedido #{orden.codigo_pedido} confirmada con éxito!",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("usuarios:panel")

            elif accion == "cancelar":
                motivo = request.POST.get("motivo", "").strip()
                try:
                    cancelar_envio_pedido(orden, request.user, motivo=motivo)
                    registrar_actividad(
                        request,
                        "cancelar_entrega",
                        "pedidos",
                        orden.codigo_pedido,
                        f"Conductor canceló la entrega: {motivo}",
                    )
                    messages.warning(
                        request, f"Entrega del pedido #{orden.codigo_pedido} cancelada."
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
                return redirect("usuarios:panel")

        elif usuario_actual.rol == "cliente" and cliente_dueno and not es_admin:
            if accion == "cancelar":
                motivo = request.POST.get("motivo", "").strip()
                if orden.estado != Pedido.PENDIENTE:
                    messages.error(request, "Solo se pueden cancelar pedidos en estado pendiente.")
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
                db_alias = "remota" if debe_usar_bd_remota() else "default"
                try:
                    cancelar_envio_pedido(orden, request.user, motivo=motivo, using=db_alias)
                    registrar_actividad(
                        request,
                        "cancelar_pedido",
                        "pedidos",
                        orden.codigo_pedido,
                        f"Cliente canceló el pedido #{orden.codigo_pedido}. Motivo: {motivo}",
                    )
                    messages.warning(
                        request,
                        f"El pedido #{orden.codigo_pedido} ha sido cancelado.",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

        elif es_admin:
            if accion == "asignar_transporte":
                if transporte_asignado:
                    messages.error(
                        request,
                        "Este pedido ya tiene conductor y vehículo asignados; la asignación no se puede modificar.",
                    )
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

                if not orden.puede_despacharse:
                    messages.error(
                        request,
                        "No se puede asignar conductor ni vehículo porque el pago del pedido aún no ha sido aprobado.",
                    )
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

                conductor_id = request.POST.get("conductor")
                vehiculo_id = request.POST.get("vehiculo")
                if not conductor_id:
                    messages.error(request, "Por favor selecciona un conductor disponible.")
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)
                if not vehiculo_id:
                    usuario_cond_tmp = Usuario.objects.filter(pk=conductor_id, rol="conductor").first()
                    perfil_tmp = getattr(usuario_cond_tmp, "perfil_conductor", None) if usuario_cond_tmp else None
                    veh_actual = (
                        obtener_vehiculo_activo_conductor(
                            perfil_tmp, db_alias=orden._state.db or "default", excluir_pedido_id=orden.pk
                        )
                        if perfil_tmp
                        else None
                    )
                    if veh_actual:
                        vehiculo_id = veh_actual.pk
                if not vehiculo_id:
                    messages.error(request, "Por favor selecciona un vehículo disponible.")
                    return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

                try:
                    entrega_asig = asignar_conductor_y_vehiculo(
                        orden,
                        conductor_id,
                        vehiculo_id,
                        usuario_admin=request.user,
                    )
                    usuario_conductor = entrega_asig.conductor.usuario
                    vehiculo_bloqueado = entrega_asig.vehiculo
                    registrar_actividad(
                        request,
                        "editar",
                        "entrega",
                        entrega_asig.id_entrega,
                        f"Envío de pedido #{orden.codigo_pedido} asignado a {usuario_conductor.nombre_mostrar} con vehículo {vehiculo_bloqueado.placa}",
                    )
                    messages.success(
                        request,
                        f"Conductor {usuario_conductor.nombre_mostrar} y vehículo {vehiculo_bloqueado.placa} asignados correctamente al pedido #{orden.codigo_pedido}. "
                        f"El pedido autorizado para despacho ya fue enviado al panel del conductor.",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

            if accion == "iniciar_ruta":
                try:
                    confirmar_preparacion_e_iniciar_ruta(orden, request.user)
                    registrar_actividad(
                        request,
                        "iniciar_entrega",
                        "pedidos",
                        orden.codigo_pedido,
                        f"Administrador {request.user.username} confirmó preparación e inició ruta del pedido #{orden.codigo_pedido}",
                    )
                    messages.success(
                        request,
                        f"Preparación confirmada e inicio de ruta registrado para el pedido #{orden.codigo_pedido}.",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

            if accion == "confirmar":
                messages.error(
                    request,
                    "Solo el conductor asignado puede confirmar que la entrega fue completada.",
                )
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

            if accion == "cancelar":
                motivo = request.POST.get("motivo", "").strip()
                try:
                    cancelar_envio_pedido(orden, request.user, motivo=motivo)
                    registrar_actividad(
                        request,
                        "cancelar_entrega",
                        "pedidos",
                        orden.codigo_pedido,
                        f"Administrador canceló el envío del pedido #{orden.codigo_pedido}. Motivo: {motivo}",
                    )
                    messages.warning(
                        request,
                        f"El envío del pedido #{orden.codigo_pedido} fue cancelado.",
                    )
                except ValidationError as exc:
                    _mensajes_error(request, exc)
                return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

            messages.error(
                request,
                "No se permiten cambios manuales de estado. El pedido debe avanzar por su flujo de pago y despacho.",
            )
            return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

    entrega = (
        entregas_del_rol.select_related(
            "conductor__usuario",
            "vehiculo",
            "confirmado_salida_por",
            "entregado_por",
        ).first()
    )
    conductor_usuario = (
        (entrega.conductor.usuario if entrega and entrega.conductor else None)
        or orden.conductor_usuario
    )
    vehiculo = entrega.vehiculo if entrega else None
    transporte_asignado = bool(
        orden.transporte_asignado or orden.estado == Pedido.EN_RUTA
    )
    es_cliente = usuario_actual.rol == "cliente" and not es_admin
    novedades_entrega = list(
        entrega.novedades.select_related("reportado_por").order_by("-fecha_generada")
    ) if entrega and not es_cliente else []
    registros_logisticos = Historial.objects.filter(
        Q(modulo__in=["pedido", "pedidos"], elemento_id=str(orden.codigo_pedido))
        | Q(modulo__in=["entrega", "envio", "envíos"], elemento_id=str(entrega.pk if entrega else -1))
    ).select_related("usuario")
    if es_cliente:
        registros_logisticos = registros_logisticos.filter(descripcion__startswith="Entrega reagendada")
    eventos_logisticos = [
        {
            "fecha": registro.fecha_hora or registro.fecha,
            "titulo": "Cambio logístico",
            "descripcion": registro.descripcion,
            "usuario": registro.usuario,
            "tipo": "cambio",
        }
        for registro in registros_logisticos
    ]
    eventos_logisticos.extend(
        {
            "fecha": novedad.fecha_generada,
            "titulo": f"Novedad: {novedad.get_tipo_display()}",
            "descripcion": novedad.descripcion,
            "usuario": novedad.reportado_por,
            "tipo": "novedad",
            "solucion": novedad.solucion,
            "evidencia": novedad.evidencia,
        }
        for novedad in novedades_entrega
    )
    eventos_logisticos.sort(key=lambda evento: evento["fecha"], reverse=True)
    pago = orden.pago_actual

    conductores_disponibles = []
    vehiculos_disponibles = []
    puede_asignar_transporte = bool(
        es_admin
        and orden.puede_despacharse
        and not transporte_asignado
        and orden.estado not in (Pedido.EN_RUTA, Pedido.ENTREGADO, Pedido.CANCELADO)
    )
    if es_admin and orden.estado not in (Pedido.EN_RUTA, Pedido.ENTREGADO, Pedido.CANCELADO):
        conductores_disponibles, vehiculos_disponibles = _obtener_recursos_transporte_para_pedido(orden)

    complementos = list(
        orden.entregas.filter(es_complementaria=True)
        .exclude(estado="cancelado")
        .select_related("conductor__usuario", "vehiculo")
        .order_by("pk")
    )
    puede_editar_complemento = bool(
        es_admin and entrega and entrega.conductor_id and entrega.vehiculo_id
        and orden.estado in (Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO) and orden.puede_despacharse
    )
    conductores_complemento, vehiculos_complemento = (), ()
    if puede_editar_complemento:
        # Las páginas GET pueden leer desde el espejo SQLite, que puede ir retrasado
        # frente a Neon. La disponibilidad de transporte debe salir de la BD activa.
        alias_transporte = "remota" if debe_usar_bd_remota() else (orden._state.db or "default")
        libres, disponibles = recursos_transporte_complementario(alias_transporte)
        # Excluir explícitamente los recursos ya asignados a este pedido. Además de
        # evitar duplicados, esto protege la interfaz si el espejo local y Neon
        # todavía difieren durante una sincronización.
        conductores_ya_asignados = [c.conductor_id for c in complementos if c.conductor_id]
        vehiculos_ya_asignados = [c.vehiculo_id for c in complementos if c.vehiculo_id]
        if conductores_ya_asignados:
            libres = libres.exclude(pk__in=conductores_ya_asignados)
        if vehiculos_ya_asignados:
            disponibles = disponibles.exclude(pk__in=vehiculos_ya_asignados)
        conductores_complemento = list(libres.select_related("usuario").order_by("usuario__nombres", "usuario__apellidos"))
        vehiculos_complemento = list(disponibles.order_by("placa"))

    context = {
        "orden": orden,
        "entrega": entrega,
        "conductor_usuario": conductor_usuario,
        "vehiculo": vehiculo,
        "transporte_asignado": transporte_asignado,
        "pago": pago,
        "eventos_logisticos": eventos_logisticos,
        "conductores_disponibles": conductores_disponibles,
        "vehiculos_disponibles": vehiculos_disponibles,
        "puede_asignar_transporte": puede_asignar_transporte,
        "complementos": complementos,
        "puede_editar_complemento": puede_editar_complemento,
        "conductores_complemento": conductores_complemento,
        "vehiculos_complemento": vehiculos_complemento,
        "puede_iniciar_ruta": (
            usuario_actual.rol == "conductor"
            and conductor_asignado
            and orden.estado in (Pedido.VEHICULO_ASIGNADO, Pedido.AUTORIZADO_DESPACHO)
            and orden.puede_despacharse
            and entrega is not None
            and bool(entrega.conductor_id and entrega.vehiculo_id)
        ),
        "puede_confirmar_entrega": (
            usuario_actual.rol == "conductor"
            and conductor_asignado
            and orden.estado == Pedido.EN_RUTA
        ),
    }
    return render(request, "pedidos/detalle.html", context)


@admin_required
def crear_entrega(request, orden_id):
    alias = router.db_for_write(Pedido) or "default"
    orden = get_object_or_404(
        Pedido.objects.using(alias).select_related("usuario", "cliente__usuario", "pago", "conductor"),
        codigo_pedido=orden_id,
    )

    entrega_existente = orden.entregas.using(alias).first()
    transporte_asignado = entrega_existente and entrega_existente.conductor_id and entrega_existente.vehiculo_id
    if transporte_asignado or orden.estado in (Pedido.VEHICULO_ASIGNADO, Pedido.EN_RUTA, Pedido.ENTREGADO, Pedido.CANCELADO):
        messages.warning(
            request,
            "Este pedido ya cuenta con conductor y vehículo asignados; la asignación no se puede modificar.",
        )
        return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

    if not orden.puede_despacharse:
        messages.error(
            request,
            "Este pedido no cuenta con un pago aprobado ni cumple las condiciones comerciales para despacho.",
        )
        return redirect("pedidos:ver_pedido_admin", id=orden.codigo_pedido)

    conductor_id = vehiculo_id = ""
    if request.method == "POST":
        conductor_id = request.POST.get("conductor")
        vehiculo_id = request.POST.get("vehiculo")

        if not vehiculo_id and conductor_id and conductor_id.isdecimal():
            usuario_cond_tmp = Usuario.objects.using(alias).filter(pk=conductor_id, rol="conductor").first()
            perfil_tmp = getattr(usuario_cond_tmp, "perfil_conductor", None) if usuario_cond_tmp else None
            veh_actual = perfil_tmp.vehiculo_actual if perfil_tmp else None
            if veh_actual:
                vehiculo_id = veh_actual.pk

        try:
            entrega = asignar_conductor_y_vehiculo(
                orden,
                conductor_id,
                vehiculo_id,
                usuario_admin=request.user,
            )
        except ValidationError as exc:
            _mensajes_error(request, exc)
        else:
            usuario_conductor = entrega.conductor.usuario
            vehiculo_bloqueado = entrega.vehiculo
            registrar_actividad(
                request,
                "editar",
                "entrega",
                entrega.id_entrega,
                f"Envío de pedido #{orden.codigo_pedido} asignado a {usuario_conductor.nombre_mostrar} con vehículo {vehiculo_bloqueado.placa}",
            )

            messages.success(
                request,
                f"Envío del pedido #{orden.codigo_pedido} asignado correctamente a {usuario_conductor.nombre_mostrar} "
                f"con vehículo {vehiculo_bloqueado.placa}. Queda en estado «Vehículo Asignado» listo para preparación e inicio de ruta.",
            )
            return redirect("pedidos:lista_entregas_admin")

    conductores, vehiculos = _obtener_recursos_transporte_para_pedido(orden)
    context = {
        "orden": orden,
        "conductores": conductores,
        "vehiculos": vehiculos,
        "detalles": orden.detalles.using(alias).select_related("material"),
        "conductor_seleccionado": conductor_id or str(getattr(orden.conductor, "usuario_id", None) or ""),
        "vehiculo_seleccionado": vehiculo_id or str(getattr(entrega_existente, "vehiculo_id", None) or ""),
    }
    return render(request, "pedidos/asignar_entrega.html", context, status=400 if request.method == "POST" else 200)



@admin_required
@require_POST
def eliminar_orden(request, id):
    orden = get_object_or_404(Pedido, codigo_pedido=id)
    order_id = orden.codigo_pedido
    db_alias = orden._state.db or ("remota" if debe_usar_bd_remota() else "default")

    try:
        with transaction.atomic(using=db_alias):
            orden = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(pk=orden.pk)
            if orden.estado not in (Pedido.ENTREGADO, Pedido.CANCELADO):
                revertir_stock_pedido(orden, request.user, "Eliminación", using=db_alias)
            liberar_vehiculo_pedido(orden)
            orden.estado = Pedido.CANCELADO
            orden.save(using=db_alias, update_fields=["estado"])
    except DatabaseError as exc:
        logger.error("Error BD al limpiar pedido %s: %s", order_id, exc)
        messages.error(request, "No fue posible eliminar el pedido por un error de base de datos.")
        return redirect("pedidos:lista_pedidos_admin")
    except Exception as exc:
        logger.error("Error limpiando pedido %s: %s", order_id, exc, exc_info=True)
        messages.error(request, "No fue posible preparar el pedido para su eliminación.")
        return redirect("pedidos:lista_pedidos_admin")

    registrar_actividad(
        request,
        "desactivar",
        "pedidos",
        order_id,
        f"Pedido #{order_id} cancelado / inhabilitado por admin (sin eliminación física)",
    )
    messages.success(request, f"Pedido #{order_id} cancelado e inhabilitado correctamente.")
    return redirect("pedidos:lista_pedidos_admin")


# ========== Solicitudes (gestion_pedidos) ==========

def _crear_solicitud_pedido(usuario, items, descuento):
    with transaction.atomic():
        pedido = SolicitudPedido.objects.create(
            cliente=usuario, descuento=descuento, estado="pendiente"
        )

        bruto = Decimal("0")
        for material_id, cantidad in items:
            material = MaterialConstruccion.objects.filter(pk=material_id).first()
            if material is None:
                raise ValueError("Uno de los materiales seleccionados no existe.")
            if not material.activo or material.estado != "activo":
                raise ValueError(
                    f"El material {material.nombre} está desactivado y no puede agregarse al pedido."
                )
            stock_obj = select_for_update_if_supported(Stock.objects, "default").filter(
                material=material
            ).first()
            if stock_obj is None:
                raise ValueError("Uno de los materiales no tiene inventario.")

            if stock_obj.cantidad_actual < cantidad:
                raise ValueError(
                    f"Stock insuficiente para {material.nombre}. Disponible: {stock_obj.cantidad_actual}"
                )

            stock_obj.cantidad_actual -= cantidad
            stock_obj.save()

            DetalleSolicitudPedido.objects.create(
                pedido=pedido, material=material, cantidad=cantidad
            )
            bruto += material.precio * cantidad

        if descuento > bruto:
            raise ValueError("El descuento no puede superar el subtotal del pedido.")

    return pedido


@role_required(["admin", "cliente"])

@login_required
@transaction.atomic
def crear_pedido(request):
    # Los clientes deben usar el flujo de pedidos del panel cliente, que los
    # lleva al registro del método de pago y del comprobante.
    if request.user.rol == "cliente":
        return redirect("clientes:crear_pedido")

    materiales = MaterialConstruccion.objects.filter(activo=True, estado="activo")

    if request.method == "POST":
        materiales_ids = request.POST.getlist("materiales[]")
        cantidades = request.POST.getlist("cantidades[]")

        if (
            not materiales_ids
            or len(materiales_ids) > 50
            or len(materiales_ids) != len(cantidades)
        ):
            messages.error(request, "El pedido debe incluir entre 1 y 50 líneas válidas.")
            context = {"materiales": materiales}
            return render(request, "pedidos/crear_pedido.html", context)

        items = []
        vistos = set()
        try:
            for material_id, cantidad_raw in zip(materiales_ids, cantidades, strict=True):
                if (
                    not material_id.isdecimal()
                    or not cantidad_raw.isdecimal()
                ):
                    raise ValueError("El formulario contiene materiales o cantidades inválidos.")
                material_pk = int(material_id)
                if material_pk in vistos:
                    raise ValueError("El formulario contiene materiales o cantidades inválidos.")
                cantidad = int(cantidad_raw)
                if not 1 <= cantidad <= 100000:
                    raise ValueError("Cada cantidad debe estar entre 1 y 100000.")
                vistos.add(material_pk)
                items.append((material_pk, cantidad))

            descuento = Decimal(request.POST.get("descuento", "0"))
            if not descuento.is_finite() or descuento < 0:
                raise ValueError("El descuento debe ser un monto válido no negativo.")
            if (
                descuento > Decimal("99999999.99")
                or descuento != descuento.quantize(Decimal("0.01"))
            ):
                raise ValueError("El descuento debe tener como máximo dos decimales.")
            if descuento and request.user.rol != "admin":
                raise ValueError("Solo un administrador puede aplicar un descuento.")

            pedido = _crear_solicitud_pedido(request.user, items, descuento)
            messages.success(request, f"Solicitud #{pedido.id} creada exitosamente.")
            return redirect("pedidos:lista_solicitudes")

        except (InvalidOperation, ValueError) as exc:
            messages.error(request, str(exc))

    context = {"materiales": materiales}
    return render(request, "pedidos/crear_pedido.html", context)


@login_required
def listar_pedidos(request):
    if request.user.rol == "admin":
        pedidos = SolicitudPedido.objects.all()
    else:
        pedidos = SolicitudPedido.objects.filter(cliente=request.user)

    context = {"pedidos": pedidos}
    return render(request, "pedidos/listar_pedidos.html", context)


@login_required
def detalle_pedido(request, pk):
    pedido = get_object_or_404(SolicitudPedido, pk=pk)

    if request.user.rol != "admin" and pedido.cliente != request.user:
        messages.error(request, "No tiene permisos para ver esta solicitud.")
        return redirect("pedidos:lista_solicitudes")

    context = {"pedido": pedido}
    return render(request, "pedidos/detalle_pedido.html", context)


@admin_required
@require_POST
@transaction.atomic
def aprobar_pedido(request, pk):
    pedido = get_object_or_404(SolicitudPedido.objects.select_for_update(), pk=pk)
    if pedido.puede_transicionar("aprobado") and pedido.estado != "aprobado":
        pedido.transicionar("aprobado")
        pedido.save()
        messages.success(request, f"Solicitud #{pedido.id} aprobada.")
    else:
        messages.warning(request, "Solo se pueden aprobar solicitudes en estado pendiente.")

    return redirect("pedidos:detalle_solicitud", pk=pk)


@admin_required
@require_POST
@transaction.atomic
def cancelar_pedido(request, pk):
    pedido = get_object_or_404(SolicitudPedido.objects.select_for_update(), pk=pk)
    if pedido.puede_transicionar("cancelado") and pedido.estado != "cancelado":
        for detalle in pedido.detalles.all():
            stock_obj = select_for_update_if_supported(Stock.objects, "default").get(
                material=detalle.material
            )
            stock_obj.cantidad_actual += detalle.cantidad
            stock_obj.save()

        pedido.transicionar("cancelado")
        pedido.save()
        messages.success(request, f"Solicitud #{pedido.id} cancelada y stock devuelto.")
    else:
        messages.warning(request, "Esta solicitud no puede ser cancelada.")

    return redirect("pedidos:detalle_solicitud", pk=pk)


@login_required
def estado_pedido_api(request, id):
    orden = get_object_or_404(Pedido, codigo_pedido=id)
    usuario_actual = request.user
    is_super = getattr(usuario_actual, "is_superuser", False) or getattr(
        usuario_actual, "es_superadmin", False
    )
    es_admin = is_super or getattr(usuario_actual, "rol", "") == "admin"
    cliente_dueno = (orden.usuario_id == usuario_actual.pk) or (
        orden.cliente is not None and orden.cliente.usuario_id == usuario_actual.pk
    )
    perfil_conductor = (
        getattr(usuario_actual, "conductor_profile", None)
        if getattr(usuario_actual, "rol", "") == "conductor"
        else None
    )
    conductor_asignado = bool(
        orden.conductor_usuario_legacy_id == usuario_actual.pk
        or (
            perfil_conductor is not None
            and (
                orden.conductor_id == perfil_conductor.pk
                or orden.entregas.filter(conductor_id=perfil_conductor.pk).exists()
            )
        )
    )

    if not (es_admin or cliente_dueno or conductor_asignado):
        return JsonResponse({"error": "No autorizado"}, status=403)

    verificar_y_cancelar_pedidos_por_vencimiento_correccion_pago(pedido=orden)
    orden.refresh_from_db()
    entrega = orden.entregas.select_related("conductor__usuario", "vehiculo").first()
    conductor_usuario = (
        (entrega.conductor.usuario if entrega and entrega.conductor else None)
        or orden.conductor_usuario
    )
    vehiculo = entrega.vehiculo if entrega else None
    pago = orden.pago_actual

    data = {
        "codigo_pedido": orden.codigo_pedido,
        "estado": orden.estado,
        "estado_display": (
            orden.estado_admin_display if es_admin else orden.estado_gestion_display
        ),
        "estado_logistico_display": orden.estado_logistico_display,
        "transporte_asignado": bool(
            orden.transporte_asignado or orden.estado == Pedido.EN_RUTA
        ),
        "requiere_correccion_pago": orden.requiere_correccion_pago,
        "fecha_solicitud": (
            orden.fecha_solicitud.strftime("%d/%m/%Y %I:%M %p") if orden.fecha_solicitud else ""
        ),
        "pago": {
            "existe": bool(pago),
            "estado": pago.estado if pago else None,
            "estado_display": pago.estado_gestion_display if pago else "Sin registrar",
            "requiere_correccion": pago.requiere_correccion if pago else False,
            "metodo": pago.metodo if pago else "",
            "metodo_display": pago.get_metodo_display() if pago else "",
            "fecha_revision": (
                pago.fecha_revision.strftime("%d/%m/%Y %I:%M %p")
                if (pago and pago.fecha_revision)
                else ""
            ),
        },
        "logistica": {
            "fecha_toma_entrega": (
                orden.fecha_toma_entrega.strftime("%d/%m/%Y %I:%M %p")
                if orden.fecha_toma_entrega
                else ""
            ),
            "fecha_entrega_real": (
                orden.fecha_entrega_real.strftime("%d/%m/%Y %I:%M %p")
                if orden.fecha_entrega_real
                else ""
            ),
            "conductor": (
                f"{conductor_usuario.nombres} {conductor_usuario.apellidos}"
                if conductor_usuario
                else None
            ),
            "conductor_telefono": (
                getattr(conductor_usuario, "telefono", "") if conductor_usuario else ""
            ),
            "vehiculo_placa": vehiculo.placa if vehiculo else None,
            "vehiculo_desc": (
                f"{vehiculo.marca} {vehiculo.modelo}" if vehiculo else None
            ),
        },
    }
    return JsonResponse(data)


from apps.pedidos.views_pagos import *  # noqa: F401,F403

