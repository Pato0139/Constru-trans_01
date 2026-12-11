import logging

from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.timezone import now

from .models import Historial

logger = logging.getLogger(__name__)


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid="auditoria_registrar_creacion_usuario")
def registrar_creacion_cuenta_auditoria(sender, instance, created, raw=False, **kwargs):
    """
    Registra automáticamente en la tabla de Auditoría (Historial) cuándo se creó
    una cuenta de usuario para que el panel de auditoría y el Asistente IA puedan
    determinar con precisión si la cuenta es reciente.
    """
    if not created or raw or not getattr(instance, "pk", None):
        return

    try:
        ya_existe = Historial.objects.filter(
            accion="crear",
            registro_id=instance.pk,
            tabla__in=["usuario", "usuarios", "Usuario"],
        ).exists()
        if ya_existe:
            return

        fecha_creacion = getattr(instance, "date_joined", None) or now()
        rol = getattr(instance, "rol", "") or "sin rol"
        descripcion = f"Cuenta creada: {instance.username} (rol: {rol})"

        Historial.objects.create(
            usuario=instance,
            accion="crear",
            tabla="usuario",
            modulo="usuarios",
            registro_id=instance.pk,
            elemento_id=str(instance.pk),
            fecha=fecha_creacion,
            fecha_hora=fecha_creacion,
            descripcion=descripcion,
        )
    except Exception:
        logger.warning(
            "No se pudo registrar la creación de la cuenta %s en auditoría.",
            getattr(instance, "username", instance.pk),
            exc_info=True,
        )
