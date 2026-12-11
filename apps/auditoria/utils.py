import logging

from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone

from .models import Historial

logger = logging.getLogger(__name__)


def obtener_perfil_auditoria_usuario(usuario, dias_reciente: int = 7) -> dict:
    """
    Consulta la auditoría administrativa (Historial) para determinar cuándo se
    creó la cuenta del usuario, cuánta actividad registra y si es una cuenta reciente.
    """
    perfil = {
        "fecha_creacion": None,
        "dias_antiguedad": None,
        "origen_fecha": "desconocido",
        "es_cuenta_reciente": False,
        "total_acciones": 0,
        "total_logins": 0,
        "ultima_actividad": None,
    }
    if not usuario or not getattr(usuario, "is_authenticated", False):
        return perfil

    uid = getattr(usuario, "pk", None)
    registro_creacion = None
    try:
        if uid is not None:
            registro_creacion = (
                Historial.objects.filter(
                    accion="crear",
                )
                .filter(
                    Q(registro_id=uid) | Q(elemento_id=str(uid)),
                )
                .filter(
                    Q(tabla__iexact="usuario")
                    | Q(tabla__iexact="usuarios")
                    | Q(modulo__iexact="usuario")
                    | Q(modulo__iexact="usuarios")
                )
                .order_by("fecha")
                .first()
            )

            qs_actividad = Historial.objects.filter(usuario_id=uid)
            perfil["total_acciones"] = qs_actividad.count()
            perfil["total_logins"] = qs_actividad.filter(accion="login").count()
            ultimo = qs_actividad.order_by("-fecha").first()
            if ultimo:
                perfil["ultima_actividad"] = ultimo.fecha or ultimo.fecha_hora
    except Exception:
        logger.debug("No se pudo consultar Historial para el usuario %s.", uid, exc_info=True)

    if registro_creacion:
        fecha_creacion = registro_creacion.fecha or registro_creacion.fecha_hora
        perfil["origen_fecha"] = "auditoria"
    else:
        fecha_creacion = getattr(usuario, "date_joined", None)
        perfil["origen_fecha"] = "usuario" if fecha_creacion else "desconocido"

    perfil["fecha_creacion"] = fecha_creacion
    if fecha_creacion:
        try:
            ahora = timezone.now()
            if timezone.is_naive(fecha_creacion) and not timezone.is_naive(ahora):
                fecha_creacion = timezone.make_aware(fecha_creacion, timezone.get_current_timezone())
            delta_seg = max(0.0, (ahora - fecha_creacion).total_seconds())
            dias = int(delta_seg // 86400)
            perfil["dias_antiguedad"] = dias
            acciones_operativas = max(0, perfil["total_acciones"] - perfil["total_logins"] - (1 if registro_creacion else 0))
            perfil["es_cuenta_reciente"] = (
                delta_seg <= dias_reciente * 86400
                or (delta_seg <= 14 * 86400 and acciones_operativas <= 2)
            )
        except Exception:
            perfil["es_cuenta_reciente"] = False

    return perfil


def registrar_actividad(request, accion, modulo, elemento_id=None, descripcion=""):
    usuario = request.user if request and request.user.is_authenticated else None
    ip_address = get_client_ip(request) if request else None

    datos = {
        "usuario": usuario,
        "accion": accion,
        "modulo": modulo,
        "elemento_id": str(elemento_id) if elemento_id else None,
        "descripcion": descripcion,
        "ip_address": ip_address,
    }

    try:
        Historial.objects.create(**datos)
    except IntegrityError:
        # El historial no debe revertir una operación válida si el usuario
        # pertenece a otra base de datos que la seleccionada para auditoría.
        logger.warning("No se pudo asociar el usuario al historial; se guardará sin usuario.")
        datos["usuario"] = None
        Historial.objects.create(**datos)


def get_client_ip(request):
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        ip = x_forwarded_for.split(",")[0]
    else:
        ip = request.META.get("REMOTE_ADDR")
    return ip
