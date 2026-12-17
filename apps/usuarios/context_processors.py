from django.conf import settings
from django.core.cache import cache

from apps.usuarios.models import Notificacion
from config.db_preference import PREF_LOCAL, debe_usar_bd_remota, get_db_preference
from config.utils import conexion_remota_disponible


def notificaciones_context(request):
    user = getattr(request, "user", None)
    if user and user.is_authenticated:
        cache_key = f"notif_user_{user.id}"
        cached_data = cache.get(cache_key)

        if cached_data:
            return cached_data

        try:
            if hasattr(user, "usuario"):
                usuario = user.usuario
                unread_count = Notificacion.objects.filter(usuario=usuario, leida=False).count()

                recientes = list(
                    Notificacion.objects.filter(usuario=usuario)
                    .order_by("leida", "-fecha")
                    .only("id", "titulo", "mensaje", "fecha", "leida", "tipo", "link")[:6]
                )

                data = {
                    "notif_recent": recientes,
                    "notif_unread_count": unread_count,
                }
                cache.set(cache_key, data, 120)
                return data
        except Exception:
            pass

    return {
        "notif_recent": [],
        "notif_unread_count": 0,
    }


def modo_context(request):
    """Estado de BD local/remota y preferencia de sesión para la UI."""
    if getattr(settings, "NEON_PRIMARY", False):
        return {
            "modo_local": False,
            "modo_invitado": False,
            "bd_neon_principal": True,
            "fotos_perfil_no_disponibles": not getattr(settings, "PROFILE_PHOTOS_AVAILABLE", True),
            "bd_usando_remota": True,
            "bd_remota_configurada": True,
            "bd_remota_disponible": True,
            "bd_etiqueta": "Remoto (Neon)",
        }

    remota_configurada = "remota" in settings.DATABASES
    preferencia = get_db_preference()

    if not remota_configurada:
        remota_disponible = False
        usando_remota = False
    elif preferencia == PREF_LOCAL:
        # Cambiar de modo comprueba Neon al pulsar el botón. La barra no debe
        # abrir una conexión remota para cargar una página local.
        remota_disponible = cache.get("core:conexion_remota_disponible")
        usando_remota = False
    else:
        remota_disponible = conexion_remota_disponible()
        usando_remota = remota_disponible and debe_usar_bd_remota()

    if usando_remota:
        bd_etiqueta = "Remoto (Neon)"
        bd_icono = "bi-cloud-check-fill"
        bd_siguiente = "local"
    else:
        bd_etiqueta = "Local (SQLite)"
        bd_icono = "bi-hdd-network-fill"
        bd_siguiente = "remota"

    user = getattr(request, "user", None)
    user_is_auth = user.is_authenticated if user else False
    user_has_usuario = hasattr(user, "usuario") if user else False

    modo_local = not usando_remota
    modo_invitado = modo_local and (
        not user_is_auth or not user_has_usuario
    )

    return {
        "modo_local": modo_local,
        "modo_invitado": modo_invitado,
        "bd_preferida": preferencia,
        "bd_usando_remota": usando_remota,
        "bd_local_aislada": getattr(settings, "AISLAR_BD_LOCAL", False),
        "bd_remota_configurada": remota_configurada,
        "bd_remota_disponible": remota_disponible,
        "bd_etiqueta": bd_etiqueta,
        "bd_icono": bd_icono,
        "bd_siguiente_modo": bd_siguiente,
        "bd_puede_cambiar_a_remoto": remota_configurada,
    }
