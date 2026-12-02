from django.conf import settings
from django.contrib import admin
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import include, path
from django.views.static import serve as static_serve

from config import views as core_views

_SENSITIVE_MEDIA_PREFIXES = (
    "comprobantes/",
    "pagos/",
    "evidencias/",
    "documentos/",
    "facturas/",
    "reportes/",
    "novedades/",
)


def servir_media_protegida(request, path):
    """Sirve archivos de MEDIA_ROOT exigiendo sesión autenticada en carpetas sensibles."""
    normalized = (path or "").lstrip("/").replace("\\", "/")
    if any(normalized.startswith(prefix) for prefix in _SENSITIVE_MEDIA_PREFIXES):
        if not request.user.is_authenticated:
            return HttpResponseForbidden("Autenticación requerida para acceder a este documento.")
    return static_serve(request, path, document_root=settings.MEDIA_ROOT)


def redirect_password_reset_confirm(request, uidb64, token):
    return redirect("usuarios:password_reset_confirm", uidb64=uidb64, token=token)


urlpatterns = [
    path("admin/", admin.site.urls),
    # Licensing
    path("licensing/", include("apps.licensing.urls")),
    # Apps
    path("usuarios/", include("apps.usuarios.urls")),
    path("clientes/", include("apps.clientes.urls")),
    path("catalogo/", include("apps.catalogo.urls")),
    path("compras/", include("apps.compras.urls")),
    path("pedidos/", include("apps.pedidos.urls")),
    path("pagos/", include("apps.pagos.urls")),
    path("reportes/", include("apps.reportes.urls")),
    path("auditoria/", include("apps.auditoria.urls")),
    path("logistica/", include("apps.logistica.urls")),
    path("ia/", include("apps.ia.urls")),
    path("ayuda/", include("apps.ayuda.urls")),
    path("", include(([path("", core_views.inicio, name="inicio")], "inicio"))),
    # ===== Redirecciones de recuperación de contraseña a usuarios =====
    path("password-reset/", lambda r: redirect("usuarios:password_reset"), name="password_reset"),
    path(
        "password-reset/done/",
        lambda r: redirect("usuarios:password_reset_done"),
        name="password_reset_done",
    ),
    path("reset/<uidb64>/<token>/", redirect_password_reset_confirm, name="password_reset_confirm"),
    path(
        "reset/done/",
        lambda r: redirect("usuarios:password_reset_complete"),
        name="password_reset_complete",
    ),
]

if settings.DEBUG or getattr(settings, "SERVIR_MEDIA_LOCAL", False):
    media_prefix = settings.MEDIA_URL.lstrip("/")
    urlpatterns += [
        path(f"{media_prefix}<path:path>", servir_media_protegida, name="media_protegida"),
    ]
