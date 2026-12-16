import logging
from urllib.parse import urlsplit

from django.contrib.auth import logout
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import Resolver404, resolve

from config.db_preference import (
    PREF_AUTO,
    PREF_LOCAL,
    PREF_REMOTA,
    clear_db_preference,
    set_db_preference,
    set_es_peticion_lectura,
)
from config.security import (
    BloqueoIP,
    _respuesta_no_autorizada,
    contar_warnings_ventana,
    ip_esta_bloqueada,
    obtener_ip,
    registrar_evento,
    registrar_warning,
)
from config.superadmin_lock import es_superadmin_global
from config.utils import conexion_remota_disponible

logger = logging.getLogger(__name__)


class ListActionRedirectMiddleware:
    """Keep list filters when an AJAX POST redirects back to the same list."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        source = request.headers.get("X-App-List-Location")
        if request.method != "POST" or not source or response.status_code not in {302, 303}:
            return response

        try:
            current = urlsplit(source)
            destination = urlsplit(response.get("Location", ""))
        except ValueError:
            return response
        if (
            not current.netloc
            and not current.scheme
            and current.query
            and destination.path.startswith("/")
            and not destination.path.startswith("//")
            and not destination.scheme
            and not destination.netloc
            and current.path == destination.path
            and not destination.query
        ):
            response["Location"] = destination._replace(query=current.query).geturl()
        return response


BLOCKED_PATH_WHITELIST = (
    "/licensing/",
    "/static/",
    "/media/",
    "/__reload__/",
    "/usuarios/login/",
    "/usuarios/logout/",
    "/usuarios/registro/",
    "/usuarios/recuperar/",
    "/usuarios/captcha/",
    "/usuarios/bd/cambiar/",
    "/admin/",
)

AUTH_DB_PATHS = (
    "/usuarios/login/",
    "/usuarios/recuperar/",
    "/usuarios/captcha/",
)


def _namespace_from_path(path):
    """Determina el app_namespace / nombre de módulo a partir del path de URL."""
    parts = [p for p in path.split("/") if p]
    if not parts:
        return "inicio"
    first = parts[0]
    if first in {
        "usuarios",
        "clientes",
        "catalogo",
        "compras",
        "pedidos",
        "pagos",
        "reportes",
        "auditoria",
        "logistica",
        "ia",
        "ayuda",
        "licensing",
        "inicio",
    }:
        return first
    return None


_NAMESPACES_OBSOLETOS = {
    "inventario": "catalogo",
    "transporte": "logistica",
    "gestion_pedidos": "pedidos",
    "novedades": "logistica",
    "historial": "auditoria",
    "ordenes": "pedidos",
    "facturacion": "pagos",
}

_PATH_PREFIXES_OBSOLETOS = {
    "/inventario": "/catalogo",
    "/transporte": "/logistica",
    "/gestion_pedidos": "/pedidos",
    "/novedades": "/logistica",
    "/historial": "/auditoria",
    "/ordenes": "/pedidos",
    "/facturacion": "/pagos",
}

_NAMESPACE_ROLES = {
    "catalogo": {"admin"},
    "compras": {"admin"},
    "logistica": {"admin", "conductor"},
    "reportes": {"admin"},
    "auditoria": {"admin"},
    "pedidos": {"admin", "cliente"},
    "pagos": {"admin", "cliente"},
    "inicio": {"admin", "cliente", "conductor"},
    "ia": {"admin", "cliente", "conductor"},
    "ayuda": {"admin", "cliente", "conductor"},
    "licensing": {"admin", "cliente", "conductor"},
}


_USUARIOS_URLNAMES_ROLES = {
    "lista_usuarios": {"admin"},
    "crear_usuario": {"admin"},
    "eliminar_usuario": {"admin"},
    "toggle_estado_usuario": {"admin"},
    "editar_usuario": {"admin"},
    "lista_conductores": {"admin"},
    "asignar_vehiculo_conductor": {"admin"},
    "panel_conductor": {"conductor", "admin"},
    "pedidos_conductor": {"conductor", "admin"},
    "mis_entregas": {"conductor", "admin"},
    "iniciar_entrega": {"conductor", "admin"},
    "finalizar_entrega": {"conductor", "admin"},
    "detalle_entrega_conductor": {"conductor", "admin"},
}


_PEDIDOS_URLNAMES_ROLES = {
    "calcular_total": {"admin"},
    "eliminar_detalle": {"admin"},
    "agregar_materiales": {"admin"},
    "lista_pedidos_admin": {"admin"},
    "lista_entregas_admin": {"admin"},
    "ver_pedido_admin": {"admin", "cliente", "conductor"},
    "estado_pedido_api": {"admin", "cliente", "conductor"},
    "crear_orden": {"admin"},
    "detalle_orden": {"admin"},
    "crear_pedido_admin": {"admin"},
    "asignar_entrega": {"admin"},
    "crear_pedido": {"cliente", "admin"},
    "listar_pedidos": {"admin", "cliente"},
    "detalle_pedido": {"admin", "cliente"},
}

_LOGISTICA_URLNAMES_ROLES = {
    "lista_vehiculos": {"admin"},
    "crear_vehiculo": {"admin"},
    "editar_vehiculo": {"admin"},
    "eliminar_vehiculo": {"admin"},
    "crear_entrega": {"admin"},
    "lista_entregas": {"admin", "conductor"},
    "detalle_entrega": {"admin", "conductor"},
    "lista_novedades_admin": {"admin"},
    "crear_novedad": {"admin", "conductor", "cliente"},
    "mis_novedades": {"admin", "conductor", "cliente"},
    "agregar_seguimiento": {"admin", "conductor", "cliente"},
    "registrar_novedad": {"admin", "conductor", "cliente"},
    "responder_seguimiento": {"admin"},
    "seguimiento_novedad": {"admin", "conductor", "cliente"},
}


_URLNAMES_BY_ROLE_EXTRA = {
    "clientes": {
        "panel_cliente": {"cliente"},
        "mis_pedidos": {"cliente"},
        "mis_pagos": {"cliente"},
        "perfil_cliente": {"cliente"},
        "seguimiento_pedidos": {"cliente"},
        "historial_pedidos": {"cliente"},
        "crear_pedido": {"cliente", "admin"},
        "editar_pedido": {"cliente", "admin"},
        "cancelar_pedido": {"cliente", "admin"},
        "lista_clientes": {"admin"},
        "detalle_cliente": {"admin"},
        "editar_cliente": {"admin"},
    },
    "pedidos": _PEDIDOS_URLNAMES_ROLES,
    "logistica": _LOGISTICA_URLNAMES_ROLES,
    "catalogo": {
        "lista_materiales": {"admin"},
        "crear_material": {"admin"},
        "editar_material": {"admin"},
        "eliminar_material": {"admin"},
        "stock": {"admin"},
        "movimientos": {"admin"},
        "tipos_lista": {"admin"},
        "unidades_lista": {"admin"},
        "marcas_lista": {"admin"},
        "crear_marca": {"admin"},
        "editar_marca": {"admin"},
        "eliminar_marca": {"admin"},
    },
    "auditoria": {
        "lista_auditoria": {"admin"},
    },
    "compras": {
        "lista_compras": {"admin"},
        "crear_compra": {"admin"},
        "detalle_compra": {"admin"},
        "proveedores_lista": {"admin"},
        "proveedor_form": {"admin"},
    },
    "pagos": {
        "lista_pagos": {"admin", "cliente"},
        "registrar_pago_pedido": {"cliente", "admin"},
        "revisar_pago_pedido": {"admin"},
        "gestion_pagos": {"admin"},
        "historial_pagos": {"admin"},
        "revisar_pago": {"admin"},
        "detalle_pago": {"admin", "cliente"},
        "registrar_pago": {"cliente", "admin"},
        "lista_facturas": {"admin"},
        "mis_facturas": {"cliente"},
        "mis_pagos": {"cliente"},
        "detalle_factura": {"admin", "cliente"},
        "descargar_factura": {"admin", "cliente"},
        "descargar_factura_pedido": {"admin", "cliente"},
    },
}


class RoleNamespaceMiddleware:
    """
    Middleware de SEGURIDAD EN PROFUNDA — Red de seguridad a nivel de URL namespace
    y url_name.

    Se ejecuta ANTES de cualquier vista y valida:
      1. Whitelist de paths públicos (login, static, etc.) → pasa
      2. Superadmin o Administrador Global → pasa TODO
      3. Namespace general (primer nivel /xxx/) en _NAMESPACE_ROLES
      4. url_name granular por app
      5. Si no se permite el rol → dispara cadena de seguridad:
           · Registrar warning en ventana de tiempo
           · Registrar SecurityEvent con detalles
           · Si se supera SECURITY_MAX_WARNINGS → BLOQUEO POR IP
           · Devuelve respuesta 403 de seguridad con alerta visual
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info or "/"

        # Si la protección falla por cualquier causa (BD, imports, etc.)
        # NO romper el sitio; caer al comportamiento normal y registrar warning.
        try:
            if any(path.startswith(p) for p in BLOCKED_PATH_WHITELIST):
                return self.get_response(request)

            user = getattr(request, "user", None)
            if user is None or not getattr(user, "is_authenticated", False):
                return self.get_response(request)

            is_super = es_superadmin_global(user)
            if is_super:
                return self.get_response(request)

            user_role = getattr(user, "rol", None)
            ip = obtener_ip(request)
            namespace = _namespace_from_path(path)

            try:
                match = resolve(path)
            except Resolver404:
                match = None

            app_name = (match.app_name or match.namespace or "") if match else ""
            url_name = match.url_name if match else None
            es_panel_de_rol = (app_name, url_name) in {
                ("usuarios", "panel_conductor"),
                ("clientes", "panel_cliente"),
            }
            perms_extra = _URLNAMES_BY_ROLE_EXTRA.get(app_name, {})
            allowed_roles_url = perms_extra.get(url_name)
            if not allowed_roles_url and app_name == "usuarios":
                allowed_roles_url = _USUARIOS_URLNAMES_ROLES.get(url_name)

            allowed_roles_ns = _NAMESPACE_ROLES.get(namespace)
            if (
                allowed_roles_ns is not None
                and user_role not in allowed_roles_ns
                and not (allowed_roles_url and user_role in allowed_roles_url)
            ):
                return self._violacion(
                    request,
                    ip,
                    user_role,
                    cerrar_sesion=es_panel_de_rol,
                    detalle={
                        "causa": "namespace_restringido",
                        "namespace": namespace,
                        "roles_permitidos": sorted(allowed_roles_ns),
                        "path": path,
                    },
                )

            if match:
                try:
                    from django.conf import settings

                    if settings.DEBUG:
                        for old_prefix, new_prefix in _PATH_PREFIXES_OBSOLETOS.items():
                            if path.startswith(old_prefix):
                                logger.error(
                                    "[MW-DEPRECATED] Path '%s' usa PREFIJO OBSOLETO '%s' — debe migrarse a '%s'. path=%s",
                                    path,
                                    old_prefix,
                                    new_prefix,
                                    path,
                                )
                        if app_name in _NAMESPACES_OBSOLETOS:
                            logger.error(
                                "[MW-DEPRECATED] Namespace OBSOLETO '%s' detectado en request — migrar a '%s'. path=%s url=%s:%s",
                                app_name,
                                _NAMESPACES_OBSOLETOS[app_name],
                                path,
                                app_name,
                                url_name,
                            )
                except Exception:
                    pass

                if allowed_roles_url and user_role not in allowed_roles_url:
                    return self._violacion(
                        request,
                        ip,
                        user_role,
                        cerrar_sesion=es_panel_de_rol,
                        detalle={
                            "causa": "url_restringida",
                            "app_name": app_name,
                            "url_name": url_name,
                            "roles_permitidos": sorted(allowed_roles_url),
                            "path": path,
                        },
                    )
        except Exception as _exc:
            logger.error(
                "RoleNamespaceMiddleware falló (no aplicará filtros) — path=%s error=%s",
                path,
                _exc,
                exc_info=True,
            )
        return self.get_response(request)

    @staticmethod
    def _violacion(request, ip, user_role, detalle, *, cerrar_sesion=False):
        try:
            registrar_warning(ip)
        except Exception:
            pass
        try:
            registrar_evento(
                request,
                "role_violation",
                gravedad="high",
                detalles=detalle,
            )
        except Exception:
            pass
        try:
            logger.warning(
                "[SEC-MW] role_violation ip=%s user=%s (%s) path=%s detalle=%s warnings=%s",
                ip,
                getattr(request.user, "username", "?"),
                user_role,
                request.path,
                detalle,
                contar_warnings_ventana(ip)[0],
            )
        except Exception:
            pass
        try:
            response = _respuesta_no_autorizada(
                request,
                detalles={
                    "rol_usuario": user_role,
                    **detalle,
                },
            )
        except Exception as exc:
            logger.error(
                "_respuesta_no_autorizada no renderizó (¿template no encontrado?): %s", exc
            )
            response = HttpResponseForbidden(
                "Acceso no autorizado. Intento registrado en el sistema de seguridad."
            )

        if cerrar_sesion:
            try:
                logout(request)
            except Exception:
                logger.exception("No se pudo cerrar la sesión tras un acceso a un panel restringido.")
                return response
            if response.get("X-IP-Blocked") != "1":
                return redirect("usuarios:login")
        return response


class DatabasePreferenceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.conf import settings

        if getattr(settings, "OFFLINE_MODE", False):
            set_db_preference(PREF_LOCAL)
            try:
                return self.get_response(request)
            finally:
                clear_db_preference()

        # Authentication must use the same user store regardless of a stale
        # local/remote preference cookie from a previous browser session.
        es_ruta_auth = any(request.path_info.startswith(path) for path in AUTH_DB_PATHS)
        if es_ruta_auth:
            pref = PREF_AUTO
        else:
            pref = request.COOKIES.get("bd_preferida")
            if not pref:
                pref = request.session.get("bd_preferida", PREF_AUTO)

        preferencia_solicitada = pref
        es_lectura = request.method in ("GET", "HEAD")
        usar_espejo = (
            es_lectura
            and not es_ruta_auth
            and "local" in settings.DATABASES
            and not getattr(settings, "AISLAR_BD_LOCAL", False)
            and getattr(settings, "LECTURA_RAPIDA_ESPEJO_LOCAL", True)
        )
        if pref == PREF_AUTO and not usar_espejo and conexion_remota_disponible():
            pref = PREF_REMOTA

        set_db_preference(pref)
        set_es_peticion_lectura(es_lectura)
        try:
            response = self.get_response(request)
            if pref == PREF_REMOTA and preferencia_solicitada == PREF_LOCAL:
                request.session["bd_preferida"] = PREF_REMOTA
                response.set_cookie(
                    "bd_preferida",
                    PREF_REMOTA,
                    max_age=31536000,
                    httponly=True,
                    samesite="Lax",
                )
            return response
        finally:
            clear_db_preference()


class SecurityMiddleware:
    """
    Middleware que:
    1. Detecta si la IP está bloqueada y le muestra página de bloqueo en TODO el sitio
       (excepto whitelist de licensing/static/usuarios/login).
    2. Cuenta warnings pendientes y expone la info al template (para alertas front).
    3. Inyecta headers de alerta para que el frontend muestre toast.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info or "/"

        skip_check = any(path.startswith(p) for p in BLOCKED_PATH_WHITELIST)

        ip = obtener_ip(request)
        if not skip_check:
            try:
                esta_bloq = ip_esta_bloqueada(ip)
            except Exception as _exc:
                logger.warning("SecurityMiddleware no pudo verificar bloqueo IP: %s", _exc)
                esta_bloq = False
            if esta_bloq:
                bloqueo = BloqueoIP.obtener_bloqueo_vigente(ip)
                horas = None
                if bloqueo and bloqueo.expira_en:
                    from django.utils import timezone

                    delta = bloqueo.expira_en - timezone.now()
                    horas = max(0, round(delta.total_seconds() / 3600))
                    if horas <= 0:
                        horas = "< 1"
                context = {
                    "ip": ip,
                    "bloqueo": bloqueo,
                    "horas_restantes": horas,
                }
                try:
                    response = render(
                        request, "errors/ip_blocked.html", context=context, status=403
                    )
                except Exception:
                    response = HttpResponseForbidden(
                        f"Tu IP ({ip}) ha sido bloqueada temporalmente por medidas de seguridad. "
                        "Contacta a soporte."
                    )
                response["X-IP-Blocked"] = "1"
                return response

        response = self.get_response(request)

        try:
            if response.status_code == 403 and not skip_check:
                num_w, _ = contar_warnings_ventana(ip)
                response["X-Security-Warnings"] = str(num_w)
                if num_w > 0:
                    response["X-Security-Alert"] = "1"
        except Exception:
            pass

        return response

    def process_exception(self, request, exception):
        if isinstance(exception, PermissionError):
            try:
                registrar_evento(request, "security_warning", gravedad="warning")
            except Exception:
                pass
        return None


class SessionVersionMiddleware:
    """Invalida sesiones activas de usuarios bloqueados o con sesión invalidada."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user and user.is_authenticated:
            session_ver = request.session.get("session_version", 0)
            if hasattr(user, "session_version") and session_ver != user.session_version:
                logout(request)
        return response
