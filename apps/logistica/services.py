import logging
from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from apps.logistica.models import ConductorVehiculo, Entrega, Novedad, Vehiculo
from apps.pagos.models import Pago
from apps.pedidos.models import Pedido
from apps.pedidos.utils import liberar_vehiculo_pedido, reservar_stock_pedido, revertir_stock_pedido
from apps.usuarios.models import Conductor, Notificacion, Usuario
from config.db_utils import select_for_update_if_supported

logger = logging.getLogger(__name__)

ESTADOS_ENTREGA_ACTIVA = ("pendiente", "en_ruta")


def recursos_transporte_complementario(alias):
    activas = Entrega.objects.using(alias).filter(estado__in=ESTADOS_ENTREGA_ACTIVA).exclude(
        pedido__estado__in=(Pedido.ENTREGADO, Pedido.CANCELADO)
    )
    reservas = ConductorVehiculo.objects.using(alias).filter(fecha_fin__isnull=True)
    pedidos_comprometidos = Pedido.objects.using(alias).filter(
        estado__in=(Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO, Pedido.EN_RUTA)
    )
    conductores = (
        Conductor.objects.using(alias).filter(estado="activo", usuario__is_active=True, usuario__estado="activo")
        .exclude(pk__in=activas.filter(conductor_id__isnull=False).values("conductor_id"))
        .exclude(usuario_id__in=activas.filter(conductor_usuario_id__isnull=False).values("conductor_usuario_id"))
        .exclude(pk__in=reservas.values("conductor_id"))
        .exclude(pk__in=pedidos_comprometidos.filter(conductor_id__isnull=False).values("conductor_id"))
        .exclude(usuario_id__in=pedidos_comprometidos.filter(
            conductor_usuario_legacy_id__isnull=False
        ).values("conductor_usuario_legacy_id"))
    )
    vehiculos = (
        Vehiculo.objects.using(alias).filter(estado="disponible")
        .exclude(pk__in=activas.filter(vehiculo_id__isnull=False).values("vehiculo_id"))
        .exclude(pk__in=reservas.values("vehiculo_id"))
    )
    return conductores, vehiculos


def cambiar_transporte_complementario(
    pedido, *, quitar=False, conductor_id=None, vehiculo_id=None, entrega_id=None
):
    alias = _resolver_db_alias(pedido)
    with transaction.atomic(using=alias):
        orden = select_for_update_if_supported(Pedido.objects.using(alias), alias).get(pk=pedido.pk)
        if orden.estado not in (Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO) or not orden.puede_despacharse:
            raise ValidationError("El transporte complementario se puede modificar antes de iniciar la ruta.")
        envios = orden.entregas.using(alias).filter(estado="pendiente")
        principal = envios.filter(es_complementaria=False, conductor__isnull=False, vehiculo__isnull=False).first()
        if principal is None:
            raise ValidationError("Primero asigna el conductor y vehículo principales.")
        if quitar:
            complementarias = envios.filter(es_complementaria=True)
            if entrega_id:
                complementarias = complementarias.filter(pk=entrega_id)
            complementaria = complementarias.order_by("pk").first()
            if complementaria is None:
                raise ValidationError("El pedido no tiene transporte complementario pendiente.")
            ahora = timezone.now()
            complementaria.transicionar("cancelado")
            complementaria.motivo_cancelacion = "Transporte complementario retirado antes de iniciar la ruta."
            complementaria.save(using=alias, update_fields=["estado", "motivo_cancelacion"])
            _cerrar_asignacion_vehiculo_si_libre(alias, complementaria.vehiculo_id, complementaria.conductor_id, ahora=ahora)
            crear_notificacion_unica(
                complementaria.conductor.usuario, f"Transporte retirado - Pedido #CT-{orden.pk}",
                "Se retiró tu asignación complementaria para este pedido.",
                link=reverse("usuarios:panel_conductor"), using=alias,
            )
            return complementaria
        conductor = select_for_update_if_supported(Conductor.objects.using(alias), alias).filter(pk=conductor_id).first()
        vehiculo = select_for_update_if_supported(Vehiculo.objects.using(alias), alias).filter(pk=vehiculo_id).first()
        conductores_libres, vehiculos_libres = recursos_transporte_complementario(alias)
        if conductor is None or not conductores_libres.filter(pk=conductor.pk).exists():
            raise ValidationError("Selecciona un conductor distinto y completamente disponible.")
        if vehiculo is None or not vehiculos_libres.filter(pk=vehiculo.pk).exists():
            raise ValidationError("Selecciona un vehículo distinto y completamente disponible.")
        try:
            ConductorVehiculo.objects.using(alias).create(conductor=conductor, vehiculo=vehiculo)
        except IntegrityError as exc:
            raise ValidationError("El vehículo acaba de recibir otra asignación. Selecciona otro.") from exc
        complementaria = Entrega.objects.using(alias).create(
            pedido=orden, conductor=conductor, conductor_usuario=conductor.usuario, vehiculo=vehiculo,
            es_complementaria=True, fecha_asignacion=timezone.now(), direccion_entrega=principal.direccion_entrega,
        )
        crear_notificacion_unica(
            conductor.usuario,
            f"Transporte complementario - Pedido #CT-{orden.pk}",
            f"Recoge el vehículo {vehiculo.tipo_vehiculo} de placa {vehiculo.placa}, coordina la carga "
            "del pedido con el equipo de conductores y diríjanse juntos al mismo destino.",
            link=reverse("usuarios:detalle_entrega_conductor", args=[complementaria.pk]), using=alias,
        )
        crear_notificacion_unica(
            principal.conductor.usuario, f"Apoyo de transporte - Pedido #CT-{orden.pk}",
            f"{conductor.usuario.nombre_mostrar} llevará el vehículo {vehiculo.placa}. Coordinen con todo el equipo la carga y la entrega.",
            link=reverse("usuarios:detalle_entrega_conductor", args=[principal.pk]), using=alias,
        )
        otros_conductores = Usuario.objects.using(alias).filter(
            pk__in=envios.filter(conductor__isnull=False)
            .exclude(pk=complementaria.pk)
            .values_list("conductor__usuario_id", flat=True),
            rol="conductor",
            is_active=True,
        ).exclude(pk=principal.conductor.usuario_id)
        for usuario_equipo in otros_conductores:
            crear_notificacion_unica(
                usuario_equipo,
                f"Nuevo transporte agregado - Pedido #CT-{orden.pk}",
                f"{conductor.usuario.nombre_mostrar} se sumó al equipo con el vehículo {vehiculo.placa}. "
                "Coordinen la carga y el viaje con todos los conductores asignados.",
                tipo="info",
                link=reverse("usuarios:panel_conductor"),
                using=alias,
            )
        return complementaria


def _entregas_activas_vehiculo(db_alias, vehiculo_id, *, excluir_entrega_id=None, conductor_id=None):
    qs = (
        Entrega.objects.using(db_alias)
        .filter(vehiculo_id=vehiculo_id, estado__in=ESTADOS_ENTREGA_ACTIVA)
        .exclude(pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO])
    )
    if excluir_entrega_id is not None:
        qs = qs.exclude(pk=excluir_entrega_id)
    if conductor_id is not None:
        qs = qs.filter(conductor_id=conductor_id)
    return qs


def priorizar_vehiculo_habitual(entregas):
    """Mantener el orden de las reservas aunque se complete el primer pedido."""
    inicio = ConductorVehiculo.objects.filter(
        conductor_id=OuterRef("conductor_id"), vehiculo_id=OuterRef("vehiculo_id"),
        fecha_fin__isnull=True,
    ).order_by("fecha_asignacion").values("fecha_asignacion")[:1]
    return entregas.order_by(Coalesce(Subquery(inicio), "fecha_asignacion"), "pk")


def obtener_vehiculo_activo_conductor(conductor_perfil, *, db_alias="default", excluir_pedido_id=None):
    """
    Devuelve el primer vehículo activamente asignado al conductor mientras tenga
    entregas pendientes o en ruta. Si ya terminó todas sus entregas, devuelve None.
    """
    if not conductor_perfil:
        return None
    entregas_qs = (
        Entrega.objects.using(db_alias)
        .filter(
            conductor=conductor_perfil,
            estado__in=ESTADOS_ENTREGA_ACTIVA,
            vehiculo__isnull=False,
        )
        .exclude(pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO])
        .select_related("vehiculo")
    )
    if excluir_pedido_id is not None:
        entregas_qs = entregas_qs.exclude(pedido_id=excluir_pedido_id)

    primera_entrega = priorizar_vehiculo_habitual(entregas_qs).first()
    if primera_entrega and primera_entrega.vehiculo:
        return primera_entrega.vehiculo
    return None


def _vehiculo_asignado(conductor, db_alias):
    activo = obtener_vehiculo_activo_conductor(conductor, db_alias=db_alias)
    if activo:
        return activo
    asignacion = (
        ConductorVehiculo.objects.using(db_alias)
        .filter(conductor=conductor, fecha_fin__isnull=True)
        .select_related("vehiculo")
        .order_by("fecha_asignacion", "pk")
        .first()
    )
    return asignacion.vehiculo if asignacion else None


def _liberar_vehiculos_anteriores(conductor, vehiculo, db_alias, ahora):
    anteriores = ConductorVehiculo.objects.using(db_alias).filter(
        conductor=conductor, fecha_fin__isnull=True
    ).exclude(vehiculo=vehiculo).values_list("vehiculo_id", flat=True)
    for vehiculo_id in list(anteriores):
        _cerrar_asignacion_vehiculo_si_libre(db_alias, vehiculo_id, conductor.pk, ahora=ahora)


def _cerrar_asignacion_vehiculo_si_libre(
    db_alias, vehiculo_id, conductor_id, *, excluir_entrega_id=None, ahora=None
):
    """Cierra solo la relación conductor/vehículo cuando ya no quedan entregas activas."""
    if not vehiculo_id or not conductor_id:
        return
    Conductor.objects.using(db_alias).select_for_update().filter(pk=conductor_id).exists()
    if _entregas_activas_vehiculo(
        db_alias,
        vehiculo_id,
        excluir_entrega_id=excluir_entrega_id,
        conductor_id=conductor_id,
    ).exists():
        return

    fin = ahora or timezone.now()
    ConductorVehiculo.objects.using(db_alias).filter(
        vehiculo_id=vehiculo_id,
        conductor_id=conductor_id,
        fecha_fin__isnull=True,
    ).update(fecha_fin=fin)

    if not _entregas_activas_vehiculo(db_alias, vehiculo_id).exists():
        vehiculo = Vehiculo.objects.using(db_alias).filter(pk=vehiculo_id).first()
        if vehiculo and vehiculo.estado == "en_ruta":
            vehiculo.estado = "disponible"
            vehiculo.save(using=db_alias, update_fields=["estado"])


def _resolver_db_alias(obj=None, using=None):
    if using:
        return using
    if obj is not None and getattr(obj, "_state", None) and obj._state.db:
        return obj._state.db
    return "default"


def _resolver_usuario_en_db(usuario, db_alias="default"):
    if usuario is None or not getattr(usuario, "pk", None):
        return None
    if getattr(usuario, "_state", None) and usuario._state.db == db_alias:
        return usuario
    encontrado = Usuario.objects.using(db_alias).filter(pk=usuario.pk).first()
    if encontrado:
        return encontrado
    if getattr(usuario, "username", None):
        return Usuario.objects.using(db_alias).filter(username=usuario.username).first()
    return None


def notificar_reserva_vehiculo(asignacion):
    """Avisar también cuando administración asigna un vehículo sin pedido."""
    vehiculo = asignacion.vehiculo
    usuario_id = asignacion.conductor.usuario_id
    Notificacion.objects.using(asignacion._state.db).create(
        usuario_id=usuario_id,
        titulo=f"Vehículo asignado · {vehiculo.placa}",
        mensaje=f"Tienes a tu cargo {vehiculo.tipo_vehiculo} {vehiculo.marca} {vehiculo.modelo}, placa {vehiculo.placa}.",
        link=reverse("usuarios:panel_conductor"),
    )
    transaction.on_commit(lambda: cache.delete(f"notif_user_{usuario_id}"), using=asignacion._state.db)


def crear_notificacion_unica(usuario, titulo, mensaje, tipo="info", link=None, using="default"):
    """Crea una notificación para el destinatario garantizando idempotencia por (usuario, titulo)."""
    destinatario = _resolver_usuario_en_db(usuario, db_alias=using)
    if destinatario is None:
        return None

    existente = (
        Notificacion.objects.using(using)
        .filter(usuario=destinatario, titulo=titulo)
        .first()
    )
    if existente:
        return existente

    notif = Notificacion.objects.using(using).create(
        usuario=destinatario,
        titulo=titulo,
        mensaje=mensaje,
        tipo=tipo,
        link=link,
    )
    cache.delete(f"notif_user_{destinatario.pk}")
    return notif


def _obtener_administradores_activos(using="default"):
    return list(
        Usuario.objects.using(using)
        .filter(models_q_admin(), is_active=True)
        .exclude(estado__in=["inactivo", "suspendido"])
        .order_by("id")
    )


def models_q_admin():
    from django.db.models import Q

    return Q(rol="admin") | Q(is_superuser=True)


def notificar_evento_logistico(evento, pedido, actor=None, extra_info="", using=None, event_key=None):
    """
    Dispara notificaciones para Administrador(es) y Cliente (y Conductor cuando aplica)
    según la matriz de eventos del flujo logístico, sin duplicados.
    """
    db_alias = _resolver_db_alias(pedido, using)
    codigo = pedido.codigo_pedido
    cliente_usr = _resolver_usuario_en_db(pedido.cliente_usuario, db_alias=db_alias)
    admins = _obtener_administradores_activos(using=db_alias)

    try:
        link_pedido = reverse("pedidos:ver_pedido_admin", args=[codigo])
    except Exception:
        link_pedido = f"/pedidos/detalle/{codigo}/"

    def notificar_conductores_asignados(titulo, mensaje, tipo="info"):
        ids = Entrega.objects.using(db_alias).filter(
            pedido_id=pedido.pk,
            conductor__isnull=False,
        ).exclude(estado="cancelado").values_list("conductor__usuario_id", flat=True)
        usuarios = Usuario.objects.using(db_alias).filter(
            pk__in=ids, rol="conductor", is_active=True
        ).distinct()
        for conductor_usr in usuarios:
            crear_notificacion_unica(
                conductor_usr, titulo, mensaje, tipo=tipo,
                link=link_pedido, using=db_alias,
            )

    if evento == "pago_aprobado":
        titulo_cliente = f"Pago aprobado - Pedido #CT-{codigo}"
        msg_cliente = (
            f"Tu pago para el pedido #CT-{codigo} fue aprobado. "
            f"El envío ha sido autorizado para despacho."
        )
        if cliente_usr:
            crear_notificacion_unica(
                cliente_usr,
                titulo_cliente,
                msg_cliente,
                tipo="success",
                link=link_pedido,
                using=db_alias,
            )

        titulo_admin = f"Despacho autorizado - Pedido #CT-{codigo}"
        msg_admin = (
            f"El pago del pedido #CT-{codigo} fue aprobado y el envío quedó en "
            f"estado «Autorizado Despacho» listo para asignar conductor y vehículo."
        )
        for adm in admins:
            crear_notificacion_unica(
                adm,
                titulo_admin,
                msg_admin,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )

    elif evento == "vehiculo_asignado":
        titulo_cliente = f"Conductor y vehículo asignados - Pedido #CT-{codigo}"
        msg_cliente = (
            f"Se asignó conductor y vehículo a tu pedido #CT-{codigo}. "
            f"{extra_info}".strip()
        )
        if cliente_usr:
            crear_notificacion_unica(
                cliente_usr,
                titulo_cliente,
                msg_cliente,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )

        titulo_admin = f"Asignación logística registrada - Pedido #CT-{codigo}"
        msg_admin = (
            f"El pedido #CT-{codigo} pasó a «Vehículo Asignado». {extra_info}".strip()
        )
        for adm in admins:
            crear_notificacion_unica(
                adm,
                titulo_admin,
                msg_admin,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )

        conductor_usr = _resolver_usuario_en_db(pedido.conductor_usuario, db_alias=db_alias)
        if conductor_usr and conductor_usr.rol == "conductor":
            titulo_cond = f"Nuevo envío asignado - Pedido #CT-{codigo}"
            msg_cond = (
                f"Tienes asignado el pedido #CT-{codigo} con destino a "
                f"{pedido.direccion_destino}. {extra_info}"
            )
            crear_notificacion_unica(
                conductor_usr,
                titulo_cond,
                msg_cond,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )

    elif evento in {"reasignacion", "fecha_reagendada", "novedad_logistica"}:
        if evento == "reasignacion":
            titulo = f"Actualización logística - Pedido #CT-{codigo} - {timezone.localtime().strftime('%Y%m%d%H%M%S%f')}"
            mensaje = f"Se actualizó la asignación de tu pedido #CT-{codigo}. {extra_info}".strip()
            tipo = "warning"
        elif evento == "fecha_reagendada":
            identificador_evento = event_key or timezone.localtime().strftime("%Y%m%d%H%M%S%f")
            titulo = f"Nueva fecha de entrega - Pedido #CT-{codigo} - {identificador_evento}"
            fecha = pedido.fecha_entrega_programada
            fecha_texto = timezone.localtime(fecha).strftime("%d/%m/%Y %I:%M %p") if fecha else "por confirmar"
            mensaje = f"La entrega del pedido #CT-{codigo} fue reagendada para el {fecha_texto}. {extra_info}".strip()
            tipo = "warning"
        else:
            titulo = f"Novedad logística - Pedido #CT-{codigo} - {timezone.localtime().strftime('%Y%m%d%H%M%S%f')}"
            mensaje = f"Se registró una novedad que puede afectar la entrega del pedido #CT-{codigo}: {extra_info}".strip()
            tipo = "warning"
        if cliente_usr:
            crear_notificacion_unica(cliente_usr, titulo, mensaje, tipo=tipo, link=link_pedido, using=db_alias)

        if evento == "reasignacion":
            conductor_usr = _resolver_usuario_en_db(pedido.conductor_usuario, db_alias=db_alias)
            if conductor_usr and conductor_usr.rol == "conductor":
                crear_notificacion_unica(
                    conductor_usr,
                    f"Envío actualizado - Pedido #CT-{codigo}",
                    f"Tienes una actualización en el pedido #CT-{codigo}. {extra_info}",
                    tipo="info",
                    link=link_pedido,
                    using=db_alias,
                )

    elif evento == "en_ruta":
        nombre_actor = actor.nombre_mostrar if actor and hasattr(actor, "nombre_mostrar") else "El conductor"
        titulo_cliente = f"Pedido en ruta - Pedido #CT-{codigo}"
        msg_cliente = (
            f"Tu pedido #CT-{codigo} ya fue preparado, cargado al vehículo y se encuentra «En Ruta» "
            f"hacia {pedido.direccion_destino}."
        )
        if cliente_usr:
            crear_notificacion_unica(
                cliente_usr,
                titulo_cliente,
                msg_cliente,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )

        titulo_admin = f"Inicio de ruta confirmado - Pedido #CT-{codigo}"
        msg_admin = (
            f"{nombre_actor} confirmó la preparación e inició la ruta del pedido #CT-{codigo} "
            f"hacia {pedido.direccion_destino}."
        )
        for adm in admins:
            crear_notificacion_unica(
                adm,
                titulo_admin,
                msg_admin,
                tipo="info",
                link=link_pedido,
                using=db_alias,
            )
        notificar_conductores_asignados(
            f"Pedido en ruta - Pedido #CT-{codigo}",
            f"El pedido #CT-{codigo} inició la ruta hacia {pedido.direccion_destino}. "
            "Coordina con el otro conductor asignado para realizar juntos la entrega.",
        )

    elif evento == "entregado":
        nombre_actor = actor.nombre_mostrar if actor and hasattr(actor, "nombre_mostrar") else "El conductor"
        titulo_cliente = f"Pedido entregado - Pedido #CT-{codigo}"
        msg_cliente = (
            f"Tu pedido #CT-{codigo} ha sido entregado exitosamente en {pedido.direccion_destino}."
        )
        if cliente_usr:
            crear_notificacion_unica(
                cliente_usr,
                titulo_cliente,
                msg_cliente,
                tipo="success",
                link=link_pedido,
                using=db_alias,
            )

        titulo_admin = f"Entrega completada - Pedido #CT-{codigo}"
        msg_admin = (
            f"{nombre_actor} marcó el pedido #CT-{codigo} como «Entregado»."
        )
        for adm in admins:
            crear_notificacion_unica(
                adm,
                titulo_admin,
                msg_admin,
                tipo="success",
                link=link_pedido,
                using=db_alias,
            )
        notificar_conductores_asignados(
            f"Pedido entregado - Pedido #CT-{codigo}",
            f"El pedido #CT-{codigo} fue marcado como entregado en {pedido.direccion_destino}. "
            "La entrega compartida quedó finalizada para ambos conductores.",
            tipo="success",
        )

    elif evento == "pago_rechazado":
        pago = pedido.pago_actual
        try:
            link_pago = reverse("pagos:detalle_pago", args=[pago.pk]) if pago else link_pedido
        except Exception:
            link_pago = link_pedido
        motivo_txt = (extra_info or (pago.observaciones if pago else "") or "Revisión requerida").strip()
        titulo_cliente = f"Pago rechazado en pedido #CT-{codigo} — Tienes 12 horas para corregir"
        msg_cliente = (
            f"Tu pago o comprobante del pedido #CT-{codigo} no fue aprobado. "
            f"Motivo: {motivo_txt}. "
            f"Tienes un plazo máximo de 12 horas para corregir tu pago o enviar nuevamente el comprobante; "
            f"de lo contrario, o si el nuevo comprobante vuelve a ser rechazado, el pedido se cancelará automáticamente."
        )
        if cliente_usr:
            existente = (
                Notificacion.objects.using(db_alias)
                .filter(usuario=cliente_usr, titulo=titulo_cliente)
                .first()
            )
            if existente:
                existente.mensaje = msg_cliente
                existente.leida = False
                existente.tipo = "warning"
                existente.link = link_pago
                existente.save(using=db_alias, update_fields=["mensaje", "leida", "tipo", "link"])
                cache.delete(f"notif_user_{cliente_usr.pk}")
            else:
                crear_notificacion_unica(
                    cliente_usr,
                    titulo_cliente,
                    msg_cliente,
                    tipo="warning",
                    link=link_pago,
                    using=db_alias,
                )

    elif evento == "comprobante_reenviado":
        pago = pedido.pago_actual
        try:
            link_pago = reverse("pagos:detalle_pago", args=[pago.pk]) if pago else link_pedido
        except Exception:
            link_pago = link_pedido
        nombre_cliente = (
            cliente_usr.nombre_mostrar
            if cliente_usr and hasattr(cliente_usr, "nombre_mostrar")
            else "El cliente"
        )
        titulo_admin = f"Pago corregido · Nuevo comprobante enviado - Pedido #CT-{codigo}"
        msg_admin = (
            f"{nombre_cliente} corrigió el pago y cargó un nuevo comprobante para el pedido #CT-{codigo}. "
            f"Queda pendiente de revisión administrativa."
        )
        ahora = timezone.now()
        for adm in admins:
            existente = (
                Notificacion.objects.using(db_alias)
                .filter(usuario=adm, titulo__icontains=f"Pedido #CT-{codigo}")
                .filter(titulo__icontains="comprobante")
                .first()
            )
            if existente:
                existente.titulo = titulo_admin
                existente.mensaje = msg_admin
                existente.leida = False
                existente.tipo = "warning"
                existente.link = link_pago
                existente.fecha = ahora
                existente.save(
                    using=db_alias,
                    update_fields=["titulo", "mensaje", "leida", "tipo", "link", "fecha"],
                )
                cache.delete(f"notif_user_{adm.pk}")
            else:
                crear_notificacion_unica(
                    adm,
                    titulo_admin,
                    msg_admin,
                    tipo="warning",
                    link=link_pago,
                    using=db_alias,
                )

    elif evento == "pedido_cancelado":
        motivo_txt = (extra_info or pedido.motivo_cancelacion_display or "Cancelado").strip()
        titulo_cliente = f"Pedido cancelado - Pedido #CT-{codigo}"
        msg_cliente = (
            f"El pedido #CT-{codigo} ha sido cancelado. Motivo: {motivo_txt}."
        )
        if cliente_usr:
            crear_notificacion_unica(
                cliente_usr,
                titulo_cliente,
                msg_cliente,
                tipo="danger",
                link=link_pedido,
                using=db_alias,
            )


def validar_integridad_pedido_y_pago_para_despacho(
    pedido,
    pago=None,
    exigir_detalles=True,
    using=None,
):
    """
    Valida en el backend la integridad comercial y financiera antes de aprobar un pago
    o autorizar un pedido para despacho:
    - Que el pedido exista y no esté cancelado.
    - Que tenga productos asociados con cantidades > 0 y precios/subtotales coherentes.
    - Que el total del pedido sea > 0 y coincida con productos, envío, impuestos y descuentos.
    - Que el pago exista, su método sea válido, adjunte comprobante cuando aplica,
      y su importe coincida con el total del pedido.
    """
    if pedido is None or not getattr(pedido, "pk", None):
        raise ValidationError("El pedido especificado no existe.")

    db_alias = _resolver_db_alias(pedido, using)

    if pedido.estado == Pedido.CANCELADO:
        raise ValidationError(
            "No se puede aprobar el pago ni autorizar el despacho de un pedido cancelado."
        )

    detalles = list(pedido.detalles.using(db_alias).select_related("material").all())
    if exigir_detalles and not detalles:
        raise ValidationError(
            "No se puede autorizar un pedido sin productos asociados. "
            "Agrega los materiales al pedido antes de aprobar el pago o despachar."
        )

    suma_subtotales = Decimal("0.00")
    for det in detalles:
        if det.cantidad is None or det.cantidad <= 0:
            raise ValidationError(
                f"La cantidad del material «{getattr(det.material, 'nombre', det.pk)}» debe ser mayor que cero."
            )
        if det.precio_unitario is None or det.precio_unitario <= 0:
            raise ValidationError(
                f"El precio unitario del material «{getattr(det.material, 'nombre', det.pk)}» debe ser mayor que cero."
            )
        subtotal_calc = Decimal(det.cantidad) * det.precio_unitario
        if det.subtotal is not None and det.subtotal != subtotal_calc:
            raise ValidationError(
                f"El subtotal del material «{getattr(det.material, 'nombre', det.pk)}» ({det.subtotal}) "
                f"no coincide con cantidad × precio unitario ({subtotal_calc})."
            )
        suma_subtotales += subtotal_calc

    impuesto = pedido.impuesto or Decimal("0.00")
    descuento = pedido.descuento or Decimal("0.00")
    if detalles:
        tarifa_envio = pedido.tarifa_envio or Decimal("0.00")
        total_esperado = suma_subtotales + tarifa_envio + impuesto - descuento
        if (pedido.total or Decimal("0.00")) == Decimal("0.00") and total_esperado > 0:
            pedido.subtotal = suma_subtotales
            pedido.total = total_esperado
            pedido.precio = total_esperado
            pedido.save(using=db_alias, update_fields=["subtotal", "total", "precio"])
        elif pedido.total != total_esperado:
            raise ValidationError(
                f"El total del pedido ({pedido.total}) no coincide con productos, envío, impuestos y descuentos "
                f"({total_esperado})."
            )
    else:
        total_esperado = pedido.total or pedido.precio or Decimal("0.00")

    if total_esperado <= 0 or (pedido.total or Decimal("0.00")) <= 0:
        raise ValidationError(
            "No se permite aprobar el pago ni autorizar para despacho un pedido con importe $0."
        )

    pago_obj = pago if pago is not None else pedido.pago_actual
    if pago_obj is not None:
        metodos_validos = {m[0] for m in Pago.METODOS}
        if pago_obj.metodo not in metodos_validos:
            raise ValidationError("El método de pago asociado al pedido no es válido.")
        if pago_obj.requiere_comprobante() and not pago_obj.comprobante:
            raise ValidationError(
                f"El método de pago {pago_obj.get_metodo_display()} requiere un comprobante válido adjunto."
            )
        if pago_obj.monto is None or pago_obj.monto <= 0:
            raise ValidationError("El importe del pago debe ser mayor que cero.")
        if pago_obj.monto != total_esperado:
            raise ValidationError(
                f"El importe del pago ({pago_obj.monto}) no coincide con el total del pedido ({total_esperado})."
            )

    return total_esperado


def obtener_o_crear_envio(pedido, using=None):
    """
    Obtiene o crea de forma idempotente el único registro Entrega (Envio) para el pedido.
    Nunca duplica envíos existentes.
    """
    db_alias = _resolver_db_alias(pedido, using)
    qs = select_for_update_if_supported(Entrega.objects.using(db_alias), db_alias)
    entrega = qs.filter(pedido=pedido).order_by("id_entrega").first()
    if entrega:
        return entrega, False

    entrega = Entrega.objects.using(db_alias).create(
        pedido=pedido,
        conductor=pedido.conductor if pedido.conductor_id else None,
        estado="pendiente",
        direccion_entrega=(pedido.direccion_destino or "Por definir").strip()[:200],
    )
    return entrega, True


def autorizar_despacho_por_pago(pedido, usuario_admin=None, exigir_detalles=True, using=None):
    """
    Transición: (Pago aprobado) -> Autorizado Despacho.
    Valida la integridad del pedido y del pago, crea el registro de Envío (Entrega) si no existe,
    establece el estado logístico inicial como «Autorizado Despacho» y genera las notificaciones
    correspondientes de forma idempotente.
    """
    db_alias = _resolver_db_alias(pedido, using)
    with transaction.atomic(using=db_alias):
        pedido_bloqueado = (
            select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias)
            .get(pk=pedido.pk)
        )
        pago_actual = (
            Pago.objects.using(db_alias).filter(pedido=pedido_bloqueado).first()
        )
        if pago_actual is not None and pago_actual.estado != Pago.APROBADO:
            raise ValidationError(
                "No se puede autorizar el despacho de un pedido cuyo pago no esté aprobado."
            )
        validar_integridad_pedido_y_pago_para_despacho(
            pedido_bloqueado,
            pago=pago_actual,
            exigir_detalles=exigir_detalles,
            using=db_alias,
        )
        if pedido_bloqueado.estado == Pedido.PENDIENTE:
            reservar_stock_pedido(pedido_bloqueado, using=db_alias)
            pedido_bloqueado.transicionar(Pedido.AUTORIZADO_DESPACHO)
            pedido_bloqueado.save(using=db_alias, update_fields=["estado"])

        entrega, _ = obtener_o_crear_envio(pedido_bloqueado, using=db_alias)
        notificar_evento_logistico(
            "pago_aprobado",
            pedido_bloqueado,
            actor=usuario_admin,
            using=db_alias,
        )
        pedido.estado = pedido_bloqueado.estado
        pedido.total = pedido_bloqueado.total
        return entrega


def asignar_conductor_y_vehiculo(pedido, conductor_usuario_o_id, vehiculo_o_id, usuario_admin=None, using=None):
    """
    Transición: Autorizado Despacho (o reasignación en Vehículo Asignado) -> Vehículo Asignado.
    Valida conductor activo y libre, vehículo disponible y libre, usa select_for_update(),
    actualiza el registro único de Entrega y emite notificaciones.
    """
    db_alias = _resolver_db_alias(pedido, using)

    if not conductor_usuario_o_id:
        raise ValidationError("Debes seleccionar un conductor.")
    if not vehiculo_o_id:
        raise ValidationError("Debes seleccionar un vehículo.")

    conductor_raw_id = getattr(conductor_usuario_o_id, "pk", conductor_usuario_o_id)
    vehiculo_raw_id = getattr(vehiculo_o_id, "pk", vehiculo_o_id)

    try:
        conductor_raw_id = int(conductor_raw_id)
        vehiculo_raw_id = int(vehiculo_raw_id)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Identificadores de conductor o vehículo inválidos.") from exc

    with transaction.atomic(using=db_alias):
        orden = (
            select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias)
            .get(pk=pedido.pk)
        )

        entrega_existente = (
            select_for_update_if_supported(Entrega.objects.using(db_alias), db_alias)
            .filter(pedido=orden)
            .order_by("id_entrega")
            .first()
        )
        if entrega_existente and entrega_existente.conductor_id and entrega_existente.vehiculo_id:
            raise ValidationError(
                "Este pedido ya tiene conductor y vehículo asignados; no se permite volver a seleccionarlos."
            )

        if orden.estado in (Pedido.EN_RUTA, Pedido.ENTREGADO, Pedido.CANCELADO):
            raise ValidationError(
                f"No se puede asignar conductor/vehículo a un pedido en estado {orden.get_estado_display()}."
            )

        if not orden.puede_despacharse:
            raise ValidationError(
                "El pedido aún no tiene autorización de despacho (el pago debe estar aprobado)."
            )

        # Resolver conductor (puede venir como Usuario.id o Conductor.pk)
        conductor_user = (
            select_for_update_if_supported(Usuario.objects.using(db_alias), db_alias)
            .filter(pk=conductor_raw_id, rol="conductor")
            .first()
        )
        conductor_perfil = None
        if conductor_user is not None:
            conductor_perfil = (
                Conductor.objects.using(db_alias).filter(usuario=conductor_user).first()
            )
        else:
            conductor_perfil = (
                select_for_update_if_supported(Conductor.objects.using(db_alias), db_alias)
                .select_related("usuario")
                .filter(pk=conductor_raw_id)
                .first()
            )
            if conductor_perfil:
                conductor_user = conductor_perfil.usuario

        if (
            conductor_user is None
            or not conductor_user.is_active
            or conductor_user.estado != "activo"
            or conductor_user.rol != "conductor"
        ):
            raise ValidationError("El conductor seleccionado no existe o se encuentra inactivo.")

        if conductor_perfil is None:
            conductor_perfil, _ = Conductor.ensure_for_user(conductor_user, using=db_alias)
        elif conductor_perfil.estado != "activo":
            raise ValidationError("El perfil del conductor seleccionado se encuentra inactivo.")

        # Estar en ruta no impide recibir otro pedido con el vehículo habitual.
        Conductor.objects.using(db_alias).select_for_update().filter(pk=conductor_perfil.pk).exists()
        vehiculo_activo_conductor = obtener_vehiculo_activo_conductor(conductor_perfil, db_alias=db_alias)

        # Resolver y bloquear vehículo
        vehiculo_bloqueado = (
            select_for_update_if_supported(Vehiculo.objects.using(db_alias), db_alias)
            .filter(pk=vehiculo_raw_id)
            .first()
        )
        if vehiculo_bloqueado is None:
            raise ValidationError("El vehículo seleccionado no existe.")

        if (
            vehiculo_activo_conductor is not None
            and vehiculo_bloqueado.pk != vehiculo_activo_conductor.pk
        ):
            raise ValidationError(
                f"El conductor {conductor_user.nombre_mostrar} ya tiene asignado el vehículo "
                f"{vehiculo_activo_conductor.placa}. Debe terminar todas sus entregas activas "
                "antes de poder asignarle otro vehículo."
            )

        mismo_vehiculo_actual = (
            entrega_existente is not None and entrega_existente.vehiculo_id == vehiculo_bloqueado.pk
        )
        mismo_vehiculo_del_conductor = (
            vehiculo_activo_conductor is not None
            and vehiculo_bloqueado.pk == vehiculo_activo_conductor.pk
        )

        if (
            vehiculo_bloqueado.capacidad_carga < Decimal("5")
            and not mismo_vehiculo_actual
            and not mismo_vehiculo_del_conductor
        ):
            raise ValidationError("Solo se pueden asignar vehículos con capacidad mínima de 5 toneladas.")

        if (
            vehiculo_bloqueado.estado != "disponible"
            and not mismo_vehiculo_actual
            and not mismo_vehiculo_del_conductor
        ):
            raise ValidationError(
                f"El vehículo {vehiculo_bloqueado.placa} no está disponible (estado actual: {vehiculo_bloqueado.get_estado_display()})."
            )

        asignacion_vehiculo_activa = (
            ConductorVehiculo.objects.using(db_alias)
            .filter(vehiculo_id=vehiculo_bloqueado.pk, fecha_fin__isnull=True)
            .exclude(conductor_id=conductor_perfil.pk)
            .select_related("conductor__usuario")
            .first()
        )
        if asignacion_vehiculo_activa:
            nombre = asignacion_vehiculo_activa.conductor.usuario.nombre_mostrar
            raise ValidationError(
                f"El vehículo {vehiculo_bloqueado.placa} sigue asignado a {nombre}; "
                "no se puede transferir mientras conserve esa asignación."
            )

        envios_activos_vehiculo = _entregas_activas_vehiculo(
            db_alias,
            vehiculo_bloqueado.pk,
            excluir_entrega_id=entrega_existente.pk if entrega_existente else None,
        ).exclude(conductor_id=conductor_perfil.pk)
        if envios_activos_vehiculo.exists():
            raise ValidationError(
                f"El vehículo {vehiculo_bloqueado.placa} está en uso por otro conductor."
            )

        ahora = timezone.now()
        _liberar_vehiculos_anteriores(conductor_perfil, vehiculo_bloqueado, db_alias, ahora)

        asignacion_activa = ConductorVehiculo.objects.using(db_alias).filter(
            conductor=conductor_perfil,
            vehiculo=vehiculo_bloqueado,
            fecha_fin__isnull=True,
        ).first()
        if not asignacion_activa:
            ConductorVehiculo.objects.using(db_alias).create(
                conductor=conductor_perfil,
                vehiculo=vehiculo_bloqueado,
            )

        if entrega_existente:
            entrega = entrega_existente
            entrega.conductor = conductor_perfil
            entrega.conductor_usuario = conductor_user
            entrega.vehiculo = vehiculo_bloqueado
            entrega.fecha_asignacion = ahora
            entrega.direccion_entrega = (orden.direccion_destino or entrega.direccion_entrega or "Por definir")[:200]
            entrega.estado = "pendiente"
            entrega.save(using=db_alias)
        else:
            entrega = Entrega.objects.using(db_alias).create(
                pedido=orden,
                conductor=conductor_perfil,
                conductor_usuario=conductor_user,
                vehiculo=vehiculo_bloqueado,
                fecha_asignacion=ahora,
                estado="pendiente",
                direccion_entrega=(orden.direccion_destino or "Por definir")[:200],
            )

        orden.conductor = conductor_perfil
        orden.conductor_usuario_legacy = conductor_user
        # La asignación de transporte es un requisito para iniciar la ruta,
        # no un estado logístico. El pedido permanece autorizado hasta que el
        # conductor confirme la preparación e inicie la ruta.
        orden.save(using=db_alias, update_fields=["conductor", "conductor_usuario_legacy"])

        info = f"Conductor: {conductor_user.nombre_mostrar} | Vehículo: {vehiculo_bloqueado.placa}."
        notificar_evento_logistico(
            "vehiculo_asignado",
            orden,
            actor=usuario_admin,
            extra_info=info,
            using=db_alias,
        )

        pedido.estado = orden.estado
        pedido.conductor = orden.conductor
        return entrega


def _verificar_permiso_operacion_envio(orden, entrega, usuario, db_alias="default"):
    """Verifica que el usuario sea administrador o el conductor asignado al envío."""
    if usuario is None or not getattr(usuario, "is_authenticated", False):
        raise PermissionDenied("Usuario no autenticado.")

    es_admin = (
        getattr(usuario, "is_superuser", False)
        or getattr(usuario, "es_superadmin", False)
        or getattr(usuario, "rol", "") == "admin"
    )
    if es_admin:
        return True

    if getattr(usuario, "rol", "") != "conductor":
        raise PermissionDenied("No tienes permiso para gestionar este envío.")

    perfil_conductor = Conductor.objects.using(db_alias).filter(usuario__username=usuario.username).first()
    if perfil_conductor is None and getattr(usuario, "pk", None):
        perfil_conductor = Conductor.objects.using(db_alias).filter(usuario_id=usuario.pk).first()

    es_conductor_dueno = bool(
        (entrega and entrega.conductor_id and perfil_conductor and entrega.conductor_id == perfil_conductor.pk)
        or (entrega and entrega.conductor_usuario_id and entrega.conductor_usuario_id == usuario.pk)
        or (orden.conductor_id and perfil_conductor and orden.conductor_id == perfil_conductor.pk)
        or (orden.conductor_usuario_legacy_id and orden.conductor_usuario_legacy_id == usuario.pk)
    )
    if not es_conductor_dueno:
        raise PermissionDenied("Solo puedes gestionar los envíos que tienes asignados.")
    return True


def peso_pedido_toneladas(pedido):
    """Solo convertir unidades de masa. Los bultos y volúmenes requieren pesaje."""
    factores = {"t": 1, "tn": 1, "ton": 1, "tonelada": 1, "toneladas": 1,
                "kg": 1000, "kilo": 1000, "kilos": 1000, "kilogramo": 1000, "kilogramos": 1000}
    peso = Decimal("0")
    for detalle in pedido.detalles.select_related("material__unidad_medida"):
        unidad = detalle.material.unidad_medida
        if not unidad:
            return None
        divisor = factores.get(unidad.abreviatura.strip().lower()) or factores.get(unidad.nombre.strip().lower())
        if not divisor:
            return None
        peso += Decimal(detalle.cantidad) / divisor
    return peso or None


def _validar_emergencia(entrega, conductor, actual, nuevo, peso, alias):
    if not entrega.conductor_id or entrega.conductor_id == conductor.pk or not actual:
        raise ValidationError("La emergencia requiere transferir el pedido a otro conductor con entregas activas.")
    activas = Entrega.objects.using(alias).filter(
        conductor=conductor, estado__in=ESTADOS_ENTREGA_ACTIVA, vehiculo__isnull=False
    ).exclude(pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO])
    if activas.exclude(vehiculo=actual).exists():
        raise ValidationError("El conductor ya tiene dos vehículos asignados.")
    if nuevo.estado not in ("disponible", "en_ruta"):
        raise ValidationError("El vehículo para la emergencia no está disponible.")
    calculado = peso_pedido_toneladas(entrega.pedido)
    if calculado is not None and peso is not None and peso != calculado:
        raise ValidationError("El peso indicado no coincide con los materiales del pedido.")
    peso = calculado or peso
    if peso is None or peso <= actual.capacidad_carga:
        raise ValidationError(f"La carga debe superar la capacidad de {actual.placa} ({actual.capacidad_carga} t).")
    if peso > nuevo.capacidad_carga:
        raise ValidationError(f"El vehículo {nuevo.placa} no tiene capacidad para {peso} t.")
    return peso


def reasignar_recursos_entrega(
    entrega_id, conductor_id=None, vehiculo_id=None, motivo="", detalle_motivo="", using=None,
    *, emergencia=False, peso_toneladas=None,
):
    """Reasigna uno o ambos recursos sin cambiar el estado logístico del envío."""
    db_alias = using or "default"
    ahora = timezone.now()
    with transaction.atomic(using=db_alias):
        envios = Entrega.objects.using(db_alias)
        pedido_id = envios.values_list("pedido_id", flat=True).get(pk=entrega_id)
        orden = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(
            pk=pedido_id
        )
        entrega = select_for_update_if_supported(envios, db_alias).get(pk=entrega_id)
        if orden.estado in (Pedido.ENTREGADO, Pedido.CANCELADO) or entrega.estado in (
            "entregado", "cancelado"
        ):
            raise ValidationError("No se puede reasignar un envío finalizado o cancelado.")
        if orden.estado not in (Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO, Pedido.EN_RUTA):
            raise ValidationError("El pedido todavía no está autorizado para gestión logística.")

        nuevo_conductor_id = conductor_id or entrega.conductor_id
        if not nuevo_conductor_id:
            raise ValidationError("El envío debe conservar un conductor y un vehículo asignados.")

        conductor = select_for_update_if_supported(
            Conductor.objects.using(db_alias), db_alias
        ).select_related("usuario").filter(pk=nuevo_conductor_id).first()
        if conductor is None or (
            conductor.pk != entrega.conductor_id
            and (conductor.estado != "activo" or not conductor.usuario.is_active or conductor.usuario.estado != "activo")
        ):
            raise ValidationError("El conductor debe estar activo y disponible.")
        vehiculo_activo = obtener_vehiculo_activo_conductor(conductor, db_alias=db_alias)
        vehiculo_asignado = vehiculo_activo or _vehiculo_asignado(conductor, db_alias)
        vehiculo_preferido = vehiculo_asignado if nuevo_conductor_id != entrega.conductor_id else None
        nuevo_vehiculo_id = vehiculo_id or (vehiculo_preferido.pk if vehiculo_preferido else entrega.vehiculo_id)
        if (nuevo_conductor_id, nuevo_vehiculo_id) == (entrega.conductor_id, entrega.vehiculo_id):
            raise ValidationError("Selecciona al menos un recurso distinto al actual.")
        vehiculo = select_for_update_if_supported(
            Vehiculo.objects.using(db_alias), db_alias
        ).filter(pk=nuevo_vehiculo_id).first()
        if vehiculo is None:
            raise ValidationError("El vehículo seleccionado no existe.")
        if entrega.estado == "en_ruta" and Entrega.objects.using(db_alias).filter(
            conductor=conductor, estado="en_ruta"
        ).exclude(pk=entrega.pk).exclude(vehiculo=vehiculo).exclude(
            pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO]
        ).exists():
            raise ValidationError("El conductor ya está en ruta con otro vehículo.")
        if emergencia:
            peso_toneladas = _validar_emergencia(
                entrega, conductor, vehiculo_activo, vehiculo, peso_toneladas, db_alias
            )
        elif vehiculo_activo and vehiculo_activo.pk != vehiculo.pk:
            raise ValidationError(
                f"El conductor ya tiene asignado {vehiculo_activo.placa} en una entrega activa. "
                "Usa ese vehículo o selecciona otro conductor."
            )
        usa_vehiculo_asignado = vehiculo_asignado is not None and vehiculo_asignado.pk == vehiculo.pk
        if vehiculo.capacidad_carga < Decimal("5") and nuevo_vehiculo_id != entrega.vehiculo_id and not usa_vehiculo_asignado:
            raise ValidationError("Solo se pueden asignar vehículos con capacidad mínima de 5 toneladas.")
        estados_permitidos = {"disponible", "en_ruta"} if usa_vehiculo_asignado else {"disponible"}
        if nuevo_vehiculo_id != entrega.vehiculo_id and vehiculo.estado not in estados_permitidos:
            raise ValidationError("El nuevo vehículo no está disponible para asignación.")

        # El vehículo puede tener varios pedidos activos para el mismo conductor.
        conflictos_vehiculo = _entregas_activas_vehiculo(
            db_alias,
            nuevo_vehiculo_id,
            excluir_entrega_id=entrega.pk,
        )
        if nuevo_vehiculo_id != entrega.vehiculo_id or nuevo_conductor_id == entrega.conductor_id:
            conflictos_vehiculo = conflictos_vehiculo.exclude(conductor_id=nuevo_conductor_id)
        if conflictos_vehiculo.exists():
            raise ValidationError("El vehículo está en uso por otro conductor y no se puede transferir.")

        asignacion_vehiculo = (
            ConductorVehiculo.objects.using(db_alias)
            .filter(vehiculo_id=nuevo_vehiculo_id, fecha_fin__isnull=True)
            .select_related("conductor__usuario")
            .first()
        )
        puede_transferir_vehiculo_actual = (
            nuevo_vehiculo_id == entrega.vehiculo_id
            and asignacion_vehiculo is not None
            and asignacion_vehiculo.conductor_id == entrega.conductor_id
        )
        if (
            asignacion_vehiculo
            and asignacion_vehiculo.conductor_id != nuevo_conductor_id
            and not puede_transferir_vehiculo_actual
        ):
            raise ValidationError(
                f"El vehículo {vehiculo.placa} continúa asignado a "
                f"{asignacion_vehiculo.conductor.usuario.nombre_mostrar}. Libéralo antes de reasignarlo."
            )

        _liberar_vehiculos_anteriores(conductor, vehiculo, db_alias, ahora)
        conductor_anterior_id, vehiculo_anterior_id = entrega.conductor_id, entrega.vehiculo_id
        if (conductor_anterior_id, vehiculo_anterior_id) != (nuevo_conductor_id, nuevo_vehiculo_id):
            _cerrar_asignacion_vehiculo_si_libre(
                db_alias,
                vehiculo_anterior_id,
                conductor_anterior_id,
                excluir_entrega_id=entrega.pk,
                ahora=ahora,
            )

        entrega.conductor = conductor
        entrega.conductor_usuario = conductor.usuario
        entrega.vehiculo = vehiculo
        entrega.fecha_asignacion = ahora
        entrega.save(using=db_alias, update_fields=["conductor", "conductor_usuario", "vehiculo", "fecha_asignacion"])
        if (conductor_anterior_id, vehiculo_anterior_id) != (nuevo_conductor_id, nuevo_vehiculo_id):
            _cerrar_asignacion_vehiculo_si_libre(
                db_alias,
                vehiculo_anterior_id,
                conductor_anterior_id,
                ahora=ahora,
            )
        if not ConductorVehiculo.objects.using(db_alias).filter(
            conductor_id=nuevo_conductor_id,
            vehiculo_id=nuevo_vehiculo_id,
            fecha_fin__isnull=True,
        ).exists():
            asignacion = ConductorVehiculo(conductor=conductor, vehiculo=vehiculo)
            asignacion.save(using=db_alias, emergencia=emergencia)
        orden.conductor = conductor
        orden.conductor_usuario_legacy = conductor.usuario
        orden.save(using=db_alias, update_fields=["conductor", "conductor_usuario_legacy"])
        entrega.pedido = orden

        if entrega.estado == "en_ruta" and vehiculo.estado != "en_ruta":
            vehiculo.estado = "en_ruta"
            vehiculo.save(using=db_alias, update_fields=["estado"])

        entrega._reasignacion = {
            "peso_emergencia": peso_toneladas if emergencia else None,
            "conductor_anterior": conductor_anterior_id,
            "conductor_nuevo": conductor.pk,
            "vehiculo_anterior": vehiculo_anterior_id,
            "vehiculo_nuevo": vehiculo.pk,
            "motivo": motivo,
            "detalle_motivo": detalle_motivo,
            "conductor_anterior_nombre": (
                Conductor.objects.using(db_alias).select_related("usuario").filter(pk=conductor_anterior_id)
                .values_list("usuario__nombres", "usuario__apellidos").first()
                if conductor_anterior_id else None
            ),
            "conductor_nuevo_nombre": conductor.usuario.nombre_mostrar,
            "vehiculo_anterior_placa": Vehiculo.objects.using(db_alias).filter(pk=vehiculo_anterior_id).values_list("placa", flat=True).first() if vehiculo_anterior_id else None,
            "vehiculo_nuevo_placa": vehiculo.placa,
        }
        return entrega


def reagendar_entrega(pedido_id, nueva_fecha, using=None):
    """Actualiza la fecha programada y conserva estado y recursos del pedido."""
    db_alias = using or "default"
    if nueva_fecha <= timezone.now():
        raise ValidationError("La nueva fecha de entrega debe ser futura.")
    with transaction.atomic(using=db_alias):
        pedido = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(
            pk=pedido_id
        )
        if pedido.estado in (Pedido.ENTREGADO, Pedido.CANCELADO):
            raise ValidationError("No se puede reagendar un pedido finalizado o cancelado.")
        entrega_en_ruta = select_for_update_if_supported(
            Entrega.objects.using(db_alias), db_alias
        ).filter(pedido_id=pedido.pk, estado="en_ruta").order_by("id_entrega").first()
        if pedido.estado == Pedido.EN_RUTA or entrega_en_ruta:
            raise ValidationError(
                "No se puede reagendar una entrega que ya está en ruta. Registra una novedad logística para gestionarla."
            )
        anterior = pedido.fecha_entrega_programada
        if anterior == nueva_fecha:
            raise ValidationError("La fecha seleccionada es igual a la fecha actual.")
        pedido.fecha_entrega_programada = nueva_fecha
        pedido.save(using=db_alias, update_fields=["fecha_entrega_programada"])
        return pedido, anterior


def confirmar_preparacion_e_iniciar_ruta(entrega_o_pedido, usuario, using=None):
    """
    Transición: Vehículo Asignado -> En Ruta.
    Valida que el envío tenga conductor y vehículo asignados, que el usuario sea el conductor
    asignado o un administrador, registra fecha/hora de inicio de ruta y usuario que confirmó,
    pasa el vehículo a «en_ruta» y dispara las notificaciones.
    """
    db_alias = _resolver_db_alias(entrega_o_pedido, using)

    with transaction.atomic(using=db_alias):
        es_envio = isinstance(entrega_o_pedido, Entrega)
        pedido_id = entrega_o_pedido.pedido_id if es_envio else entrega_o_pedido.pk
        orden = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(pk=pedido_id)
        envios = select_for_update_if_supported(Entrega.objects.using(db_alias), db_alias).filter(pedido=orden)
        if es_envio:
            entrega = envios.get(pk=entrega_o_pedido.pk)
        else:
            entrega = envios.filter(es_complementaria=False).order_by("pk").first()

        _verificar_permiso_operacion_envio(orden, entrega, usuario, db_alias=db_alias)

        if entrega is None or not entrega.conductor_id or not entrega.vehiculo_id:
            raise ValidationError(
                "No se puede iniciar la ruta sin tener conductor y vehículo asignados."
            )

        if not orden.puede_despacharse:
            raise ValidationError(
                "No se puede iniciar la ruta de un pedido cuyo pago no ha sido aprobado."
            )

        if (
            orden.estado not in (Pedido.VEHICULO_ASIGNADO, Pedido.AUTORIZADO_DESPACHO)
            or entrega.estado != "pendiente"
        ):
            raise ValidationError(
                "Solo se puede confirmar la preparación e iniciar ruta cuando el pedido está autorizado para despacho con vehículo asignado."
            )

        conductor = select_for_update_if_supported(
            Conductor.objects.using(db_alias), db_alias
        ).get(pk=entrega.conductor_id)
        vehiculo_asignado = _vehiculo_asignado(conductor, db_alias)
        if Entrega.objects.using(db_alias).filter(conductor=conductor, estado="en_ruta").exclude(
            pedido__estado__in=[Pedido.ENTREGADO, Pedido.CANCELADO]
        ).exclude(vehiculo_id=entrega.vehiculo_id).exists():
            raise ValidationError("Finaliza la ruta del otro vehículo antes de iniciar esta entrega.")
        reserva_propia = ConductorVehiculo.objects.using(db_alias).filter(
            conductor=conductor, vehiculo_id=entrega.vehiculo_id, fecha_fin__isnull=True
        ).exists()
        if vehiculo_asignado and vehiculo_asignado.pk != entrega.vehiculo_id and not reserva_propia:
            raise ValidationError(
                f"El conductor tiene asignado {vehiculo_asignado.placa}. Revisa el vehículo antes de iniciar la ruta."
            )
        asignaciones = ConductorVehiculo.objects.using(db_alias).filter(
            vehiculo_id=entrega.vehiculo_id, fecha_fin__isnull=True
        )
        if asignaciones.exclude(conductor=conductor).exists():
            raise ValidationError("El vehículo está asignado a otro conductor.")
        if not asignaciones.exists():
            ConductorVehiculo.objects.using(db_alias).create(
                conductor=conductor, vehiculo_id=entrega.vehiculo_id
            )

        transportes_activos = list(
            envios.filter(estado__in=ESTADOS_ENTREGA_ACTIVA).order_by("pk")
        )
        if any(envio.estado != "pendiente" for envio in transportes_activos):
            raise ValidationError(
                "Todos los transportes deben estar pendientes antes de iniciar la ruta del pedido."
            )
        if entrega not in transportes_activos:
            raise ValidationError("El transporte seleccionado ya no está disponible para iniciar ruta.")
        equipo = [envio for envio in transportes_activos if envio.pk != entrega.pk]
        transportes_pendientes = transportes_activos
        if any(not envio.conductor_id or not envio.vehiculo_id for envio in transportes_pendientes):
            raise ValidationError(
                "Confirma un conductor y un vehículo disponible para cada transporte antes de iniciar la ruta."
            )
        if len({envio.conductor_id for envio in transportes_pendientes}) != len(transportes_pendientes):
            raise ValidationError("Cada transporte debe tener un conductor diferente.")
        if len({envio.vehiculo_id for envio in transportes_pendientes}) != len(transportes_pendientes):
            raise ValidationError("Cada transporte debe tener un vehículo diferente.")
        for apoyo in equipo:
            if Entrega.objects.using(db_alias).filter(conductor_id=apoyo.conductor_id, estado="en_ruta").exclude(
                vehiculo_id=apoyo.vehiculo_id
            ).exclude(pedido__estado__in=(Pedido.ENTREGADO, Pedido.CANCELADO)).exists():
                raise ValidationError("El otro conductor debe finalizar la ruta que tiene con un vehículo distinto.")

        ahora = timezone.now()
        actor_db = _resolver_usuario_en_db(usuario, db_alias=db_alias)

        for envio in [entrega, *equipo]:
            envio.fecha_salida = ahora
            envio.confirmado_salida_por = actor_db
            envio.transicionar("en_ruta")
            envio.save(using=db_alias, update_fields=["estado", "fecha_salida", "confirmado_salida_por"])

        orden.fecha_toma_entrega = ahora
        orden.transicionar(Pedido.EN_RUTA)
        orden.save(
            using=db_alias,
            update_fields=["estado", "fecha_toma_entrega"],
        )

        vehiculos = select_for_update_if_supported(Vehiculo.objects.using(db_alias), db_alias).filter(
            pk__in=[envio.vehiculo_id for envio in [entrega, *equipo]]
        ).order_by("pk")
        for vehiculo in vehiculos:
            if vehiculo.estado != "en_ruta":
                vehiculo.estado = "en_ruta"
                vehiculo.save(using=db_alias, update_fields=["estado"])

        notificar_evento_logistico(
            "en_ruta",
            orden,
            actor=actor_db or usuario,
            using=db_alias,
        )

        if isinstance(entrega_o_pedido, Entrega):
            entrega_o_pedido.estado = entrega.estado
            entrega_o_pedido.fecha_salida = entrega.fecha_salida
            entrega_o_pedido.confirmado_salida_por = entrega.confirmado_salida_por
            entrega_o_pedido.pedido.estado = orden.estado
        else:
            entrega_o_pedido.estado = orden.estado
            entrega_o_pedido.fecha_toma_entrega = orden.fecha_toma_entrega

        return entrega


def _otros_transportes_del_equipo(envios, entrega, estado):
    return list(envios.filter(estado=estado).exclude(pk=entrega.pk).order_by("pk"))


def marcar_pedido_entregado(entrega_o_pedido, usuario, observacion="", using=None):
    """
    Transición: En Ruta -> Entregado.
    Exige que el pedido y el envío estén en «En Ruta», registra fecha/hora y usuario que marcó
    la entrega, libera la disponibilidad del vehículo y conductor, y dispara las notificaciones.
    """
    db_alias = _resolver_db_alias(entrega_o_pedido, using)

    with transaction.atomic(using=db_alias):
        es_envio = isinstance(entrega_o_pedido, Entrega)
        pedido_id = entrega_o_pedido.pedido_id if es_envio else entrega_o_pedido.pk
        orden = select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias).get(pk=pedido_id)
        envios = select_for_update_if_supported(Entrega.objects.using(db_alias), db_alias).filter(pedido=orden)
        if es_envio:
            entrega = envios.get(pk=entrega_o_pedido.pk)
        else:
            entrega = envios.filter(es_complementaria=False).order_by("pk").first()

        _verificar_permiso_operacion_envio(orden, entrega, usuario, db_alias=db_alias)

        if entrega is None or entrega.estado != "en_ruta" or orden.estado != Pedido.EN_RUTA:
            raise ValidationError(
                "No se puede marcar como entregado un pedido que no esté «En Ruta»."
            )

        ahora = timezone.now()
        actor_db = _resolver_usuario_en_db(usuario, db_alias=db_alias)

        if orden.fecha_toma_entrega and ahora < orden.fecha_toma_entrega:
            ahora = orden.fecha_toma_entrega

        entrega.fecha_entrega = ahora
        entrega.entregado_por = actor_db
        entrega.transicionar("entregado")
        entrega.save(
            using=db_alias,
            update_fields=["estado", "fecha_entrega", "entregado_por"],
        )
        equipo = _otros_transportes_del_equipo(envios, entrega, "en_ruta")
        for apoyo in equipo:
            apoyo.transicionar("entregado")
            apoyo.fecha_entrega = ahora
            apoyo.entregado_por = actor_db
            apoyo.save(using=db_alias, update_fields=["estado", "fecha_entrega", "entregado_por"])

        orden.fecha_entrega_real = ahora
        orden.transicionar(Pedido.ENTREGADO)
        orden.save(
            using=db_alias,
            update_fields=["estado", "fecha_entrega_real"],
        )

        for envio in sorted([entrega, *equipo], key=lambda item: item.conductor_id or 0):
            _cerrar_asignacion_vehiculo_si_libre(db_alias, envio.vehiculo_id, envio.conductor_id, ahora=ahora)

        observacion_limpia = (observacion or "").strip()
        if observacion_limpia and actor_db:
            Novedad.objects.using(db_alias).create(
                entrega=entrega,
                reportado_por=actor_db,
                tipo="observacion",
                descripcion=observacion_limpia,
                estado="cerrada",
                fecha_cierre=ahora,
            )

        notificar_evento_logistico(
            "entregado",
            orden,
            actor=actor_db or usuario,
            using=db_alias,
        )

        if isinstance(entrega_o_pedido, Entrega):
            entrega_o_pedido.estado = entrega.estado
            entrega_o_pedido.fecha_entrega = entrega.fecha_entrega
            entrega_o_pedido.entregado_por = entrega.entregado_por
            entrega_o_pedido.pedido.estado = orden.estado
        else:
            entrega_o_pedido.estado = orden.estado
            entrega_o_pedido.fecha_entrega_real = orden.fecha_entrega_real

        return entrega


def cancelar_envio_pedido(pedido, usuario, motivo="", revertir_stock=True, using=None):
    """
    Transición: Pendiente -> Cancelado. Los pedidos autorizados para despacho no se cancelan.
    Registra el motivo de cancelación, revierte stock si corresponde y libera vehículo y conductor.
    """
    db_alias = _resolver_db_alias(pedido, using)
    motivo_limpio = (motivo or "").strip()
    if not motivo_limpio:
        raise ValidationError("Debes indicar el motivo de la cancelación.")

    with transaction.atomic(using=db_alias):
        orden = (
            select_for_update_if_supported(Pedido.objects.using(db_alias), db_alias)
            .get(pk=pedido.pk)
        )
        if orden.estado == Pedido.ENTREGADO:
            raise ValidationError("No se puede cancelar un pedido que ya fue entregado.")
        if orden.estado == Pedido.CANCELADO:
            raise ValidationError("El pedido ya se encuentra cancelado.")
        if orden.estado != Pedido.PENDIENTE:
            raise ValidationError(
                "No se puede cancelar un pedido autorizado para despacho o que ya inició su entrega."
            )

        actor_db = _resolver_usuario_en_db(usuario, db_alias=db_alias)
        ahora = timezone.now()

        if revertir_stock:
            revertir_stock_pedido(orden, actor_db or usuario, "Cancelación", using=db_alias)

        entrega = (
            select_for_update_if_supported(Entrega.objects.using(db_alias), db_alias)
            .filter(pedido=orden)
            .order_by("id_entrega")
            .first()
        )
        if entrega:
            entrega.motivo_cancelacion = motivo_limpio
            if entrega.estado != "cancelado":
                entrega.transicionar("cancelado")
                entrega.save(
                    using=db_alias,
                    update_fields=["estado", "motivo_cancelacion"],
                )
            else:
                entrega.save(using=db_alias, update_fields=["motivo_cancelacion"])

            _cerrar_asignacion_vehiculo_si_libre(
                db_alias,
                entrega.vehiculo_id,
                entrega.conductor_id,
                ahora=ahora,
            )
        else:
            liberar_vehiculo_pedido(orden)

        responsable_txt = (
            actor_db.nombre_mostrar
            if actor_db and hasattr(actor_db, "nombre_mostrar")
            else getattr(usuario, "username", "Sistema")
        )
        fecha_txt = ahora.strftime("%d/%m/%Y %I:%M %p")
        prefijo_obs = f"[Cancelado el {fecha_txt} por {responsable_txt}: {motivo_limpio}]"
        orden.observacion_admin = (
            f"{orden.observacion_admin}\n{prefijo_obs}".strip()
            if orden.observacion_admin
            else prefijo_obs
        )[:2000]
        orden.transicionar(Pedido.CANCELADO)
        orden.save(
            using=db_alias,
            update_fields=["estado", "observacion_admin"],
        )

        notificar_evento_logistico(
            "pedido_cancelado",
            orden,
            actor=actor_db or usuario,
            extra_info=motivo_limpio,
            using=db_alias,
        )

        pedido.estado = orden.estado
        pedido.observacion_admin = orden.observacion_admin
        return entrega


def verificar_y_cancelar_pedidos_por_vencimiento_correccion_pago(pedido=None, using=None):
    """
    Cancela automáticamente (y envía al historial) los pedidos cuyo pago fue rechazado
    hace más de 12 horas sin que el cliente enviara un nuevo comprobante.
    Devuelve la lista de pedidos cancelados automáticamente.
    """
    db_alias = _resolver_db_alias(pedido, using)
    limite_vencimiento = timezone.now() - timedelta(hours=Pago.HORAS_PLAZO_CORRECCION)

    qs = (
        Pedido.objects.using(db_alias)
        .filter(
            estado=Pedido.PENDIENTE,
            pago__estado=Pago.RECHAZADO,
            pago__fecha_revision__isnull=False,
            pago__fecha_revision__lte=limite_vencimiento,
        )
        .select_related("pago", "usuario", "cliente__usuario")
    )
    if pedido is not None and getattr(pedido, "pk", None):
        qs = qs.filter(pk=pedido.pk)

    cancelados = []
    for ord_vencida in list(qs):
        motivo_auto = (
            "Cancelación automática: venció el plazo de 12 horas para corregir el pago "
            "o presentar nuevamente el comprobante. Debe realizar un nuevo pedido."
        )
        try:
            cancelar_envio_pedido(
                ord_vencida,
                usuario=None,
                motivo=motivo_auto,
                revertir_stock=True,
                using=db_alias,
            )
            cancelados.append(ord_vencida)
        except Exception:
            logger.warning(
                "No se pudo cancelar automáticamente el pedido vencido #%s",
                ord_vencida.codigo_pedido,
                exc_info=True,
            )

    if pedido is not None and cancelados:
        pedido.estado = Pedido.CANCELADO
        pedido.observacion_admin = cancelados[0].observacion_admin
    return cancelados


