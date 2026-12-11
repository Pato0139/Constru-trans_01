from .base import *  # noqa: F401,F403

# El servidor local muestra errores genéricos, aunque el entorno tenga DEBUG=True.
DEBUG = False
WHITENOISE_USE_FINDERS = True
# Detecta archivos estáticos agregados durante una sesión de desarrollo.
WHITENOISE_AUTOREFRESH = True
SERVIR_MEDIA_LOCAL = True
# Mantener espejo local SQLite sincronizado con Neon (celador + señales) para lectura rápida en modo remoto.
AISLAR_BD_LOCAL = os.getenv("AISLAR_BD_LOCAL", "0").lower() in {"1", "true", "yes"}
LECTURA_RAPIDA_ESPEJO_LOCAL = os.getenv("LECTURA_RAPIDA_ESPEJO_LOCAL", "1").lower() in {"1", "true", "yes"}
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

# El backend de correo (SMTP o consola) se toma de la configuración del proyecto
# en .env. Así los enlaces de recuperación sí se envían durante el desarrollo.

# CACHES más simple (para dev, sin Redis si lo hubiera en base)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "constru-trans-dev",
    }
}

# ------------------------------------------------------------
# Aislamiento de caché durante la ejecución de tests.
# LocMemCache es global al proceso: el contador de warnings de
# seguridad por IP (config/security.py) se filtraba entre tests y
# provocaba 403 por IP "bloqueada" en la suite (14 fallos).
# ------------------------------------------------------------
import sys as _sys

if "test" in _sys.argv or "pytest" in _sys.modules:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
