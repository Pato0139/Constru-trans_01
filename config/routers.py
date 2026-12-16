import sys

from config.db_preference import (
    PREF_LOCAL,
    PREF_REMOTA,
    es_peticion_lectura,
    get_db_preference,
)
from config.utils import conexion_remota_disponible

# Apps de Django que SIEMPRE deben vivir en la BD default (local)
# para evitar conflictos de sesión entre bases de datos.
_APPS_LOCALES = {"sessions", "auth", "usuarios", "contenttypes", "admin"}
# Modelos dentro de apps locales que SÍ son datos compartidos entre equipos en Neon
_MODELOS_COMPARTIDOS = {"usuarios.Notificacion"}


class EnrutadorInventario:
    def _elegir_bd(self):
        from django.conf import settings

        if getattr(settings, "OFFLINE_MODE", False):
            return "local"
        if "pytest" in sys.modules or "test" in sys.argv:
            return "default"

        pref = get_db_preference()

        if pref == PREF_LOCAL:
            return "local"

        if pref == PREF_REMOTA and conexion_remota_disponible():
            return "remota"

        # PREF_AUTO o remota pedida pero no disponible -> fallback a local
        if conexion_remota_disponible():
            return "remota"
        return "local"

    def _puede_leer_desde_espejo_local(self, model) -> bool:
        """
        En modo Remoto (Neon), permite que las peticiones de navegación (GET/HEAD)
        lean desde la réplica local SQLite mantenida al día por las señales y el Celador,
        evitando latencia de red hacia Neon sin perder consistencia en escrituras (POST).
        """
        from django.conf import settings
        from django.db import connections

        if not getattr(settings, "LECTURA_RAPIDA_ESPEJO_LOCAL", True):
            return False
        if getattr(settings, "AISLAR_BD_LOCAL", False):
            return False
        if "local" not in settings.DATABASES:
            return False
        if not es_peticion_lectura():
            return False

        from config.sync_local import MODELOS_SINCRONIZABLES, esta_sincronizando

        if esta_sincronizando():
            return False
        if model._meta.label not in MODELOS_SINCRONIZABLES:
            return False
        try:
            if "remota" in connections and connections["remota"].in_atomic_block:
                return False
        except Exception:
            pass
        return True

    @staticmethod
    def _en_transaccion_local() -> bool:
        try:
            from django.db import connections

            return "local" in connections and connections["local"].in_atomic_block
        except Exception:
            return False

    def _resolver_alias_local(self, alias: str, hints: dict) -> str:
        """Evita abrir una segunda conexión SQLite ('default' vs 'local') sobre el mismo archivo."""
        if alias != "default":
            return alias
        instance = hints.get("instance")
        if instance is not None and getattr(getattr(instance, "_state", None), "db", None) == "local":
            return "local"
        if self._en_transaccion_local():
            return "local"
        return alias

    def db_for_read(self, model, **hints):
        if model._meta.label in _MODELOS_COMPARTIDOS:
            bd = self._elegir_bd()
            if bd == "remota" and self._puede_leer_desde_espejo_local(model):
                return "local"
            return bd
        if model._meta.app_label in _APPS_LOCALES:
            return self._resolver_alias_local("default", hints)
        bd = self._elegir_bd()
        if bd == "remota" and self._puede_leer_desde_espejo_local(model):
            return "local"
        return bd

    def db_for_write(self, model, **hints):
        instance = hints.get("instance")
        if (
            instance is not None
            and getattr(getattr(instance, "_state", None), "db", None) == "local"
            and self._en_transaccion_local()
        ):
            return "local"
        if model._meta.label in _MODELOS_COMPARTIDOS:
            return self._elegir_bd()
        if model._meta.app_label in _APPS_LOCALES:
            return self._resolver_alias_local("default", hints)
        return self._elegir_bd()

    def allow_relation(self, obj1, obj2, **hints):
        return True

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db in {"default", "local", "remota"}:
            return True
        return False
