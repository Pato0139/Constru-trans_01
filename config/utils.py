import logging
import os
import socket

from django.core.cache import cache
from django.db import connections, router, transaction
from django.db.utils import ProgrammingError

logger = logging.getLogger(__name__)

_REMOTA_NEGATIVA_TTL = 5
_REMOTA_POSITIVA_TTL = 5


def _socket_check_rapido(host, port, timeout=3.0):
    """Prueba TCP rápida sin tocar psycopg2. Si no llega en 3s, asumimos offline."""
    if not (host and port):
        return None  # no podemos validar por socket; que lo decida ensure_connection
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False
    except Exception:
        return None


def _host_port_from_database_url():
    url = os.getenv("DATABASE_URL", "") or ""
    if url:
        try:
            from urllib.parse import urlparse

            parsed = urlparse(url)
            if parsed.hostname:
                return parsed.hostname, parsed.port or 5432
        except Exception:
            pass
    remota_cfg = connections.databases.get("remota") or {}
    host = remota_cfg.get("HOST")
    port = remota_cfg.get("PORT") or 5432
    try:
        port = int(port)
    except (TypeError, ValueError):
        port = 5432
    return host, port


def conexion_remota_disponible_cached():
    from django.conf import settings

    from apps.clientes.models import Cliente

    if getattr(settings, "OFFLINE_MODE", False):
        return False
    if "remota" not in connections.databases:
        return False
    host, port = _host_port_from_database_url()
    if not os.getenv("DATABASE_URL") and not host:
        return False

    conn = connections["remota"]
    # El router puede consultar disponibilidad mientras una operación usa esta conexión.
    # La comprobación de salud no debe cerrar ni interrumpir esa transacción.
    if conn.in_atomic_block:
        return conn.connection is not None and not conn.closed_in_transaction

    # Si no hay conexión abierta todavía, validar rápido por TCP antes de intentar psycopg2.
    if conn.connection is None:
        rapido = _socket_check_rapido(host, port, timeout=3.0)
        if rapido is False:
            return False

    for intento in range(2):
        try:
            conn.close_if_unusable_or_obsolete()
            # Una conexión abierta puede quedar obsoleta al desconectar el equipo.
            with conn.cursor() as cursor:
                # Una conexión válida también debe poder consultar el esquema vigente.
                tabla_cliente = conn.ops.quote_name(Cliente._meta.db_table)
                cursor.execute(f"SELECT usuario_id FROM {tabla_cliente} LIMIT 1")
            return True
        except ProgrammingError:
            logger.warning("La base remota no tiene el esquema esperado de clientes.")
            return False
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            if intento == 1:
                return False
    return False


def conexion_remota_disponible():
    cache_key = "core:conexion_remota_disponible"
    cached_value = cache.get(cache_key)
    if cached_value is not None:
        return cached_value
    result = conexion_remota_disponible_cached()
    ttl = _REMOTA_POSITIVA_TTL if result else _REMOTA_NEGATIVA_TTL
    cache.set(cache_key, result, ttl)
    return result


def get_cache_key(prefix, user_id, *args):
    key_parts = [str(prefix), str(user_id)]
    key_parts.extend(str(arg) for arg in args)
    return ":".join(key_parts)


def _registry_key(user_id):
    return f"core:user_cache_keys:{user_id}"


def set_user_cache(prefix, user_id, value, *args, timeout=None):
    """Guarda un valor en cache usando get_cache_key y lo registra
    para poder borrarlo puntualmente después (sin cache.clear() global).
    Usar esta función en vez de cache.set(get_cache_key(...), value)
    para todo lo que se guarde ligado a un usuario.
    """
    key = get_cache_key(prefix, user_id, *args)
    cache.set(key, value, timeout)

    registry_key = _registry_key(user_id)
    keys = cache.get(registry_key) or set()
    keys.add(key)
    cache.set(registry_key, keys, None)
    return key


def clear_user_cache(user_id):
    """Limpia solo la cache de este usuario, sin afectar a los demás."""
    if hasattr(cache, "delete_pattern"):
        try:
            cache.delete_pattern(f"*:{user_id}:*")
            return
        except Exception:
            logger.warning("delete_pattern falló para usuario %s", user_id, exc_info=True)

    registry_key = _registry_key(user_id)
    keys = cache.get(registry_key)
    if keys:
        try:
            cache.delete_many(list(keys))
        except OSError:
            logger.warning(
                "No se pudo borrar cache (FileBasedCache) para usuario %s", user_id, exc_info=True
            )
        cache.delete(registry_key)


def get_client_ip(request):
    x_forwarded_for = request.META.get("HTTP_X_FORWARDED_FOR")
    if x_forwarded_for:
        ip = x_forwarded_for.split(",")[0]
    else:
        ip = request.META.get("REMOTE_ADDR")
    return ip


def registrar_actividad(request, accion, modulo, elemento_id=None, descripcion=""):
    from config.models import Historial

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

    # Intentar registrar en la base de datos de auditoría.
    # La tabla 'historial' puede no existir en SQLite local (solo en Neon/PostgreSQL).
    # Se usa transaction.atomic() como savepoint para evitar invalidar transacciones activas en PostgreSQL.
    using = router.db_for_write(Historial)
    try:
        with transaction.atomic(using=using):
            Historial.objects.using(using).create(**datos)
    except Exception:
        try:
            with transaction.atomic(using=using):
                datos["usuario"] = None
                Historial.objects.using(using).create(**datos)
        except Exception:
            pass  # Auditoría opcional: no bloquear la operación del usuario
            logger.error(
                "No se pudo registrar la actividad en el historial: %s/%s",
                accion,
                modulo,
                exc_info=True,
            )
