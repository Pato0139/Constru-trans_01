import os

from django.core.exceptions import ImproperlyConfigured

_render_host = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if _render_host and not os.getenv("ALLOWED_HOSTS", "").strip():
    os.environ["ALLOWED_HOSTS"] = _render_host

from .prod import *  # noqa: E402,F401,F403
from .prod import (  # noqa: E402
    ALLOWED_HOSTS,
    CSRF_TRUSTED_ORIGINS,
    OFFLINE_MODE,
    PASSWORD_RESET_PUBLIC_ORIGIN,
    remote_database,
)

if OFFLINE_MODE or not remote_database or remote_database["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured("Render requiere DATABASE_URL de PostgreSQL y OFFLINE_MODE=False.")

# Accounts, sessions, and business data share one persistent database in Render.
NEON_PRIMARY = True
PROFILE_PHOTOS_IN_DATABASE = True
DATABASES = {"default": remote_database}
DATABASE_ROUTERS = []
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

if _render_host:
    if _render_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS = [*ALLOWED_HOSTS, _render_host]
    origin = f"https://{_render_host}"
    if origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, origin]
    PASSWORD_RESET_PUBLIC_ORIGIN = PASSWORD_RESET_PUBLIC_ORIGIN or origin
