import os

from django.core.exceptions import ImproperlyConfigured

from .prod import *  # noqa: F401,F403
from .prod import CSRF_TRUSTED_ORIGINS, OFFLINE_MODE, PASSWORD_RESET_PUBLIC_ORIGIN, remote_database

if OFFLINE_MODE or not remote_database or remote_database["ENGINE"] != "django.db.backends.postgresql":
    raise ImproperlyConfigured("Render requiere DATABASE_URL de PostgreSQL y OFFLINE_MODE=False.")

# Accounts, sessions, and business data share one persistent database in Render.
NEON_PRIMARY = True
PROFILE_PHOTOS_AVAILABLE = False
# Render uses persistent Django connections. A direct Neon connection keeps
# session settings independent of state left on a pooled server connection.
database_host = remote_database["HOST"]
if database_host.endswith(".neon.tech"):
    database_host = database_host.replace("-pooler.", ".", 1)
DATABASES = {"default": {**remote_database, "HOST": database_host}}
DATABASE_ROUTERS = []
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

host = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
if host:
    origin = f"https://{host}"
    CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, origin]
    PASSWORD_RESET_PUBLIC_ORIGIN = PASSWORD_RESET_PUBLIC_ORIGIN or origin
