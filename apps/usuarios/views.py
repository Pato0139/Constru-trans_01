import logging
import smtplib

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.views.decorators.http import require_GET, require_http_methods, require_POST

User = get_user_model()
from django.contrib.auth.views import PasswordResetDoneView, PasswordResetView
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Exists, F, OuterRef, Prefetch, Q, Sum, Value
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.timezone import now

from apps.catalogo.models import MaterialConstruccion as Material
from apps.logistica.forms import AsignarVehiculoForm
from apps.logistica.models import ConductorVehiculo
from apps.logistica.services import notificar_reserva_vehiculo
from apps.pedidos.models import Pedido
from apps.pedidos.utils import filtrar_pedidos_con_pago_recibido
from apps.usuarios.weather import get_route_weather
from config.db_preference import (
    PREF_LOCAL,
    PREF_REMOTA,
    debe_usar_bd_remota,
    get_db_preference,
    invalidate_connection_cache,
)
from config.security import (
    _respuesta_no_autorizada,
    admin_required,
    obtener_ip,
    registrar_evento,
    registrar_warning,
    role_required,
)
from config.superadmin_lock import es_superadmin_global
from config.sync import (
    sync_all_usuarios,  # noqa: F401 (usado por apps/usuarios/tests/test_password_reset.py)
)
from config.utils import conexion_remota_disponible, registrar_actividad
from config.validators import telefono_validator

from .captcha import generar_reto_captcha, validar_token_captcha, verificar_reto_captcha
from .forms import CustomPasswordResetForm, FotoPerfilForm, LoginForm, RegistroForm
from .models import Conductor, Notificacion, Usuario
from .reportes import generar_reporte_usuario, generar_reporte_usuario_pdf
from .utils import (
    contiene_solo_numeros,
    limpiar_documento,
    limpiar_telefono,
    normalizar_telefono,
)

logger = logging.getLogger(__name__)

LOGIN_REMEMBER_COOKIE = "constru_trans_login"
LOGIN_REMEMBER_SECONDS = 1209600

from django.core.signing import BadSignature, TimestampSigner

_REMEMBER_SIGNER = TimestampSigner(salt="constru-trans-remember")

def _crear_token_remember(user_id, session_version=0):
    """Crea un token firmado para la cookie remember-me."""
    return _REMEMBER_SIGNER.sign_object({"uid": int(user_id), "sv": int(session_version)})

def _verificar_token_remember(token, max_age=LOGIN_REMEMBER_SECONDS):
    """Verifica y decodifica el token remember-me. Retorna (user_id, session_version) o (None, None)."""
    try:
        obj = _REMEMBER_SIGNER.unsign_object(token, max_age=max_age)
        return obj.get("uid"), obj.get("sv", 0)
    except (BadSignature, KeyError, TypeError):
        return None, None

def _buscar_qs_por_rol(rol, query=None):
    qs = Usuario.objects.order_by("-id")
    if rol is not None:
        qs = qs.filter(rol=rol)
    if query:
        qs = qs.filter(
            Q(nombres__icontains=query) | Q(email__icontains=query) | Q(documento__icontains=query)
        )
    return qs


def _fusionar_listas_usuarios(qs_local, qs_remota):
    """Fusiona dos querysets/listas de usuarios evitando duplicados por id."""
    seen = set()
    merged = []
    for obj in list(qs_local) + list(qs_remota):
        if obj.id in seen:
            continue
        seen.add(obj.id)
        merged.append(obj)
    merged.sort(key=lambda u: u.id, reverse=True)
    return merged


def _lista_usuarios_unificada_por_rol(rol, query=None):
    """
    Devuelve la lista de usuarios unificada (local + remota si está disponible).

    Optimización anti-hang:
      - Si el usuario ya eligió PREF_LOCAL, NO consultamos remota (ya se salió de la nube).
      - Solo consultamos remota si NO hay PREF_LOCAL y hay caché positiva (para no
        disparar un TCP connect de 2s+ en cada request cuando la nube está offline).
    """
    from django.conf import settings
    from django.core.cache import cache

    qs = _buscar_qs_por_rol(rol, query)
    qs_local = qs.using("default").annotate(origen_reporte=Value("default"))
    qs_remota = []

    preferencia_actual = get_db_preference()
    if preferencia_actual == PREF_LOCAL:
        return list(qs_local)

    remota_ok_cache = cache.get("core:conexion_remota_disponible")
    if remota_ok_cache is False:
        return list(qs_local)

    if "remota" not in settings.DATABASES:
        return list(qs_local)

    if remota_ok_cache is None:
        remota_disponible = conexion_remota_disponible()
    else:
        remota_disponible = remota_ok_cache

    if remota_disponible:
        try:
            qs_remota = list(qs.using("remota").annotate(origen_reporte=Value("remota")))
        except Exception:
            qs_remota = []

    return _fusionar_listas_usuarios(qs_local, qs_remota)


@admin_required
def lista_usuarios(request):
    from config.pagination import paginar_queryset

    query = request.GET.get("q")
    active_tab = request.GET.get("tab", "general")

    # Una sola consulta unificada (en lugar de 4 consultas completas a local+remota)
    todos = _lista_usuarios_unificada_por_rol(None, query)
    clientes_all = [u for u in todos if getattr(u, "rol", "") == "cliente"]
    conductores_all = [u for u in todos if getattr(u, "rol", "") == "conductor"]
    admins_all = [u for u in todos if getattr(u, "rol", "") == "admin"]

    usuarios_todos = paginar_queryset(request, todos, per_page=15, param="page_general")
    clientes = paginar_queryset(request, clientes_all, per_page=15, param="page_clientes")
    conductores = paginar_queryset(request, conductores_all, per_page=15, param="page_conductores")
    admins = paginar_queryset(request, admins_all, per_page=15, param="page_admins")

    context = {
        "usuarios_todos": usuarios_todos,
        "clientes": clientes,
        "conductores": conductores,
        "admins": admins,
        "total_usuarios_todos": len(todos),
        "total_clientes": len(clientes_all),
        "total_conductores": len(conductores_all),
        "total_admins": len(admins_all),
        "query": query,
        "active_tab": active_tab,
    }
    return render(request, "usuarios/lista.html", context)


@admin_required
@require_GET
def descargar_reporte_usuario(request, id, formato):
    origen = request.GET.get("origen", "default")
    if formato not in {"pdf", "excel"} or origen not in {"default", "remota"}:
        raise Http404
    if origen == "remota" and (
        get_db_preference() == PREF_LOCAL or not conexion_remota_disponible()
    ):
        raise Http404

    usuario = get_object_or_404(Usuario.objects.using(origen), pk=id)
    if usuario.es_superadmin and not es_superadmin_global(request.user):
        raise PermissionDenied

    if formato == "pdf":
        response = HttpResponse(content_type="application/pdf")
        generar_reporte_usuario_pdf(usuario, response)
        extension = "pdf"
    else:
        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        generar_reporte_usuario(usuario).save(response)
        extension = "xlsx"
    response["Content-Disposition"] = f'attachment; filename="reporte_usuario_{usuario.pk}.{extension}"'
    response["Cache-Control"] = "private, no-store"
    return response


def buscar_usuarios_generales(query=None):
    """
    Lógica unificada para buscar usuarios por nombre, email o documento.
    Optimizado con select_related para evitar N+1 en plantillas.
    Versión unificada (local + remota) para vistas que aún la usen.
    """
    return _lista_usuarios_unificada_por_rol(None, query)


def buscar_conductores(query=None):
    conductores = Usuario.objects.filter(rol="conductor")
    if query:
        conductores = conductores.filter(
            Q(nombres__icontains=query)
            | Q(apellidos__icontains=query)
            | Q(email__icontains=query)
            | Q(documento__icontains=query)
            | Q(telefono__icontains=query)
        )
    return conductores


# =====================================================================
# REGISTRO
# =====================================================================


def registro(request):
    if request.method == "POST":
        form = RegistroForm(request.POST)
        if not form.is_valid():
            error_msg = "Revise los datos ingresados e intente nuevamente."
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse(
                    {
                        "status": "error",
                        "message": error_msg,
                        "errors": {
                            field: [str(error) for error in errors]
                            for field, errors in form.errors.items()
                        },
                    },
                    status=400,
                )
            messages.error(request, error_msg)
            return render(request, "usuarios/registro.html", {"form": form}, status=400)

        data = form.cleaned_data
        nombres = data["nombres"]
        apellidos = data["apellidos"]
        correo = data["correo"].casefold()
        contrasena = data["contrasena"]
        telefono = data["telefono"]
        tipo_documento = data["tipo_documento"]
        documento = data["documento"]
        pais_codigo = data["pais_codigo"]

        try:
            telefono_completo = f"{pais_codigo}{telefono}"
            nuevo_usuario = User.objects.db_manager("default").create_user(
                username=correo,
                email=correo,
                password=contrasena,
                nombres=nombres,
                apellidos=apellidos,
                telefono=telefono_completo,
                rol="cliente",
                tipo_documento=tipo_documento,
                documento=documento,
                estado="activo",
                sincronizado=False,
            )

            # Cerrar cualquier sesión previa para evitar confusiones de rol (ej. admin previo)
            if request.user.is_authenticated:
                logout(request)

            # Iniciar sesión automáticamente con la nueva cuenta de cliente
            nuevo_usuario.backend = "apps.usuarios.backends.EmailOrUsernameBackend"
            login(request, nuevo_usuario)
            request.session["session_version"] = nuevo_usuario.session_version

            dest_url = reverse("clientes:panel_cliente")
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse(
                    {
                        "status": "success",
                        "message": "¡Cuenta creada exitosamente! Bienvenido/a a Constru-trans.",
                        "redirect_url": dest_url,
                    }
                )
            messages.success(request, "¡Cuenta creada exitosamente! Bienvenido/a a Constru-trans.")
            return redirect(dest_url)

        except IntegrityError:
            logger.warning("Conflicto al registrar la cuenta %s", correo, exc_info=True)
            error_msg = (
                "No se pudo completar el registro. Verifique si el correo o documento ya existen."
            )
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "error", "message": error_msg}, status=400)
            messages.error(request, error_msg)
            return render(request, "usuarios/registro.html", {"form": form}, status=400)
        except DatabaseError:
            logger.exception("Error de base de datos durante el registro de %s", correo)
            error_msg = "No fue posible completar el registro en este momento. Inténtelo más tarde."
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "error", "message": error_msg}, status=500)
            messages.error(request, error_msg)
            return render(request, "usuarios/registro.html", {"form": form}, status=500)

    # Si un usuario autenticado entra por GET a registrarse, cerramos la sesión previa
    if request.user.is_authenticated:
        logout(request)

    form = RegistroForm()
    context = {"form": form}
    return render(request, "usuarios/registro.html", context)


# =====================================================================
# LOGIN
# =====================================================================


@require_http_methods(["GET"])
def captcha_generar_reto(request):
    """Genera un reto CAPTCHA visual (imagen PNG distorsionada) guardado en sesión."""
    reto = generar_reto_captcha(request)
    response = JsonResponse(reto)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


@require_POST
def captcha_verificar_reto(request):
    """Valida la respuesta del reto CAPTCHA del lado del servidor."""
    import json as _json

    if request.content_type and "application/json" in request.content_type:
        try:
            payload = _json.loads(request.body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            payload = {}
        challenge_id = payload.get("challenge_id", "")
        answer = payload.get("answer", "")
    else:
        challenge_id = request.POST.get("challenge_id", "")
        answer = request.POST.get("answer", "")

    ok, data = verificar_reto_captcha(request, challenge_id, answer)
    response = JsonResponse(data, status=200 if ok else 400)
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


def login_usuario(request):
    if request.user.is_authenticated:
        usuario = request.user
        if usuario.rol == "admin":
            return redirect("usuarios:panel")
        elif usuario.rol == "cliente":
            return redirect("clientes:panel_cliente")
        elif usuario.rol == "conductor":
            return redirect("usuarios:panel_conductor")
        return redirect("usuarios:panel")

    modo_local = not getattr(settings, "NEON_PRIMARY", False) and not conexion_remota_disponible()

    if request.method == "POST":
        # Rate-limiting por IP: bloquear tras 10 intentos fallidos en 5 minutos
        from django.core.cache import cache
        ip = obtener_ip(request)
        rate_key = f"login_rate:{ip}"
        intentos_ip = cache.get(rate_key, 0)
        if intentos_ip >= 10:
            error_message = (
                "Demasiados intentos desde tu red. "
                "Espera 5 minutos antes de intentar novamente."
            )
            messages.error(request, error_message)
            context = {"modo_local": modo_local}
            return render(request, "usuarios/login.html", context)

        form = LoginForm(request.POST)
        if form.is_valid():
            captcha_token = form.cleaned_data.get("captcha_token", "")
            if not validar_token_captcha(request, captcha_token, consumir=True):
                error_message = "Debes completar el reto de verificación 'No soy un robot'."
                form.add_error("captcha", error_message)
                messages.error(request, error_message)
                if request.headers.get("x-requested-with") == "XMLHttpRequest":
                    return JsonResponse(
                        {"status": "error", "message": error_message}, status=400
                    )
                context = {"form": form, "modo_local": modo_local}
                return render(request, "usuarios/login.html", context)

            identifier = form.cleaned_data.get("username")
            password = form.cleaned_data.get("password")

            user_obj = None
            try:
                user_obj = User.objects.get(username=identifier)
            except User.DoesNotExist:
                try:
                    user_obj = User.objects.get(email__iexact=identifier)
                except User.DoesNotExist:
                    pass

            if user_obj:
                if user_obj.esta_bloqueado():
                    tiempo_restante = user_obj.obtener_tiempo_restante_bloqueo()
                    error_message = (
                        f"Tu cuenta está bloqueada por {tiempo_restante}. "
                        "Intenta más tarde o contacta a soporte."
                    )
                    messages.error(request, error_message)
                    if request.headers.get("x-requested-with") == "XMLHttpRequest":
                        return JsonResponse(
                            {"status": "error", "message": error_message}, status=403
                        )
                    context = {"form": form, "modo_local": modo_local}
                    return render(request, "usuarios/login.html", context)

            # Usa EmailOrUsernameBackend primero (username O email); fallback por email luego.
            user = authenticate(request, username=identifier, password=password)

            if user is None and user_obj is not None:
                # Usuario existía pero authenticate devolvió None.
                # Determinamos la causa real para no penalizar (no contar intento fallido
                # si la contraseña SÍ era correcta y el problema es estado/is_active).
                password_correcto = user_obj.check_password(password)
                if password_correcto:
                    # Contraseña correcta, pero el usuario no pudo pasar por estado.
                    estado = getattr(user_obj, "estado", "activo")
                    is_active = getattr(user_obj, "is_active", True)
                    if estado != "activo" or not is_active:
                        if estado == "suspendido":
                            error_message = (
                                "Tu cuenta se encuentra suspendida. "
                                "Por favor contacta a soporte para más información."
                            )
                        elif estado == "inactivo" or not is_active:
                            error_message = (
                                "Tu cuenta está desactivada. "
                                "Por favor contacta a soporte para reactivarla."
                            )
                        else:
                            error_message = (
                                "Tu cuenta no está disponible actualmente. "
                                "Por favor contacta a soporte."
                            )
                        messages.error(request, error_message)
                        if request.headers.get("x-requested-with") == "XMLHttpRequest":
                            return JsonResponse(
                                {"status": "error", "message": error_message}, status=403
                            )
                        context = {"form": form, "modo_local": modo_local}
                        return render(request, "usuarios/login.html", context)
                else:
                    # Fallback: autenticar usando username del user_obj por si identifier
                    # fue email y backend fallback ModelBackend no acepta email directo.
                    user = authenticate(request, username=user_obj.username, password=password)

            if user is not None:
                user.reiniciar_intentos()
                if user.rol in {"cliente", "conductor"}:
                    user.ensure_profile_for_role()

                if not hasattr(user, "backend"):
                    user.backend = "apps.usuarios.backends.EmailOrUsernameBackend"

                login(request, user)
                request.session["session_version"] = user.session_version

                remember_me = form.cleaned_data.get("remember_me")
                if remember_me:
                    request.session.set_expiry(LOGIN_REMEMBER_SECONDS)
                else:
                    request.session.set_expiry(0)

                try:
                    registrar_actividad(
                        request, "login", "usuarios", user.id, f"Inicio de sesión: {user.username}"
                    )
                except IntegrityError as exc:
                    logger.warning("Conflicto historial en login de %s: %s", user.username, exc)
                except Exception as exc:
                    logger.error("Fallo registrando actividad de login: %s", exc)

                messages.success(request, f"¡Bienvenido de nuevo, {user.nombres}!")

                next_url = request.GET.get("next")
                default_target = (
                    "usuarios:panel"
                    if user.rol == "admin"
                    else "clientes:panel_cliente"
                    if user.rol == "cliente"
                    else "usuarios:panel_conductor"
                    if user.rol == "conductor"
                    else "usuarios:panel"
                )

                redirect_target = default_target
                if next_url and url_has_allowed_host_and_scheme(
                    url=next_url,
                    allowed_hosts={request.get_host()},
                    require_https=request.is_secure(),
                ):
                    # Evitar redirigir a URLs incompatibles con el rol
                    if user.rol == "cliente" and (
                        next_url.startswith("/usuarios/") or next_url.startswith("/admin/")
                    ):
                        redirect_target = default_target
                    elif user.rol == "conductor" and next_url.startswith("/clientes/"):
                        redirect_target = default_target
                    else:
                        redirect_target = next_url

                if request.headers.get("x-requested-with") == "XMLHttpRequest":
                    try:
                        resolved_redirect = reverse(redirect_target)
                    except Exception:
                        resolved_redirect = redirect_target
                    response = JsonResponse(
                        {
                            "status": "success",
                            "message": f"¡Bienvenido de nuevo, {user.nombres}!",
                            "redirect_url": resolved_redirect,
                        }
                    )
                else:
                    response = redirect(redirect_target)

                if remember_me:
                    response.set_cookie(
                        LOGIN_REMEMBER_COOKIE,
                        _crear_token_remember(user.pk, user.session_version),
                        max_age=LOGIN_REMEMBER_SECONDS,
                        secure=request.is_secure(),
                        httponly=True,
                        samesite="Lax",
                    )
                else:
                    response.delete_cookie(LOGIN_REMEMBER_COOKIE, samesite="Lax")

                return response
            else:
                error_message = "Usuario o contraseña incorrectos."
                # Incrementar contador de intentos fallidos por IP
                from django.core.cache import cache
                cache.set(rate_key, intentos_ip + 1, 300)
                if user_obj:
                    user_obj.registrar_intento_fallido()
                    if user_obj.esta_bloqueado():
                        tiempo_restante = user_obj.obtener_tiempo_restante_bloqueo()
                        error_message = f"Demasiados intentos fallidos. Tu cuenta está bloqueada por {tiempo_restante}."
                        messages.error(request, error_message)
                    else:
                        intentos_restantes = (
                            3 - user_obj.intentos_fallidos if user_obj.intentos_fallidos < 3 else 0
                        )
                        if intentos_restantes > 0:
                            error_message = f"Usuario o contraseña incorrectos. Te quedan {intentos_restantes} intento(s)."
                            messages.error(request, error_message)
                        else:
                            messages.error(request, error_message)
                else:
                    messages.error(request, error_message)

                if request.headers.get("x-requested-with") == "XMLHttpRequest":
                    return JsonResponse({"status": "error", "message": error_message}, status=400)
        else:
            error_message = "Por favor corrige los errores en el formulario."
            for field, errors in form.errors.items():
                for error in errors:
                    error_message = f"{field}: {error}"
                    messages.error(request, error_message)

            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                errors_dict = {}
                for field, error_list in form.errors.items():
                    errors_dict[field] = [str(error) for error in error_list]
                return JsonResponse(
                    {
                        "status": "error",
                        "message": error_message,
                        "errors": errors_dict,
                    },
                    status=400,
                )

    else:
        form = LoginForm()

    context = {"form": form, "modo_local": modo_local}
    return render(request, "usuarios/login.html", context)


# =====================================================================
# PANEL ADMIND
# =====================================================================


@login_required
def panel(request):
    usuario = request.user

    if usuario.rol == "admin":
        # Estos valores dependen del flujo de pagos y logística; se leen en vivo
        # para que aprobar o asignar transporte se refleje al volver al panel.
        pedidos_base = Pedido.objects.exclude(
            estado__in=[Pedido.CANCELADO, Pedido.ENTREGADO]
        )
        pendientes_con_pago = filtrar_pedidos_con_pago_recibido(
            pedidos_base.filter(estado=Pedido.PENDIENTE)
        )
        recientes_con_pago = filtrar_pedidos_con_pago_recibido(
            pedidos_base.select_related("usuario", "cliente__usuario", "pago").prefetch_related(
                "entregas__conductor", "entregas__vehiculo"
            ).order_by("-fecha_solicitud", "-codigo_pedido"),
            limite=5,
        )
        usuarios_panel = Usuario.objects.all()
        if getattr(settings, "AISLAR_BD_LOCAL", False) and debe_usar_bd_remota():
            usuarios_panel = usuarios_panel.using("remota")
        context = {
            "pedidos_pendientes": len(pendientes_con_pago),
            "conductores": usuarios_panel.filter(rol="conductor").count(),
            "entregas_hoy": Pedido.objects.filter(
                estado=Pedido.ENTREGADO, fecha_solicitud__date=now().date()
            ).count(),
            "clientes": usuarios_panel.filter(rol="cliente").count(),
            "pedidos_recientes": recientes_con_pago,
        }

        return render(request, "usuarios/panel-admin.html", context)
    elif usuario.rol == "cliente":
        return redirect("clientes:panel_cliente")
    elif usuario.rol == "conductor":
        return panel_conductor(request)

    return redirect("usuarios:login")


@role_required(["admin"])
def copias_seguridad(request):
    from django.core.paginator import Paginator

    from apps.auditoria.models import Historial

    descargas = (
        Historial.objects.using("default")
        .filter(tabla="copias_seguridad", accion="otro")
        .select_related("usuario")
        .order_by("-fecha", "-pk")
    )
    pagina = Paginator(descargas, 20).get_page(request.GET.get("pagina"))
    return render(request, "usuarios/copias_seguridad.html", {"descargas": pagina})


@role_required(["admin"])
@require_http_methods(["GET", "POST"])
def restaurar_backup_db(request):
    import sqlite3
    import zipfile
    from pathlib import Path

    from django.db import connections

    from apps.usuarios.backup_merge import (
        combinar_respaldo_remoto,
        contar_registros_respaldo_remoto,
    )
    from apps.usuarios.backup_restore import restore_sqlite, validar_copia_sqlite

    local = settings.DATABASES["default"]
    es_sqlite = local["ENGINE"] == "django.db.backends.sqlite3"
    bd_local_aislada = es_sqlite and (
        settings.OFFLINE_MODE or getattr(settings, "AISLAR_BD_LOCAL", False)
    )
    disponible = bd_local_aislada and (
        settings.OFFLINE_MODE or get_db_preference() == PREF_LOCAL
    )
    if request.method == "POST":
        archivo = request.FILES.get("copia")
        accion = request.POST.get("accion", "restaurar")
        if accion == "combinar":
            if not disponible:
                messages.error(request, "Cambia a modo local para combinar los datos.")
            elif not archivo or request.POST.get("confirmar") != "si":
                messages.error(request, "Selecciona un ZIP y confirma la combinación.")
            else:
                try:
                    cambios, omitidos = combinar_respaldo_remoto(archivo)
                except (ValueError, TypeError, ValidationError, zipfile.BadZipFile):
                    messages.error(request, "El ZIP no contiene una exportación remota compatible.")
                except DatabaseError:
                    logger.exception("Conflicto al combinar los datos de Neon")
                    messages.error(request, "La combinación encontró un conflicto de datos. La base local se conserva.")
                else:
                    messages.success(request, f"Combinación terminada. Registros agregados o actualizados: {cambios}.")
                    if omitidos:
                        messages.warning(request, f"Registros omitidos por referencias faltantes en el respaldo: {omitidos}.")
                    return redirect("usuarios:copias_seguridad")
        elif accion in ("validar", "validar_neon") and not archivo:
            messages.error(request, "Selecciona el archivo que quieres validar.")
        elif accion == "validar_neon":
            try:
                registros = contar_registros_respaldo_remoto(archivo)
            except (ValueError, TypeError, zipfile.BadZipFile, OSError):
                messages.error(request, "El ZIP no contiene una exportación de Neon válida de hasta 128 MB.")
            else:
                messages.success(request, f"Estructura del ZIP de Neon válida. Registros operativos: {registros}.")
        elif accion == "validar" and es_sqlite:
            try:
                validar_copia_sqlite(archivo, local["NAME"])
            except ValueError as error:
                messages.error(request, str(error))
            except (OSError, sqlite3.Error, zipfile.BadZipFile):
                logger.exception("No se pudo leer la copia local")
                messages.error(request, "No se pudo leer la copia. Selecciona un ZIP o un archivo SQLite válido.")
            else:
                messages.success(request, "La copia es válida y compatible con la base local.")
        elif accion != "restaurar" or not archivo:
            messages.error(request, "Selecciona una copia de seguridad.")
        elif not disponible:
            messages.error(request, "Cambia a modo local en una instalación con SQLite aislada antes de reemplazar la base.")
        elif request.POST.get("confirmar") != "si":
            messages.error(request, "Confirma que deseas reemplazar la base local.")
        else:
            try:
                connections.close_all()
                restore_sqlite(archivo, local["NAME"], Path(settings.BASE_DIR) / "backups")
            except ValueError as error:
                messages.error(request, str(error))
            except Exception:
                logger.exception("No se pudo restaurar la copia local")
                messages.error(request, "No se pudo restaurar. Comprueba que sea una copia SQLite válida de esta versión, de máximo 128 MB. La base original se conserva si la validación falla.")
            else:
                connections.close_all()
                logout(request)
                cache.clear()
                messages.success(request, "Base local recuperada. Inicia sesión con las credenciales de la copia restaurada.")
                return redirect("usuarios:login")
    return render(
        request,
        "usuarios/restaurar_backup.html",
        {
            "restauracion_disponible": disponible,
            "bd_local_aislada": bd_local_aislada,
            "validar_sqlite_disponible": es_sqlite,
        },
    )


@role_required(["admin"])
@require_http_methods(["GET", "POST"])
def descargar_backup_db(request):
    """Genera un backup desmembrado por aplicación y lo entrega comprimido en ZIP."""
    import io
    import zipfile
    from pathlib import Path

    from django.http import FileResponse, HttpResponse

    from apps.auditoria.models import Historial
    from apps.usuarios.management.commands.backup_db import generar_backup, generar_zip_neon

    # Sincronizar bidireccionalmente (local <-> Neon) cuando corresponde antes de empaquetar
    if (
        not getattr(settings, "OFFLINE_MODE", False)
        and not getattr(settings, "AISLAR_BD_LOCAL", False)
        and "remota" in settings.DATABASES
    ):
        try:
            from config.sync_local import (
                sincronizar_cambios_remota_a_local,
                sincronizar_pendientes_local_a_remota,
            )

            sincronizar_pendientes_local_a_remota()
            sincronizar_cambios_remota_a_local()
        except Exception:  # noqa: BLE001 - si no hay red, se respalda igualmente
            logger.debug("Descarga de backup continuó sin sincronización previa con Neon.")

    marca = timezone.localtime().strftime("%Y%m%d_%H%M%S")
    if getattr(settings, "NEON_PRIMARY", False):
        try:
            archivo = generar_zip_neon()
        except Exception:
            logger.exception("No se pudo generar la copia de Neon")
            messages.error(request, "No se pudo generar la copia de Neon. Intenta nuevamente.")
            return redirect("usuarios:copias_seguridad")
        nombre = f"backup_constru_trans_neon_{marca}.zip"
        response = FileResponse(archivo, as_attachment=True, filename=nombre)
    else:
        try:
            archivos = generar_backup(destino="backups", fmt="both", log=logger.info)
            if not archivos:
                raise ValueError("No se generó ningún archivo de backup.")
            with io.BytesIO() as buffer:
                with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                    for archivo in archivos:
                        ruta = Path(archivo)
                        zf.write(ruta, arcname=ruta.name)
                contenido = buffer.getvalue()
        except ValueError as error:
            messages.error(request, f"No se puede descargar un respaldo recuperable. {error}")
            return redirect("usuarios:copias_seguridad")
        except Exception:
            logger.exception("No se pudo generar el backup")
            messages.error(request, "No se pudo generar la copia de seguridad.")
            return redirect("usuarios:copias_seguridad")

        nombre = f"backup_constru_trans_{marca}.zip"
        response = HttpResponse(contenido, content_type="application/zip")
        response["Content-Disposition"] = f'attachment; filename="{nombre}"'

    try:
        Historial.objects.using("default").create(
            usuario_id=request.user.pk,
            accion="otro",
            tabla="copias_seguridad",
            descripcion=nombre,
        )
    except DatabaseError:
        response.close()
        logger.exception("No se pudo registrar la descarga de la copia de seguridad")
        messages.error(request, "No se pudo registrar la descarga. Intenta nuevamente.")
        return redirect("usuarios:copias_seguridad")
    return response

# =====================================================================
# CONDUCTOR
# =====================================================================


def _historial_reagendamientos_pedidos(codigos_pedido):
    codigos = {str(codigo) for codigo in codigos_pedido if codigo is not None}
    if not codigos:
        return {}

    try:
        from config.models import Historial

        registros = (
            Historial.objects.filter(
                modulo="pedido",
                elemento_id__in=codigos,
                descripcion__startswith="Entrega reagendada:",
            )
            .select_related("usuario")
            .order_by("-fecha", "-pk")
        )
        historial_por_pedido = {}
        for registro in registros:
            historial_por_pedido.setdefault(registro.elemento_id, []).append(registro)
        return historial_por_pedido
    except Exception:
        logger.warning("No se pudo consultar el historial de reagendamientos", exc_info=True)
        return {}


def _adjuntar_historial_reagendamientos(entregas):
    entregas = list(entregas)
    historial = _historial_reagendamientos_pedidos(
        entrega.pedido.codigo_pedido for entrega in entregas
    )
    for entrega in entregas:
        entrega.historial_reagendamientos = historial.get(
            str(entrega.pedido.codigo_pedido), []
        )
        entrega.ultimo_reagendamiento = (
            entrega.historial_reagendamientos[0]
            if entrega.historial_reagendamientos
            else None
        )
    return entregas


@role_required(["conductor", "admin"])
def panel_conductor(request):
    if not request.user.is_active or request.user.estado != "activo":
        messages.error(
            request, "Tu cuenta de conductor se encuentra inactiva. Contacta al administrador."
        )
        return redirect("usuarios:login")

    conductor, _ = Conductor.ensure_for_user(request.user)
    if request.user.rol != "admin" and conductor.estado != "activo":
        messages.error(
            request, "Tu perfil de conductor está inactivo. No puedes acceder al panel logístico."
        )
        return redirect("usuarios:login")

    from apps.logistica.models import Entrega, Novedad

    # Solo mostrar envíos cuyos pedidos fueron aprobados/autorizados para despacho
    filtro_pedidos_aprobados = {
        "pedido__estado__in": ["autorizado_despacho", "vehiculo_asignado", "en_ruta"],
    }

    # Contadores desde la BD (globales si es admin para supervisión, o específicos si es conductor)
    if request.user.rol == "admin":
        base_qs = (
            Entrega.objects.filter(conductor__isnull=False, **filtro_pedidos_aprobados)
            .exclude(pedido__pago__estado__in=["pendiente", "rechazado"])
        )
        envios_pendientes = base_qs.filter(estado="pendiente").count()
        entregas_en_ruta = base_qs.filter(estado="en_ruta").count()
        entregas_completadas = Entrega.objects.filter(estado="entregado").count()
        novedades_registradas = Novedad.objects.count()
        entregas_activas = (
            base_qs.filter(estado__in=["pendiente", "en_ruta"])
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario", "conductor__usuario")
            .prefetch_related("pedido__detalles__material")
            .order_by(F("pedido__fecha_entrega_programada").asc(nulls_last=True), "pedido__fecha_solicitud")
        )
    else:
        base_qs = (
            Entrega.objects.filter(conductor=conductor, **filtro_pedidos_aprobados)
            .exclude(pedido__pago__estado__in=["pendiente", "rechazado"])
        )
        envios_pendientes = base_qs.filter(estado="pendiente").count()
        entregas_en_ruta = base_qs.filter(estado="en_ruta").count()
        entregas_completadas = Entrega.objects.filter(conductor=conductor, estado="entregado").count()
        novedades_registradas = Novedad.objects.filter(entrega__conductor=conductor).count()
        entregas_activas = (
            base_qs.filter(estado__in=["pendiente", "en_ruta"])
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario")
            .prefetch_related("pedido__detalles__material")
            .order_by(F("pedido__fecha_entrega_programada").asc(nulls_last=True), "pedido__fecha_solicitud")
        )

    entregas_activas = _adjuntar_historial_reagendamientos(entregas_activas)

    # Próxima entrega para pronóstico del clima
    vehiculos_cargo = {}
    if request.user.rol == "conductor":
        asignaciones = ConductorVehiculo.objects.filter(
            conductor=conductor, fecha_fin__isnull=True
        ).select_related("vehiculo").order_by("fecha_asignacion", "pk")
        for asignacion in asignaciones:
            vehiculos_cargo[asignacion.vehiculo_id] = {"vehiculo": asignacion.vehiculo, "pedidos": []}
        for entrega in entregas_activas:
            if entrega.vehiculo_id:
                ficha = vehiculos_cargo.setdefault(entrega.vehiculo_id, {"vehiculo": entrega.vehiculo, "pedidos": []})
                ficha["pedidos"].append(entrega.pedido_id)

    proxima_entrega = entregas_activas[0] if entregas_activas else None
    clima_ruta = None
    if proxima_entrega:
        direccion_destino = (
            proxima_entrega.direccion_entrega or proxima_entrega.pedido.direccion_destino
        )
        fecha_prog = proxima_entrega.pedido.fecha_entrega_programada
        clima_ruta = get_route_weather(direccion_destino, fecha_prog)

    context = {
        "conductor": conductor,
        "entregas": entregas_activas,
        "vehiculos_cargo": list(vehiculos_cargo.values()),
        "proxima_entrega": proxima_entrega,
        "clima_ruta": clima_ruta,
        "envios_pendientes_count": envios_pendientes,
        "entregas_en_ruta_count": entregas_en_ruta,
        "entregas_completadas_count": entregas_completadas,
        "novedades_registradas_count": novedades_registradas,
    }
    return render(request, "usuarios/panel-conductor.html", context)


@role_required(["conductor", "admin"])
@require_POST
def iniciar_entrega(request, entrega_id):
    if not request.user.is_active or request.user.estado != "activo":
        messages.error(request, "Tu cuenta no está activa.")
        return redirect("usuarios:login")

    conductor, _ = Conductor.ensure_for_user(request.user)
    if request.user.rol != "admin" and conductor.estado != "activo":
        messages.error(request, "Tu perfil de conductor no está activo.")
        return redirect("usuarios:login")

    from apps.logistica.models import Entrega
    from apps.logistica.services import confirmar_preparacion_e_iniciar_ruta

    entrega = (
        Entrega.objects.select_related("pedido", "vehiculo")
        .filter(pk=entrega_id)
        .first()
    )
    if not entrega:
        messages.error(request, "El envío especificado no existe.")
        return redirect("usuarios:panel_conductor")

    # Comprobación de propiedad estricta (admin exento)
    if (
        request.user.rol != "admin"
        and entrega.conductor_id != conductor.pk
        and entrega.conductor_usuario_id != request.user.pk
    ):
        ip = obtener_ip(request)
        registrar_warning(ip)
        registrar_evento(
            request,
            "role_violation",
            gravedad="high",
            detalles={"causa": "iniciar_entrega_ajena", "entrega_id": entrega_id},
        )
        return _respuesta_no_autorizada(request)

    try:
        entrega = confirmar_preparacion_e_iniciar_ruta(entrega, request.user)
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        messages.error(request, msg)
        return redirect("usuarios:panel_conductor")

    pedido = entrega.pedido
    registrar_actividad(
        request,
        "editar",
        "entrega",
        entrega.id_entrega,
        f"Usuario {request.user.nombre_mostrar} confirmó preparación e inició ruta del pedido #{pedido.codigo_pedido}",
    )

    messages.success(
        request,
        f"¡Preparación confirmada! Has iniciado la ruta del pedido #{pedido.codigo_pedido}. Conduce con precaución.",
    )
    referer = request.META.get("HTTP_REFERER", "")
    if (
        referer
        and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        and ("pedidos-conductor" in referer or "panel-conductor" in referer or "detalles-entrega" in referer)
    ):
        return redirect(referer)
    return redirect("usuarios:panel_conductor")


@role_required(["conductor"])
@require_POST
def finalizar_entrega(request, entrega_id):
    if not request.user.is_active or request.user.estado != "activo":
        messages.error(request, "Tu cuenta no está activa.")
        return redirect("usuarios:login")

    conductor, _ = Conductor.ensure_for_user(request.user)
    if conductor.estado != "activo":
        messages.error(request, "Tu perfil de conductor no está activo.")
        return redirect("usuarios:login")

    from apps.logistica.models import Entrega
    from apps.logistica.services import marcar_pedido_entregado

    observacion = (
        request.POST.get("observacion")
        or request.POST.get("observaciones")
        or ""
    ).strip()[:2000]

    entrega = (
        Entrega.objects.select_related("pedido", "vehiculo")
        .filter(pk=entrega_id)
        .first()
    )
    if not entrega:
        messages.error(request, "El envío especificado no existe.")
        return redirect("usuarios:panel_conductor")

    # Solo el conductor asignado puede confirmar la entrega.
    if entrega.conductor_id != conductor.pk and entrega.conductor_usuario_id != request.user.pk:
        ip = obtener_ip(request)
        registrar_warning(ip)
        registrar_evento(
            request,
            "role_violation",
            gravedad="high",
            detalles={"causa": "finalizar_entrega_ajena", "entrega_id": entrega_id},
        )
        return _respuesta_no_autorizada(request)

    if entrega.estado == "entregado":
        messages.info(request, "Este envío ya fue finalizado y confirmado anteriormente.")
        return redirect("usuarios:panel_conductor")

    try:
        entrega = marcar_pedido_entregado(entrega, request.user, observacion=observacion)
    except ValidationError as exc:
        msg = exc.messages[0] if hasattr(exc, "messages") and exc.messages else str(exc)
        messages.error(request, msg)
        return redirect("usuarios:panel_conductor")

    pedido = entrega.pedido
    registrar_actividad(
        request,
        "confirmar_entrega",
        "entrega",
        entrega.id_entrega,
        f"Usuario {request.user.nombre_mostrar} marcó como entregado el pedido #{pedido.codigo_pedido}"
        + (f". Nota: {observacion}" if observacion else ""),
    )

    messages.success(
        request,
        f"¡Excelente! La entrega del pedido #{pedido.codigo_pedido} ha sido marcada como entregada.",
    )
    referer = request.META.get("HTTP_REFERER", "")
    if (
        referer
        and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        )
        and ("pedidos-conductor" in referer or "panel-conductor" in referer or "detalles-entrega" in referer)
    ):
        return redirect(referer)
    return redirect("usuarios:panel_conductor")


@role_required(["conductor", "admin"])
def detalle_entrega_conductor(request, entrega_id):
    conductor, _ = Conductor.ensure_for_user(request.user)
    from apps.logistica.models import Entrega

    entrega = get_object_or_404(
        Entrega.objects.select_related(
            "pedido", "pedido__pago", "vehiculo", "pedido__usuario", "pedido__cliente__usuario"
        ).prefetch_related("pedido__detalles__material", "novedades__seguimientos"),
        pk=entrega_id,
    )

    if (
        request.user.rol != "admin"
        and entrega.conductor_id != conductor.pk
        and entrega.conductor_usuario_id != request.user.pk
    ):
        ip = obtener_ip(request)
        registrar_warning(ip)
        registrar_evento(
            request,
            "role_violation",
            gravedad="high",
            detalles={"causa": "ver_entrega_ajena", "entrega_id": entrega_id},
        )
        return _respuesta_no_autorizada(request)

    context = {
        "entrega": entrega,
        "pedido": entrega.pedido,
        "transportes_equipo": entrega.pedido.entregas.exclude(estado="cancelado")
        .exclude(pk=entrega.pk)
        .select_related("conductor__usuario", "vehiculo")
        .order_by("es_complementaria", "pk"),
        "pago": entrega.pedido.pago_actual,
        "detalles": entrega.pedido.detalles.all(),
        "vehiculo": entrega.vehiculo,
        "novedades": entrega.novedades.all(),
        "historial_reagendamientos": _historial_reagendamientos_pedidos(
            [entrega.pedido.codigo_pedido]
        ).get(str(entrega.pedido.codigo_pedido), []),
    }
    return render(request, "usuarios/detalle_entrega_conductor.html", context)


@role_required(["conductor", "admin"])
def pedidos_conductor(request):
    from apps.logistica.models import Entrega

    if request.user.rol == "admin":
        entregas = (
            Entrega.objects.filter(
                conductor__isnull=False,
                pedido__estado__in=["autorizado_despacho", "vehiculo_asignado", "en_ruta"],
            )
            .exclude(estado__in=["entregado", "cancelado"])
            .exclude(pedido__pago__estado__in=["pendiente", "rechazado"])
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario", "conductor__usuario")
            .prefetch_related("pedido__detalles__material")
            .order_by(F("pedido__fecha_entrega_programada").asc(nulls_last=True), "pedido__fecha_solicitud")
        )
    else:
        conductor, _ = Conductor.ensure_for_user(request.user)
        entregas = (
            Entrega.objects.filter(
                conductor=conductor,
                pedido__estado__in=["autorizado_despacho", "vehiculo_asignado", "en_ruta"],
            )
            .exclude(estado__in=["entregado", "cancelado"])
            .exclude(pedido__pago__estado__in=["pendiente", "rechazado"])
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario")
            .prefetch_related("pedido__detalles__material")
            .order_by(F("pedido__fecha_entrega_programada").asc(nulls_last=True), "pedido__fecha_solicitud")
        )

    id_pedido = (request.GET.get("id_pedido") or "").strip()
    destino = (request.GET.get("destino") or "").strip()
    cliente = (request.GET.get("cliente") or "").strip()
    estado = (request.GET.get("estado") or "").strip()

    if id_pedido:
        codigo_limpio = id_pedido.upper().replace("#CT-", "").replace("CT-", "").replace("#", "").strip()
        entregas = entregas.filter(pedido__codigo_pedido__icontains=codigo_limpio or id_pedido)
    if destino:
        entregas = entregas.filter(
            Q(direccion_entrega__icontains=destino) | Q(pedido__direccion_destino__icontains=destino)
        )
    if cliente:
        for palabra in cliente.split():
            entregas = entregas.filter(
                Q(pedido__cliente__usuario__nombres__icontains=palabra)
                | Q(pedido__cliente__usuario__apellidos__icontains=palabra)
                | Q(pedido__cliente__usuario__username__icontains=palabra)
                | Q(pedido__usuario__nombres__icontains=palabra)
                | Q(pedido__usuario__apellidos__icontains=palabra)
                | Q(pedido__usuario__username__icontains=palabra)
            )
    if estado:
        entregas = entregas.filter(estado=estado)

    from config.pagination import paginar_queryset

    entregas_page = paginar_queryset(request, entregas, per_page=15)
    entregas_page.object_list = _adjuntar_historial_reagendamientos(entregas_page.object_list)

    context = {
        "entregas": entregas_page,
        "estados": Entrega.ESTADOS,
        "id_pedido": id_pedido,
        "destino": destino,
        "cliente": cliente,
        "estado": estado,
    }
    return render(request, "usuarios/pedidos_conductor.html", context)


@role_required(["conductor", "admin"])
def mis_entregas(request):
    from apps.logistica.models import Entrega

    if request.user.rol == "admin":
        entregas = (
            Entrega.objects.filter(estado="entregado")
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario", "conductor__usuario")
            .prefetch_related("pedido__detalles__material", "novedades")
            .order_by("-fecha_entrega")
        )
    else:
        conductor, _ = Conductor.ensure_for_user(request.user)
        entregas = (
            Entrega.objects.filter(conductor=conductor, estado="entregado")
            .select_related("pedido", "vehiculo", "pedido__usuario", "pedido__cliente__usuario")
            .prefetch_related("pedido__detalles__material", "novedades")
            .order_by("-fecha_entrega")
        )

    id_pedido = (request.GET.get("id_pedido") or "").strip()
    destino = (request.GET.get("destino") or "").strip()
    vehiculo = (request.GET.get("vehiculo") or "").strip()
    fecha = (request.GET.get("fecha") or "").strip()
    estado = (request.GET.get("estado") or "").strip()

    if id_pedido:
        limpio = (
            id_pedido.upper()
            .replace("#ENV-", "")
            .replace("ENV-", "")
            .replace("#CT-", "")
            .replace("CT-", "")
            .replace("#", "")
            .strip()
        )
        filtro_id = Q(pedido__codigo_pedido__icontains=limpio or id_pedido)
        if limpio.isdigit():
            filtro_id |= Q(id_entrega=int(limpio))
        entregas = entregas.filter(filtro_id)
    if destino:
        entregas = entregas.filter(
            Q(direccion_entrega__icontains=destino)
            | Q(pedido__direccion_destino__icontains=destino)
            | Q(pedido__cliente__usuario__nombres__icontains=destino)
            | Q(pedido__cliente__usuario__apellidos__icontains=destino)
            | Q(pedido__cliente__usuario__username__icontains=destino)
            | Q(pedido__usuario__nombres__icontains=destino)
            | Q(pedido__usuario__apellidos__icontains=destino)
            | Q(pedido__usuario__username__icontains=destino)
        )
    if vehiculo:
        entregas = entregas.filter(
            Q(vehiculo__placa__icontains=vehiculo) | Q(vehiculo__modelo__icontains=vehiculo)
        )
    if fecha:
        entregas = entregas.filter(fecha_entrega__date=fecha)
    if estado:
        entregas = entregas.filter(estado=estado)

    from config.pagination import paginar_queryset

    entregas_page = paginar_queryset(request, entregas, per_page=15)

    context = {
        "entregas": entregas_page,
        "id_pedido": id_pedido,
        "destino": destino,
        "vehiculo": vehiculo,
        "fecha": fecha,
        "estado": estado,
        "estados": Entrega.ESTADOS,
    }
    return render(request, "usuarios/mis-entregas.html", context)



@login_required
def perfil_admin(request):
    usuario = request.user

    try:
        materiales_count = Material.objects.count()
    except Exception as exc:
        logger.warning("No se pudo contar MaterialConstruccion: %s", exc)
        materiales_count = 0

    context = {
        "usuario": usuario,
        "usuarios_count": Usuario.objects.count(),
        "materiales_count": materiales_count,
        "ordenes_count": Pedido.objects.count(),
        "total_ventas": Pedido.objects.aggregate(total=Sum("total"))["total"] or 0,
        "entregados_count": Pedido.objects.filter(estado="entregado").count(),
    }
    return render(request, "usuarios/detalle.html", context)


@login_required
def editar_perfil(request):
    usuario = request.user

    if request.method == "POST":
        action = request.POST.get("action")
        if action in {"upload_photo", "remove_photo"}:
            quitar_foto = action == "remove_photo"
            foto_nueva = None
            if not quitar_foto:
                foto_form = FotoPerfilForm(request.POST, request.FILES)
                if not foto_form.is_valid():
                    messages.error(
                        request,
                        "No se pudo guardar la foto. Revisa el formato y el tamaño (máximo 5 MB).",
                    )
                    return render(
                        request,
                        "usuarios/editar_perfil.html",
                        {"usuario": usuario, "foto_form": foto_form},
                    )

                foto_nueva = foto_form.cleaned_data["foto_perfil"]
                if not foto_nueva:
                    messages.error(request, "Selecciona una foto antes de guardarla.")
                    return redirect("usuarios:editar_perfil")

            foto_anterior = usuario.foto_perfil
            nombre_foto_anterior = foto_anterior.name if foto_anterior else ""
            usuario.foto_perfil = foto_nueva
            try:
                usuario.save(update_fields=["foto_perfil"])
            except (OSError, DatabaseError):
                nombre_foto_nuevo = usuario.foto_perfil.name
                if nombre_foto_nuevo and nombre_foto_nuevo != nombre_foto_anterior:
                    try:
                        usuario.foto_perfil.storage.delete(nombre_foto_nuevo)
                    except OSError as exc:
                        logger.warning(
                            "No se pudo limpiar la foto sin guardar del usuario %s: %s",
                            usuario.pk,
                            exc,
                        )
                usuario.foto_perfil.name = nombre_foto_anterior
                logger.exception("No se pudo guardar la foto de perfil del usuario %s", usuario.pk)
                messages.error(request, "No se pudo actualizar la foto. Inténtalo de nuevo.")
                return redirect("usuarios:editar_perfil")

            if nombre_foto_anterior and nombre_foto_anterior != usuario.foto_perfil.name:
                try:
                    foto_anterior.storage.delete(nombre_foto_anterior)
                except OSError as exc:
                    logger.warning(
                        "No se pudo borrar la foto anterior del usuario %s: %s",
                        usuario.pk,
                        exc,
                    )

            # Sincronizar nueva foto a remota si está disponible
            if (
                (not getattr(settings, "AISLAR_BD_LOCAL", False) or get_db_preference() == PREF_REMOTA)
                and "remota" in settings.DATABASES
                and conexion_remota_disponible()
            ):
                try:
                    Usuario._base_manager.using("remota").filter(pk=usuario.pk).update(
                        foto_perfil=usuario.foto_perfil.name
                    )
                except Exception:
                    pass

            messages.success(
                request,
                "Quitaste la foto de perfil." if quitar_foto else "La foto de perfil se guardó correctamente.",
            )
            next_url = request.POST.get("next") or ""
            if next_url and url_has_allowed_host_and_scheme(
                url=next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect("usuarios:editar_perfil")

        foto_form = FotoPerfilForm(request.POST, request.FILES)
        if not foto_form.is_valid():
            messages.error(
                request, "No se pudo guardar la foto. Revisa el formato y el tamaño (máximo 5 MB)."
            )
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": foto_form, "form_data": request.POST},
            )

        nombres = request.POST.get("nombres")
        apellidos = request.POST.get("apellidos")
        pais_codigo = "+57"
        telefono_raw = request.POST.get("telefono") or ""
        telefono = normalizar_telefono(pais_codigo, telefono_raw)
        email = (request.POST.get("email") or "").strip().casefold()
        nombres = (nombres or "").strip()
        apellidos = (apellidos or "").strip()

        if (
            not nombres
            or not apellidos
            or len(nombres) > 200
            or len(apellidos) > 200
            or len(telefono or "") > 20
        ):
            messages.error(request, "Revisa los nombres, apellidos y teléfono.")
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": FotoPerfilForm()},
                status=400,
            )

        if not contiene_solo_numeros(telefono_raw):
            messages.error(request, "El teléfono solo puede contener números.")
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": FotoPerfilForm(), "form_data": request.POST},
                status=400,
            )

        documento_raw = request.POST.get("documento")
        if documento_raw and limpiar_documento(documento_raw) != usuario.documento:
            messages.error(request, "El número de documento no se puede modificar.")
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": FotoPerfilForm(), "form_data": request.POST},
                status=400,
            )
        if email:
            try:
                validate_email(email)
            except ValidationError:
                messages.error(request, "El correo electrónico no es válido.")
                return render(
                    request,
                    "usuarios/editar_perfil.html",
                    {"usuario": usuario, "foto_form": FotoPerfilForm()},
                    status=400,
                )
            if User.objects.filter(
                Q(username__iexact=email) | Q(email__iexact=email)
            ).exclude(pk=usuario.pk).exists():
                messages.error(request, "Ese correo ya está asociado a otra cuenta.")
                return render(
                    request,
                    "usuarios/editar_perfil.html",
                    {"usuario": usuario, "foto_form": FotoPerfilForm()},
                    status=400,
                )
        foto_anterior = usuario.foto_perfil
        nombre_foto_anterior = foto_anterior.name if foto_anterior else ""

        foto_nueva = foto_form.cleaned_data.get("foto_perfil")
        if foto_nueva:
            usuario.foto_perfil = foto_nueva

        try:
            telefono_validator(telefono)
        except ValidationError:
            messages.error(request, "El número de teléfono no es válido.")
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": FotoPerfilForm()},
                status=400,
            )

        usuario.nombres = nombres
        usuario.apellidos = apellidos
        usuario.telefono = telefono
        usuario.sincronizado = False

        if email:
            usuario.email = email
            usuario.username = email

        try:
            usuario.save()
            if foto_nueva and nombre_foto_anterior:
                try:
                    foto_anterior.storage.delete(nombre_foto_anterior)
                except OSError as exc:
                    logger.warning(
                        "No se pudo borrar la foto anterior del usuario %s: %s", usuario.pk, exc
                    )
            messages.success(request, "Perfil actualizado correctamente.")
        except IntegrityError:
            if foto_nueva and usuario.foto_perfil.name != nombre_foto_anterior:
                usuario.foto_perfil.storage.delete(usuario.foto_perfil.name)
                usuario.foto_perfil.name = nombre_foto_anterior
            messages.error(
                request, "No se pudo actualizar el perfil porque el correo ya está en uso."
            )
            return render(
                request,
                "usuarios/editar_perfil.html",
                {"usuario": usuario, "foto_form": foto_form, "form_data": request.POST},
            )

        if usuario.rol == "admin":
            return redirect("usuarios:perfil_admin")
        elif usuario.rol == "conductor":
            return redirect("usuarios:perfil_conductor")
        else:
            return redirect("clientes:perfil_cliente")

    context = {"usuario": usuario}
    return render(request, "usuarios/editar_perfil.html", context)


# =====================================================================
# GESTION DE USUARIOS
# =====================================================================


@admin_required
def crear_usuario(request):
    if request.method == "POST":
        nombres = (request.POST.get("nombres") or "").strip()
        apellidos = (request.POST.get("apellidos") or "").strip()
        email = (request.POST.get("email") or "").strip().casefold()
        password = request.POST.get("password") or ""
        telefono_raw = request.POST.get("telefono") or ""
        telefono = limpiar_telefono(telefono_raw)
        rol = request.POST.get("rol")
        tipo_doc = request.POST.get("tipo_doc")
        documento = limpiar_documento(request.POST.get("documento"))
        form_data = request.POST.copy()
        form_data.pop("password", None)

        if rol == "admin" and not es_superadmin_global(request.user):
            raise PermissionDenied(
                "Solo el Administrador Global puede crear otros administradores."
            )

        logger.info(f"Intentando crear usuario: {email}, rol: {rol}")

        # Validación básica simplificada
        if not all([nombres, apellidos, email, password, telefono, rol, tipo_doc, documento]):
            error_msg = "Todos los campos son obligatorios."
            logger.warning("Campos incompletos")
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "error", "message": error_msg}, status=400)
            messages.error(request, error_msg)
            context = {"form_data": form_data, "action": "crear"}
            return render(request, "usuarios/form.html", context)

        try:
            validate_email(email)
            validate_password(password)
            if (
                len(nombres) > 200
                or len(apellidos) > 200
                or len(email) > 150
                or not contiene_solo_numeros(telefono_raw)
                or len(telefono) != 10
                or len(documento) != 10
                or not documento.isdigit()
                or rol not in dict(Usuario.ROLES)
                or tipo_doc not in dict(Usuario.TIPOS_DOCUMENTO)
                or User.objects.using("default").filter(
                    Q(email__iexact=email) | Q(username__iexact=email)
                ).exists()
            ):
                raise ValidationError("Los datos exceden los límites o contienen opciones no válidas.")
        except ValidationError:
            messages.error(request, "Revisa el correo, contraseña, documento y rol seleccionados.")
            return render(
                request,
                "usuarios/form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        foto_form = FotoPerfilForm(request.POST, request.FILES)
        if not foto_form.is_valid():
            return render(
                request,
                "usuarios/form.html",
                {"form_data": form_data, "action": "crear", "foto_form": foto_form},
                status=400,
            )

        try:
            # Creación directa de usuario - MÁS SIMPLE POSIBLE
            logger.info(f"Creando usuario directamente: {email}")
            user = User.objects.db_manager("default").create_user(
                username=email,
                email=email,
                password=password,
                nombres=nombres,
                apellidos=apellidos,
                telefono=telefono,
                rol=rol,
                tipo_documento=tipo_doc,
                documento=documento,
                estado="activo",
                sincronizado=False,
            )
            logger.info(f"Usuario creado exitosamente: {user.id}")

            # Crear perfil de conductor si es necesario (sin transacción)
            if rol == "conductor":
                try:
                    logger.info(f"Creando perfil de conductor para: {email}")
                    Conductor.objects.create(
                        usuario=user,
                        numero_licencia=f"PEND-{user.id}",
                        categoria_licencia="N/A",
                        fecha_vencimiento_licencia=now().date(),
                        estado="activo",
                    )
                    logger.info("Perfil de conductor creado")
                except IntegrityError as exc:
                    logger.warning("Perfil conductor no creado por conflicto: %s", exc)

            # Foto de perfil si existe
            foto_perfil = foto_form.cleaned_data.get("foto_perfil")
            if foto_perfil:
                user.foto_perfil = foto_perfil
                user.save()

            # RESPUESTA INMEDIATA sin registrar actividad
            success_msg = f"Usuario {nombres} creado correctamente."
            logger.info(f"Proceso completado exitosamente para: {email}")

            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "success", "message": success_msg})

            messages.success(request, success_msg)
            return redirect("usuarios:lista_usuarios")

        except IntegrityError as exc:
            logger.warning("Conflicto creando usuario %s: %s", email, exc)
            error_msg = "Ya existe un usuario con esos datos."
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "error", "message": error_msg}, status=400)
            messages.error(request, error_msg)
            context = {"error": error_msg, "form_data": form_data, "action": "crear"}
            return render(request, "usuarios/form.html", context)
        except Exception as e:
            logger.error("Error creando usuario %s: %s", email, e, exc_info=True)
            error_msg = "No se pudo crear el usuario. Revisa los datos e inténtalo nuevamente."
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"status": "error", "message": error_msg}, status=500)
            messages.error(request, error_msg)
            context = {"error": error_msg, "form_data": form_data, "action": "crear"}
            return render(request, "usuarios/form.html", context)

    context = {"action": "crear", "form_data": {}}
    return render(request, "usuarios/form.html", context)


@admin_required
@require_POST
def toggle_estado_usuario(request, id):
    usuario_obj = get_object_or_404(Usuario, id=id)

    if usuario_obj.es_superadmin:
        messages.error(request, "El Administrador Global no puede ser desactivado.")
        return redirect("usuarios:lista_usuarios")

    nuevo_estado = "inactivo" if usuario_obj.estado == "activo" else "activo"
    usuario_obj.estado = nuevo_estado
    usuario_obj.save()

    usuario_obj.user.is_active = nuevo_estado == "activo"
    usuario_obj.user.save()

    accion = "desactivado" if nuevo_estado == "inactivo" else "activado"
    registrar_actividad(
        request, "editar", "usuarios", id, f"Usuario {accion}: {usuario_obj.user.username}"
    )
    messages.success(request, f"Usuario {usuario_obj.user.username} {accion} correctamente.")
    return redirect("usuarios:lista_usuarios")


@admin_required
@require_POST
def eliminar_usuario(request, id):
    usuario = get_object_or_404(Usuario, id=id)

    if usuario.es_superadmin:
        messages.error(request, "El Administrador Global no puede desactivarse desde aquí.")
        return redirect("usuarios:lista_usuarios")

    usuario.is_active = False
    usuario.estado = "inactivo"
    usuario.save(update_fields=["is_active", "estado"])
    registrar_actividad(
        request,
        "desactivar",
        "usuarios",
        id,
        f"Usuario desactivado: {usuario.nombres} {usuario.apellidos}",
    )
    messages.success(request, f"Usuario {usuario.nombres} desactivado correctamente.")
    return redirect("usuarios:lista_usuarios")


@login_required
def editar_usuario(request, id):
    usuario = get_object_or_404(Usuario, id=id)
    user = request.user

    is_super = es_superadmin_global(user)
    es_admin = is_super or user.rol == "admin"
    es_propio = user.id == usuario.user.id or user.pk == usuario.pk

    if not is_super:
        if usuario.es_superadmin and not es_propio:
            registrar_warning(obtener_ip(request))
            registrar_evento(
                request,
                "role_violation",
                gravedad="high",
                detalles={"target_user_id": usuario.id, "operacion": "editar_superadmin"},
            )
            return _respuesta_no_autorizada(
                request,
                detalles={
                    "operacion": "editar_usuario",
                    "target": usuario.id,
                    "motivo": "Solo el Administrador Global puede modificar su propia cuenta.",
                },
            )

    if not (es_admin or es_propio):
        registrar_warning(obtener_ip(request))
        registrar_evento(
            request,
            "role_violation",
            gravedad="high",
            detalles={"target_user_id": usuario.id, "operacion": "editar_ajeno"},
        )
        return _respuesta_no_autorizada(
            request,
            detalles={
                "rol_requerido": ["admin"],
                "rol_usuario": user.rol,
                "operacion": "editar_usuario",
                "permiso_alternativo": "propietario del perfil",
            },
        )

    if request.method == "POST":
        nombres = request.POST.get("nombres")
        apellidos = request.POST.get("apellidos")
        telefono_raw = request.POST.get("telefono") or ""
        telefono = limpiar_telefono(telefono_raw)
        rol = request.POST.get("rol")

        if (
            not all([nombres, apellidos, telefono])
            or not contiene_solo_numeros(telefono_raw)
            or len(telefono) != 10
        ):
            messages.error(
                request,
                "Los campos nombres, apellidos y teléfono son obligatorios "
                "(teléfono de exactamente 10 dígitos, solo números).",
            )
            context = {"usuario": usuario, "form_data": request.POST, "action": "editar"}
            return render(request, "usuarios/form.html", context)

        if (
            es_admin
            and rol
            and not is_super
            and (usuario.rol == "admin" or rol == "admin")
            and rol != usuario.rol
        ):
            raise PermissionDenied(
                "Solo el Administrador Global puede asignar o cambiar el rol de administrador."
            )
        if es_admin and rol and rol not in dict(Usuario.ROLES):
            messages.error(request, "El rol seleccionado no es válido.")
            return render(
                request,
                "usuarios/form.html",
                {"usuario": usuario, "action": "editar"},
                status=400,
            )

        try:
            foto_form = FotoPerfilForm(request.POST, request.FILES)
            if not foto_form.is_valid():
                return render(
                    request,
                    "usuarios/form.html",
                    {
                        "usuario": usuario,
                        "action": "editar",
                        "form_data": request.POST,
                        "foto_form": foto_form,
                    },
                    status=400,
                )
            usuario.nombres = nombres
            usuario.apellidos = apellidos
            usuario.telefono = telefono

            foto_perfil = foto_form.cleaned_data.get("foto_perfil")
            foto_anterior = usuario.foto_perfil
            if foto_perfil:
                usuario.foto_perfil = foto_perfil

            if es_admin and rol:
                usuario.rol = rol

            usuario.sincronizado = False
            usuario.save()
            if foto_perfil and foto_anterior and foto_anterior.name != usuario.foto_perfil.name:
                try:
                    foto_anterior.storage.delete(foto_anterior.name)
                except OSError as exc:
                    logger.warning("No se pudo borrar foto anterior: %s", exc)
            if usuario.rol == "conductor":
                Conductor.ensure_for_user(usuario)
            registrar_actividad(
                request,
                "editar",
                "usuarios",
                usuario.user.id,
                f"Perfil de usuario editado: {usuario.user.username}",
            )
            messages.success(request, "Cambios guardados exitosamente.")
            return redirect("usuarios:lista_usuarios")
        except IntegrityError as exc:
            logger.warning("Conflicto editando usuario %s: %s", usuario.user.username, exc)
            messages.error(request, "Conflicto al guardar: revisa los datos únicos.")
            context = {"usuario": usuario, "form_data": request.POST, "action": "editar"}
            return render(request, "usuarios/form.html", context)
        except Exception as e:
            logger.error("Error editando usuario %s: %s", usuario.user.username, e, exc_info=True)
            messages.error(request, f"Error al guardar los cambios: {str(e)}")
            context = {"usuario": usuario, "form_data": request.POST, "action": "editar"}
            return render(request, "usuarios/form.html", context)

    context = {"usuario": usuario, "form_data": {}, "action": "editar"}
    return render(request, "usuarios/form.html", context)


@admin_required
def lista_conductores(request):
    from apps.logistica.models import Entrega
    from apps.logistica.services import ESTADOS_ENTREGA_ACTIVA

    query = request.GET.get("q", "").strip()
    nombre = request.GET.get("nombre", "").strip()
    documento = request.GET.get("documento", "").strip()
    correo = request.GET.get("correo", "").strip()
    licencia = request.GET.get("licencia", "").strip()
    categoria = request.GET.get("categoria", "").strip()
    estado = request.GET.get("estado", "").strip()
    vehiculo = request.GET.get("vehiculo", "").strip()
    envios_activos = request.GET.get("envios", "").strip()

    asignaciones_activas = Prefetch(
        "perfil_conductor__asignaciones_vehiculo",
        queryset=ConductorVehiculo.objects.filter(fecha_fin__isnull=True).select_related(
            "vehiculo"
        ),
        to_attr="asignaciones_activas",
    )
    entregas_activas_qs = (
        Entrega.objects.filter(estado__in=ESTADOS_ENTREGA_ACTIVA)
        .exclude(pedido__estado__in=(Pedido.ENTREGADO, Pedido.CANCELADO))
        .select_related("vehiculo")
    )
    entregas_activas = Prefetch(
        "perfil_conductor__entregas",
        queryset=entregas_activas_qs,
        to_attr="entregas_activas",
    )
    entregas_legacy_activas = Prefetch(
        "entrega_set",
        queryset=entregas_activas_qs,
        to_attr="entregas_legacy_activas",
    )

    conductores = (
        Usuario.objects.filter(rol="conductor")
        .select_related("perfil_conductor")
        .prefetch_related(asignaciones_activas, entregas_activas, entregas_legacy_activas)
        .order_by("-id")
    )
    entregas_coincidentes_qs = (
        Entrega.objects.filter(estado__in=ESTADOS_ENTREGA_ACTIVA)
        .exclude(pedido__estado__in=(Pedido.ENTREGADO, Pedido.CANCELADO))
        .filter(
            Q(conductor__usuario_id=OuterRef("pk"))
            | Q(conductor_usuario_id=OuterRef("pk"))
        )
    )
    conductores = conductores.annotate(tiene_envios_activos=Exists(entregas_coincidentes_qs))

    if query:
        conductores = conductores.filter(
            Q(nombres__icontains=query)
            | Q(apellidos__icontains=query)
            | Q(documento__icontains=query)
            | Q(email__icontains=query)
            | Q(perfil_conductor__numero_licencia__icontains=query)
        )
    if nombre:
        conductores = conductores.filter(
            Q(nombres__icontains=nombre) | Q(apellidos__icontains=nombre)
        )
    if documento:
        conductores = conductores.filter(documento__icontains=documento)
    if correo:
        conductores = conductores.filter(email__icontains=correo)
    if licencia:
        conductores = conductores.filter(perfil_conductor__numero_licencia__icontains=licencia)
    if categoria:
        conductores = conductores.filter(perfil_conductor__categoria_licencia__iexact=categoria)
    if estado:
        if estado.lower() == "activo":
            conductores = conductores.filter(estado="activo", perfil_conductor__estado="activo")
        elif estado.lower() == "inactivo":
            conductores = conductores.filter(Q(estado="inactivo") | Q(perfil_conductor__estado="inactivo"))
        else:
            conductores = conductores.filter(estado=estado)
    if vehiculo:
        conductores = conductores.filter(
            perfil_conductor__asignaciones_vehiculo__fecha_fin__isnull=True,
            perfil_conductor__asignaciones_vehiculo__vehiculo__placa__icontains=vehiculo,
        )
    if envios_activos == "activos":
        conductores = conductores.filter(tiene_envios_activos=True)
    elif envios_activos == "sin_activos":
        conductores = conductores.filter(tiene_envios_activos=False)
    conductores = conductores.distinct()

    from config.pagination import es_peticion_ajax, paginar_queryset, render_tabla_ajax

    conductores_page = paginar_queryset(request, conductores, per_page=12)
    for c in conductores_page:
        # Una entrega activa también prueba que ese vehículo está a cargo del conductor.
        # Usarla como respaldo evita mostrar «Sin asignar» si falta la reserva histórica.
        asig = getattr(c.conductor_profile, "asignaciones_activas", None) if c.conductor_profile else None
        # Envíos activos en curso
        entregas_por_id = {
            envio.pk: envio
            for envio in (
                getattr(c.conductor_profile, "entregas_activas", None)
                if c.conductor_profile
                else []
            )
        }
        for envio in getattr(c, "entregas_legacy_activas", []):
            entregas_por_id.setdefault(envio.pk, envio)
        entregas = list(entregas_por_id.values())
        vehiculos = {asignacion.vehiculo_id: asignacion.vehiculo for asignacion in asig or []}
        for entrega in entregas or []:
            if entrega.vehiculo_id and entrega.vehiculo:
                vehiculos.setdefault(entrega.vehiculo_id, entrega.vehiculo)
        c.vehiculos_asignados = list(vehiculos.values())
        c.envios_activos_count = len(entregas) if entregas else 0

    if es_peticion_ajax(request):
        return render_tabla_ajax(
            request,
            "usuarios/_conductores_body.html",
            {"conductores": conductores_page},
            tbody_id="conductores-tbody",
            page_obj=conductores_page,
        )

    context = {
        "conductores": conductores_page,
        "query": query,
        "nombre": nombre,
        "documento": documento,
        "correo": correo,
        "licencia": licencia,
        "categoria": categoria,
        "estado": estado,
        "vehiculo": vehiculo,
        "envios_activos": envios_activos,
    }
    return render(request, "usuarios/conductores_lista.html", context)


@admin_required
def crear_conductor(request):
    form_data = {}
    if request.method == "POST":
        nombres = (request.POST.get("nombres") or "").strip()
        apellidos = (request.POST.get("apellidos") or "").strip()
        email = (request.POST.get("email") or "").strip().casefold()
        password = request.POST.get("password") or ""
        telefono_raw = request.POST.get("telefono") or ""
        telefono = limpiar_telefono(telefono_raw)
        tipo_doc = request.POST.get("tipo_doc") or "CC"
        documento = limpiar_documento(request.POST.get("documento"))
        numero_licencia = (request.POST.get("numero_licencia") or "").strip()
        categoria_licencia = (request.POST.get("categoria_licencia") or "B1").strip()
        fecha_vencimiento_licencia = request.POST.get("fecha_vencimiento_licencia")
        telefono_empresarial_raw = request.POST.get("telefono_empresarial") or ""
        telefono_empresarial = limpiar_telefono(telefono_empresarial_raw)
        estado = request.POST.get("estado") or "activo"

        form_data = request.POST.copy()
        form_data.pop("password", None)

        if (
            not all([nombres, apellidos, email, password, telefono, tipo_doc, documento, numero_licencia])
            or len(telefono) != 10
            or len(documento) != 10
            or (telefono_empresarial and len(telefono_empresarial) != 10)
        ):
            messages.error(
                request,
                "Completa todos los campos requeridos. El documento y el celular deben tener exactamente 10 dígitos.",
            )
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        if (
            not contiene_solo_numeros(telefono_raw)
            or not contiene_solo_numeros(telefono_empresarial_raw)
            or not documento.isdigit()
        ):
            messages.error(
                request, "Los campos numéricos (teléfono y documento) solo admiten números."
            )
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        try:
            validate_email(email)
            validate_password(password)
        except ValidationError as e:
            messages.error(request, f"Validación: {' '.join(e.messages)}")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        if Usuario.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exists():
            messages.error(request, "El correo electrónico ya se encuentra registrado.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        if Usuario.objects.filter(tipo_documento=tipo_doc, documento=documento).exists():
            messages.error(request, f"Ya existe un usuario con {tipo_doc} número {documento}.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        if Conductor.objects.filter(numero_licencia__iexact=numero_licencia).exists():
            messages.error(request, f"El número de licencia «{numero_licencia}» ya pertenece a otro conductor.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )

        fecha_venc = None
        if fecha_vencimiento_licencia:
            try:
                import datetime

                fecha_venc = datetime.date.fromisoformat(fecha_vencimiento_licencia)
                if fecha_venc < now().date():
                    messages.error(request, "La fecha de vencimiento de la licencia no puede estar en el pasado.")
                    return render(
                        request,
                        "usuarios/conductor_form.html",
                        {"form_data": form_data, "action": "crear"},
                        status=400,
                    )
            except ValueError:
                messages.error(request, "Formato de fecha de vencimiento inválido.")
                return render(
                    request,
                    "usuarios/conductor_form.html",
                    {"form_data": form_data, "action": "crear"},
                    status=400,
                )
        else:
            import datetime

            fecha_venc = now().date() + datetime.timedelta(days=365)

        try:
            with transaction.atomic():
                user = Usuario.objects.create_user(
                    username=email,
                    email=email,
                    password=password,
                    nombres=nombres,
                    apellidos=apellidos,
                    telefono=telefono,
                    rol="conductor",
                    tipo_documento=tipo_doc,
                    documento=documento,
                    estado=estado,
                    is_active=(estado == "activo"),
                )

                Conductor.objects.create(
                    usuario=user,
                    numero_licencia=numero_licencia,
                    categoria_licencia=categoria_licencia,
                    fecha_vencimiento_licencia=fecha_venc,
                    telefono_empresarial=telefono_empresarial,
                    estado=estado,
                    fecha_ingreso=now().date(),
                )

                registrar_actividad(
                    request,
                    "crear",
                    "conductor",
                    user.pk,
                    f"Admin registró al conductor {user.nombre_mostrar} ({numero_licencia})",
                )

            messages.success(request, f"Conductor {user.nombre_mostrar} registrado exitosamente.")
            return redirect("usuarios:lista_conductores")
        except IntegrityError as exc:
            logger.exception("Conflicto al crear conductor: %s", exc)
            messages.error(request, "Error de integridad: correo, documento o licencia ya existentes.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=400,
            )
        except Exception as exc:
            logger.exception("Fallo al crear conductor: %s", exc)
            messages.error(request, f"No se pudo completar el registro: {str(exc)}")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"form_data": form_data, "action": "crear"},
                status=500,
            )

    return render(request, "usuarios/conductor_form.html", {"form_data": {}, "action": "crear"})


@admin_required
def editar_conductor(request, id):
    conductor_user = get_object_or_404(
        Usuario.objects.select_related("perfil_conductor"), id=id, rol="conductor"
    )
    perfil, _ = Conductor.ensure_for_user(conductor_user)

    if request.method == "POST":
        nombres = (request.POST.get("nombres") or "").strip()
        apellidos = (request.POST.get("apellidos") or "").strip()
        email = (request.POST.get("email") or "").strip().casefold()
        telefono_raw = request.POST.get("telefono") or ""
        telefono = limpiar_telefono(telefono_raw)
        tipo_doc = request.POST.get("tipo_doc") or "CC"
        documento = limpiar_documento(request.POST.get("documento"))
        numero_licencia = (request.POST.get("numero_licencia") or "").strip()
        categoria_licencia = (request.POST.get("categoria_licencia") or perfil.categoria_licencia).strip()
        fecha_vencimiento_licencia = request.POST.get("fecha_vencimiento_licencia")
        telefono_empresarial_raw = request.POST.get("telefono_empresarial") or ""
        telefono_empresarial = limpiar_telefono(telefono_empresarial_raw)
        estado = request.POST.get("estado") or perfil.estado

        if (
            not all([nombres, apellidos, email, telefono, tipo_doc, documento, numero_licencia])
            or len(telefono) != 10
            or len(documento) != 10
            or (telefono_empresarial and len(telefono_empresarial) != 10)
        ):
            messages.error(
                request,
                "Completa todos los campos requeridos. El documento y el celular deben tener exactamente 10 dígitos.",
            )
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        if documento != conductor_user.documento:
            messages.error(request, "El número de documento no se puede modificar.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        if (
            not contiene_solo_numeros(telefono_raw)
            or not contiene_solo_numeros(telefono_empresarial_raw)
            or not documento.isdigit()
        ):
            messages.error(
                request, "Los campos numéricos (teléfono y documento) solo admiten números."
            )
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        try:
            validate_email(email)
        except ValidationError:
            messages.error(request, "Correo electrónico no válido.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        if (
            Usuario.objects.filter(Q(email__iexact=email) | Q(username__iexact=email))
            .exclude(pk=conductor_user.pk)
            .exists()
        ):
            messages.error(request, "El correo electrónico ya pertenece a otro usuario.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        if (
            Usuario.objects.filter(tipo_documento=tipo_doc, documento=documento)
            .exclude(pk=conductor_user.pk)
            .exists()
        ):
            messages.error(request, f"Ya existe otro usuario con {tipo_doc} número {documento}.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        if (
            Conductor.objects.filter(numero_licencia__iexact=numero_licencia)
            .exclude(pk=perfil.pk)
            .exists()
        ):
            messages.error(request, f"La licencia «{numero_licencia}» ya pertenece a otro conductor.")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=400,
            )

        fecha_venc = perfil.fecha_vencimiento_licencia
        if fecha_vencimiento_licencia:
            try:
                import datetime

                fecha_venc = datetime.date.fromisoformat(fecha_vencimiento_licencia)
            except ValueError:
                messages.error(request, "Fecha de vencimiento no válida.")
                return render(
                    request,
                    "usuarios/conductor_form.html",
                    {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                    status=400,
                )

        try:
            with transaction.atomic():
                conductor_user.nombres = nombres
                conductor_user.apellidos = apellidos
                conductor_user.email = email
                conductor_user.username = email
                conductor_user.telefono = telefono
                conductor_user.tipo_documento = tipo_doc
                conductor_user.estado = estado
                conductor_user.is_active = (estado == "activo")
                conductor_user.save()

                perfil.numero_licencia = numero_licencia
                perfil.categoria_licencia = categoria_licencia
                perfil.fecha_vencimiento_licencia = fecha_venc
                perfil.telefono_empresarial = telefono_empresarial
                perfil.estado = estado
                perfil.save()

                if estado != "activo":
                    conductor_user.invalidar_sesiones()

                registrar_actividad(
                    request,
                    "editar",
                    "conductor",
                    conductor_user.pk,
                    f"Admin actualizó datos del conductor {conductor_user.nombre_mostrar}",
                )

            messages.success(request, f"Conductor {conductor_user.nombre_mostrar} actualizado con éxito.")
            return redirect("usuarios:lista_conductores")
        except Exception as exc:
            logger.exception("Error actualizando conductor %s: %s", conductor_user.pk, exc)
            messages.error(request, f"Error al guardar los cambios: {str(exc)}")
            return render(
                request,
                "usuarios/conductor_form.html",
                {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"},
                status=500,
            )

    context = {"conductor_user": conductor_user, "perfil": perfil, "action": "editar"}
    return render(request, "usuarios/conductor_form.html", context)


@admin_required
@require_POST
def toggle_estado_conductor(request, id):
    conductor_user = get_object_or_404(Usuario, id=id, rol="conductor")
    perfil, _ = Conductor.ensure_for_user(conductor_user)

    from apps.logistica.models import Entrega

    nuevo_estado = "inactivo" if conductor_user.estado == "activo" else "activo"
    envios_activos = Entrega.objects.filter(
        conductor=perfil, estado__in=["pendiente", "en_ruta"]
    ).count()

    with transaction.atomic():
        conductor_user.estado = nuevo_estado
        conductor_user.is_active = (nuevo_estado == "activo")
        conductor_user.save(update_fields=["estado", "is_active"])

        perfil.estado = nuevo_estado
        perfil.save(update_fields=["estado"])

        if nuevo_estado == "inactivo":
            conductor_user.invalidar_sesiones()

        accion = "desactivado" if nuevo_estado == "inactivo" else "activado"
        registrar_actividad(
            request,
            "editar",
            "conductor",
            conductor_user.pk,
            f"Conductor {conductor_user.nombre_mostrar} {accion} por admin",
        )

    msg = f"Conductor {conductor_user.nombre_mostrar} {accion} correctamente."
    if nuevo_estado == "inactivo" and envios_activos > 0:
        msg += f" (Atención: tiene {envios_activos} entrega(s) en curso)."
    messages.success(request, msg)
    return redirect("usuarios:lista_conductores")


@admin_required
@require_POST
def eliminar_conductor(request, id):
    conductor_user = get_object_or_404(Usuario, id=id, rol="conductor")
    perfil = getattr(conductor_user, "perfil_conductor", None)

    nombre = conductor_user.nombre_mostrar
    with transaction.atomic():
        if perfil:
            perfil.estado = "inactivo"
            perfil.save(update_fields=["estado"])
        conductor_user.is_active = False
        conductor_user.estado = "inactivo"
        conductor_user.save(update_fields=["is_active", "estado"])
        registrar_actividad(
            request,
            "desactivar",
            "conductor",
            id,
            f"Admin inhabilitó cuenta del conductor: {nombre}",
        )

    messages.success(request, f"Conductor {nombre} inhabilitado correctamente.")
    return redirect("usuarios:lista_conductores")


@admin_required
def detalle_conductor(request, id):
    conductor_user = get_object_or_404(
        Usuario.objects.select_related("perfil_conductor"), id=id, rol="conductor"
    )
    perfil, _ = Conductor.ensure_for_user(conductor_user)

    from apps.logistica.models import Entrega, Novedad
    from apps.logistica.services import ESTADOS_ENTREGA_ACTIVA

    entregas = Entrega.objects.filter(conductor=perfil)
    entregas_activas = list(
        entregas.filter(estado__in=ESTADOS_ENTREGA_ACTIVA)
        .exclude(pedido__estado__in=(Pedido.ENTREGADO, Pedido.CANCELADO))
        .select_related("pedido", "vehiculo")
        .order_by("-fecha_salida")
    )
    novedades = Novedad.objects.filter(entrega__conductor=perfil).order_by("-fecha_generada")
    vehiculo_actual = perfil.vehiculo_actual or next(
        (entrega.vehiculo for entrega in entregas_activas if entrega.vehiculo_id),
        None,
    )
    historial_vehiculos = perfil.asignaciones_vehiculo.select_related("vehiculo").order_by(
        "-fecha_asignacion"
    )

    context = {
        "conductor_user": conductor_user,
        "perfil": perfil,
        "vehiculo_actual": vehiculo_actual,
        "entregas_activas": entregas_activas,
        "entregas_total": entregas.filter(estado="entregado").count(),
        "novedades": novedades,
        "historial_vehiculos": historial_vehiculos,
    }
    return render(request, "usuarios/conductor_detalle.html", context)


@admin_required
def asignar_vehiculo_conductor(request, conductor_id):
    usuario = get_object_or_404(Usuario, id=conductor_id, rol="conductor")
    conductor = usuario.conductor_profile
    if conductor is None:
        conductor, _ = Conductor.ensure_for_user(usuario)
        messages.warning(
            request,
            "Se creó un perfil provisional para este conductor. Actualiza la licencia más adelante.",
        )

    vehiculo_actual = conductor.vehiculo_actual
    default_initial = {"vehiculo": vehiculo_actual.id_vehiculo} if vehiculo_actual else None

    if request.method == "POST":
        form = AsignarVehiculoForm(request.POST, conductor=conductor)
        if form.is_valid():
            vehiculo_seleccionado = form.cleaned_data["vehiculo"]
            try:
                with transaction.atomic():
                    if (
                        vehiculo_actual
                        and vehiculo_actual.id_vehiculo == vehiculo_seleccionado.id_vehiculo
                    ):
                        messages.info(request, "El conductor ya tiene asignado ese vehículo.")
                    else:
                        reserva = conductor.asignar_vehiculo(vehiculo_seleccionado)
                        notificar_reserva_vehiculo(reserva)
                        messages.success(
                            request,
                            f"Vehículo {vehiculo_seleccionado.placa} asignado a {usuario.nombres} correctamente.",
                        )
                return redirect("usuarios:lista_conductores")
            except Exception as e:
                logger.error("Error asignando vehículo: %s", e, exc_info=True)
                messages.error(request, f"No fue posible guardar la asignación: {str(e)}")
    else:
        form = AsignarVehiculoForm(conductor=conductor, initial=default_initial)

    historial = conductor.asignaciones_vehiculo.select_related("vehiculo").order_by(
        "-fecha_asignacion"
    )
    context = {
        "usuario": usuario,
        "conductor": conductor,
        "vehiculo_actual": vehiculo_actual,
        "form": form,
        "historial": historial,
    }
    return render(request, "usuarios/asignar_vehiculo_conductor.html", context)



@login_required
@role_required(["admin", "conductor"])
def perfil_conductor(request):
    conductor_id = request.GET.get("id")

    if conductor_id and request.user.rol == "admin":
        usuario_conductor = get_object_or_404(Usuario, id=conductor_id)
    else:
        usuario_conductor = request.user

    perfil_conductor, _ = Conductor.ensure_for_user(usuario_conductor)
    pedidos = Pedido.objects.filter(conductor=perfil_conductor).select_related(
        "usuario", "cliente__usuario"
    )
    viajes_completados = pedidos.filter(estado=Pedido.ENTREGADO).count()

    from apps.logistica.models import Entrega

    try:
        ultima_entrega = (
            Entrega.objects.filter(conductor=perfil_conductor)
            .select_related("vehiculo", "pedido")
            .order_by("-fecha_salida")
            .first()
        )
        vehiculo = ultima_entrega.vehiculo if ultima_entrega else None
    except Conductor.DoesNotExist:
        vehiculo = None
    except Exception as exc:
        logger.warning("Fallo cargando perfil de conductor: %s", exc)
        vehiculo = None

    context = {
        "conductor": usuario_conductor,
        "perfil_conductor": perfil_conductor,
        "pedidos": pedidos,
        "viajes_completados": viajes_completados,
        "en_ruta_count": pedidos.filter(estado=Pedido.EN_RUTA).count(),
        "vehiculo": vehiculo,
    }
    return render(request, "usuarios/perfil-conductor.html", context)


@login_required
@require_POST
def cambiar_password_perfil(request):
    """Cambia la contraseña del usuario autenticado desde su perfil (Admin, Cliente o Conductor)."""
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.forms import PasswordChangeForm

    form = PasswordChangeForm(request.user, request.POST)
    if form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        if (
            (not getattr(settings, "AISLAR_BD_LOCAL", False) or get_db_preference() == PREF_REMOTA)
            and "remota" in settings.DATABASES
            and conexion_remota_disponible()
        ):
            try:
                Usuario._base_manager.using("remota").filter(pk=user.pk).update(
                    password=user.password
                )
            except Exception:
                pass
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": True, "message": "Contraseña actualizada correctamente."})
        messages.success(request, "Contraseña actualizada correctamente.")
        referer = request.META.get("HTTP_REFERER", "")
        if referer and url_has_allowed_host_and_scheme(
            referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(referer)
        return redirect("usuarios:panel")

    first_error = next(
        (str(err) for errs in form.errors.values() for err in errs),
        "No se pudo actualizar la contraseña.",
    )
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"ok": False, "error": first_error}, status=400)
    messages.error(request, first_error)
    referer = request.META.get("HTTP_REFERER", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(referer)
    return redirect("usuarios:panel")


@admin_required
@require_POST
def sincronizar_bd_local_view(request):
    """Sincroniza manualmente cambios nuevos desde Neon ('remota') hacia SQLite ('local')."""
    from config.sync_local import sincronizar_cambios_remota_a_local

    if getattr(settings, "AISLAR_BD_LOCAL", False) and not settings.OFFLINE_MODE:
        msg = "Para actualizar la base de pruebas, combina una copia descargada de Neon en modo local."
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "error": msg}, status=409)
        messages.info(request, msg)
        return redirect("usuarios:copias_seguridad")

    if "remota" not in settings.DATABASES or not conexion_remota_disponible():
        msg = "No hay conexión con la nube (Neon) para sincronizar."
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": False, "error": msg}, status=503)
        messages.error(request, msg)
        return redirect("usuarios:copias_seguridad")

    res = sincronizar_cambios_remota_a_local()
    descargados = res.get("registros_descargados", 0)
    tablas = res.get("tablas_actualizadas", 0)
    msg = (
        f"Base local actualizada: {descargados} registros sincronizados ({tablas} tablas)."
        if descargados > 0
        else "Base local al día: no había cambios pendientes en la nube."
    )
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"ok": True, "message": msg, **res})
    messages.success(request, msg)
    return redirect("usuarios:copias_seguridad")


# =====================================================================
# RECUPERAR CONTRASEÑA
# =====================================================================
class PasswordResetModeMixin:
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["recuperacion_local"] = getattr(settings, "OFFLINE_MODE", False)
        return context


class CustomPasswordResetDoneView(PasswordResetModeMixin, PasswordResetDoneView):
    template_name = "usuarios/password_enviado.html"


class CustomPasswordResetView(PasswordResetModeMixin, PasswordResetView):
    form_class = CustomPasswordResetForm
    template_name = "usuarios/recuperar_password.html"
    email_template_name = "registration/password_reset_email.txt"
    html_email_template_name = "registration/password_reset_email.html"
    subject_template_name = "registration/password_reset_subject.txt"
    success_url = reverse_lazy("usuarios:password_reset_done")
    from_email = None

    def form_valid(self, form):
        try:
            return super().form_valid(form)
        except (smtplib.SMTPException, OSError, requests.RequestException) as exc:
            logger.warning(
                "Password reset email delivery failed (%s)",
                type(exc).__name__,
            )
            form.add_error(
                None,
                ("No pudimos generar las instrucciones locales. Revisa la terminal del servidor."
                 if getattr(settings, "OFFLINE_MODE", False)
                 else "No pudimos enviar el correo de recuperación. Intenta de nuevo más tarde."),
            )
            return self.form_invalid(form)


# =====================================================================
# CERRAR SESIÓN
# =====================================================================
@require_http_methods(["GET", "POST"])
def cerrar_sesion(request):
    if request.user.is_authenticated:
        from config.utils import clear_user_cache

        clear_user_cache(request.user.id)

        try:
            registrar_actividad(
                request,
                "logout",
                "usuarios",
                request.user.id,
                f"Cierre de sesión del usuario: {request.user.username}",
            )
        except IntegrityError as exc:
            logger.warning("Conflicto historial logout: %s", exc)
        except Exception as e:
            logger.error("Fallo registrando logout: %s", e)

    logout(request)
    response = redirect("usuarios:login")
    response.delete_cookie(LOGIN_REMEMBER_COOKIE, samesite="Lax")
    return response


# =====================================================================
# NOTIFICACIONES
# =====================================================================
@login_required
@require_http_methods(["GET", "POST"])
def lista_notificaciones(request):
    if request.method == "POST":
        usuario = getattr(request.user, "usuario", request.user)
        Notificacion.objects.filter(usuario=usuario, leida=False).update(leida=True)
        cache.delete(f"notif_user_{usuario.pk}")

        referer = request.META.get("HTTP_REFERER", "")
        if referer and url_has_allowed_host_and_scheme(
            url=referer,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(referer)
        return redirect("usuarios:panel")

    notificaciones = request.user.notificaciones.all().order_by("-fecha")
    context = {"notificaciones": notificaciones}
    return render(request, "usuarios/notificaciones.html", context)


@login_required
def notificaciones_estado_json(request):
    from django.http import JsonResponse

    usuario = getattr(request.user, "usuario", request.user)
    notificaciones = Notificacion.objects.filter(usuario=usuario)
    # El máximo incluye las leídas y las que no caben en el menú de seis elementos.
    latest_id = notificaciones.order_by("-pk").values_list("pk", flat=True).first() or 0
    unread_count = notificaciones.filter(leida=False).count()
    recientes = list(
        notificaciones
        .order_by("leida", "-fecha")
        .only("id", "titulo", "mensaje", "fecha", "leida", "tipo", "link")[:6]
    )
    items = []
    for n in recientes:
        items.append(
            {
                "id": n.id,
                "titulo": n.titulo,
                "mensaje": n.mensaje,
                "tipo": n.tipo,
                "leida": n.leida,
                "fecha": timezone.localtime(n.fecha).strftime("%d/%m/%Y %I:%M %p") if n.fecha else "",
                "fecha_ts": int(n.fecha.timestamp()) if n.fecha else 0,
                "url": reverse("usuarios:marcar_notificacion_leida", args=[n.id]),
            }
        )
    latest_unread = next((item for item in items if not item["leida"]), None)
    return JsonResponse(
        {
            "unread_count": unread_count,
            "notification_scope": f"{notificaciones.db}:{usuario.pk}",
            "latest_id": max((latest_id, *(item["id"] for item in items))),
            "latest_unread": latest_unread,
            "items": items,
        }
    )


@login_required
@require_http_methods(["GET", "POST"])
def marcar_notificacion_leida(request, id):
    from django.utils.http import url_has_allowed_host_and_scheme

    try:
        notificacion = get_object_or_404(request.user.notificaciones, id=id)
        notificacion.leida = True
        notificacion.save(update_fields=["leida"])
        cache.delete(f"notif_user_{request.user.pk}")

        if notificacion.link and url_has_allowed_host_and_scheme(
            url=notificacion.link,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            return redirect(notificacion.link)
    except Exception as exc:
        logger.warning("No se pudo marcar notificación: %s", exc)
    return redirect("usuarios:notificaciones")


@login_required
def configuraciones_usuario(request):
    usuario = request.user
    if request.method == "POST":
        messages.success(request, "Configuraciones actualizadas correctamente.")
        return redirect("usuarios:configuraciones")
    context = {"usuario": usuario}
    return render(request, "usuarios/configuraciones.html", context)


@admin_required
@require_POST
def cambiar_modo_bd(request):
    """Cambia la base de trabajo de la sesión entre SQLite y Neon."""
    if getattr(settings, "NEON_PRIMARY", False):
        messages.info(request, "Este despliegue usa Neon como base principal.")
        return redirect("usuarios:panel")

    modo = request.POST.get("modo", "").strip().lower()
    nuevo_modo = None
    mensaje_ok = None
    sincronizacion_pendiente = False

    if modo not in (PREF_LOCAL, PREF_REMOTA):
        messages.error(request, "Modo de base de datos no válido.")
    elif modo == PREF_REMOTA:
        invalidate_connection_cache()
        if "remota" not in settings.DATABASES:
            messages.error(
                request,
                "La base remota no está configurada. Define DATABASE_URL en tu archivo .env.",
            )
        elif not conexion_remota_disponible():
            messages.error(
                request,
                "No hay conexión con la base remota. Revisa tu internet o las credenciales de Neon.",
            )
        else:
            nuevo_modo = PREF_REMOTA
            mensaje_ok = "Cambiado a modo Remoto (Neon)."
    else:
        nuevo_modo = PREF_LOCAL
        mensaje_ok = "Cambiado a modo Local (SQLite)."
        if (
            not getattr(settings, "AISLAR_BD_LOCAL", False)
            and "remota" in settings.DATABASES
            and conexion_remota_disponible()
        ):
            sincronizacion_pendiente = True

    if nuevo_modo:
        invalidate_connection_cache()
        try:
            cache.clear()
        except Exception:
            pass

        if request.user.is_authenticated:
            logout(request)
        request.session["bd_preferida"] = nuevo_modo
        request.session.modified = True
        messages.success(request, mensaje_ok)
        if sincronizacion_pendiente:
            messages.warning(
                request,
                "Sincronización sugerida: ejecuta `python manage.py sincronizar` "
                "para llevar los datos de la nube a la base local.",
            )
        response = redirect("usuarios:login")
        response.set_cookie(
            "bd_preferida", nuevo_modo, max_age=31536000, httponly=True, samesite="Lax"
        )
        return response

    destino = request.META.get("HTTP_REFERER", "")
    if not destino or not url_has_allowed_host_and_scheme(
        destino, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        destino = reverse("usuarios:login")
    return redirect(destino)


@login_required
@require_http_methods(["GET", "HEAD"])
def foto_perfil_archivo(request, nombre):
    from .models import FotoPerfilArchivo

    tipos = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    formato = nombre.rsplit(".", 1)[-1].lower()
    tipo = tipos.get("." + formato)
    if not getattr(settings, "PROFILE_PHOTOS_IN_DATABASE", False) or not tipo:
        raise Http404
    foto = get_object_or_404(FotoPerfilArchivo.objects.using("default"), nombre=nombre)
    response = HttpResponse(bytes(foto.contenido), content_type=tipo)
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, max-age=3600"
    return response
