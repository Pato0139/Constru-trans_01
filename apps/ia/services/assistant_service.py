import logging
import random
import re
import time

from django.utils import timezone

from apps.ia.models import AIPromptTemplate, ConversationMessage, UserFeedback

from .context_service import obtener_contexto_datos
from .conversation_service import add_message_to_conversation, get_conversation
from .formatting_service import format_number_es
from .kb_service import check_knowledge_base, update_knowledge_base
from .llm_service import LLM_MODEL, LLM_PROVIDER, preguntar_llm
from .math_service import evaluar_expresion_matematica
from .orm_query_service import consultar_datos
from .project_knowledge_service import responder_conocimiento_proyecto
from .time_service import responder_hora
from .web_search_service import buscar_web_si_aplica

logger = logging.getLogger(__name__)


def _primer_nombre_usuario(usuario) -> str:
    """Devuelve únicamente el primer nombre del usuario autenticado."""
    if not usuario or not getattr(usuario, "is_authenticated", False):
        return ""
    if hasattr(usuario, "primer_nombre"):
        return (usuario.primer_nombre or "").strip()
    base = (
        getattr(usuario, "nombres", "")
        or getattr(usuario, "first_name", "")
        or getattr(usuario, "username", "")
        or ""
    ).strip()
    return base.split()[0] if base else ""


def _obtener_perfil_auditoria(usuario, dias: int = 7) -> dict:
    """Obtiene el perfil de auditoría administrativa del usuario."""
    try:
        from apps.auditoria.utils import obtener_perfil_auditoria_usuario

        return obtener_perfil_auditoria_usuario(usuario, dias_reciente=dias)
    except Exception:
        fecha_registro = getattr(usuario, "date_joined", None) if usuario else None
        es_reciente = False
        if fecha_registro:
            try:
                es_reciente = (timezone.now() - fecha_registro).total_seconds() <= dias * 86400
            except Exception:
                es_reciente = False
        return {
            "fecha_creacion": fecha_registro,
            "dias_antiguedad": None,
            "origen_fecha": "usuario" if fecha_registro else "desconocido",
            "es_cuenta_reciente": es_reciente,
            "total_acciones": 0,
            "total_logins": 0,
            "ultima_actividad": None,
        }


_SALUDO_PURO_RE = re.compile(
    r"^\s*¡?\s*("
    r"hola+|holi+s?|hey+|hi+|hello|"
    r"buenas?(\s+(tardes|noches|dias|días))?|"
    r"buenos\s+(dias|días)|buen\s+(dia|día)|"
    r"saludos|qu[eé]\s+tal|c[oó]mo\s+est[aá]s?"
    r")(\s+(asistente|bot|ia|constru[\s-]*trans|amigo))?\s*[!?.]*\s*$",
    re.IGNORECASE,
)


def _es_saludo_puro(mensaje: str) -> bool:
    """Devuelve True únicamente si el mensaje es un saludo corto sin otra consulta."""
    return bool(_SALUDO_PURO_RE.match((mensaje or "").strip()))


def _responder_saludo_puro(mensaje: str, usuario, perfil_auditoria: dict):
    """Responde saludos puros de forma breve, con primer nombre y validación de cuenta nueva."""
    if not _es_saludo_puro(mensaje):
        return None
    primer_nombre = _primer_nombre_usuario(usuario)
    saludo = f"¡Hola {primer_nombre}!" if primer_nombre else "¡Hola!"
    if perfil_auditoria.get("es_cuenta_reciente"):
        return (
            f"{saludo} Veo que tu cuenta es nueva. ¿Qué te gustaría aprender primero para manejar Constru-Trans? "
            "(por ejemplo: guía rápida, pedidos o materiales)"
        )
    return f"{saludo} ¿En qué te ayudo hoy?"


def _contiene_palabra_completa(texto: str, palabras) -> bool:
    """Comprueba coincidencias por palabra/frase completa evitando falsos positivos (ej. 'ahora' vs 'hora')."""
    if not texto:
        return False
    return any(re.search(rf"\b{re.escape(p)}\b", texto) for p in palabras)


def _es_cuenta_recien_creada(usuario, dias: int = 7) -> bool:
    """Determina desde Auditoría (Historial) si la cuenta del usuario es reciente."""
    if not usuario or not getattr(usuario, "is_authenticated", False):
        return False
    return bool(_obtener_perfil_auditoria(usuario, dias=dias).get("es_cuenta_reciente", False))


def _responder_guia_o_cuenta(mensaje: str, usuario, perfil_auditoria: dict):
    """
    Responde de forma corta y útil sobre:
    - Antigüedad/creación y actividad de la cuenta (leyendo Auditoría)
    - Guías rápidas de inicio adaptadas al rol (admin, cliente, conductor)
    - Pasos concretos para tareas frecuentes del sistema
    """
    if not usuario or not getattr(usuario, "is_authenticated", False):
        return None

    m = normalizar_texto(mensaje)
    primer_nombre = _primer_nombre_usuario(usuario)
    rol = (getattr(usuario, "rol", "") or "").lower()

    # 1. Consultas sobre creación/antigüedad/actividad de la cuenta en Auditoría
    if any(
        k in m
        for k in [
            "cuando se creo mi cuenta",
            "cuando cree mi cuenta",
            "mi cuenta es nueva",
            "mi cuenta es reciente",
            "antiguedad de mi cuenta",
            "auditoria de mi cuenta",
            "mi actividad",
        ]
    ):
        fecha = perfil_auditoria.get("fecha_creacion")
        dias = perfil_auditoria.get("dias_antiguedad")
        origen = (
            "Auditoría del sistema"
            if perfil_auditoria.get("origen_fecha") == "auditoria"
            else "registro de usuario"
        )
        acciones = perfil_auditoria.get("total_acciones", 0)
        if fecha:
            fecha_local = timezone.localtime(fecha) if timezone.is_aware(fecha) else fecha
            fecha_txt = fecha_local.strftime("%d/%m/%Y %I:%M %p")
            estado_txt = "cuenta reciente" if perfil_auditoria.get("es_cuenta_reciente") else "cuenta con trayectoria"
            dias_txt = f"hace {dias} día(s)" if dias is not None else "recientemente"
            return (
                f"{primer_nombre}, según {origen} tu cuenta se creó el {fecha_txt} ({dias_txt}; {estado_txt}). "
                f"Registras {acciones} evento(s) en auditoría."
            )
        return f"{primer_nombre}, no encontré la fecha de creación en auditoría, pero registras {acciones} evento(s)."

    # 2. Guías rápidas / capacidades / aprendizaje según rol
    if any(
        k in m
        for k in [
            "guia rapida",
            "quiero aprender",
            "como empiezo",
            "como usar el sistema",
            "como manejo el sistema",
            "ensename",
            "tutorial",
            "que puedo hacer aqui",
            "que puedes hacer",
            "que sabes hacer",
            "que haces",
            "en que me ayudas",
            "en que puedes ayudar",
            "ayuda para empezar",
        ]
    ):
        if rol == "cliente":
            return (
                f"Guía rápida para ti, {primer_nombre}:\n"
                "1. Pedidos: entra a 'Mis Pedidos' → 'Nuevo pedido', elige materiales y marca tu dirección en el mapa.\n"
                "2. Pagos: en 'Mis Pagos' sube tu comprobante para validación.\n"
                "3. Seguimiento: revisa el estado de tus entregas en tiempo real.\n"
                "¿Cuál paso quieres ver en detalle?"
            )
        if rol == "conductor":
            return (
                f"Guía rápida para ti, {primer_nombre}:\n"
                "1. Entregas: abre 'Mis Entregas' para ver tus despachos y la ruta en mapa.\n"
                "2. Evidencias: marca 'En camino' o 'Entregado' y adjunta foto si aplica.\n"
                "3. Novedades: reporta cualquier imprevisto desde el detalle de la entrega.\n"
                "¿Qué parte quieres aprender primero?"
            )
        return (
            f"Guía rápida de administración, {primer_nombre}:\n"
            "1. Catálogo: gestiona categorías, marcas y materiales con control de stock.\n"
            "2. Ventas y Pagos: aprueba pedidos y valida comprobantes en 'Pagos'.\n"
            "3. Logística: asigna conductores/vehículos y sigue entregas.\n"
            "4. Respaldo y Auditoría: descarga backups y revisa actividad en tiempo real.\n"
            "¿Qué módulo quieres que te explique?"
        )

    # 3. Pasos concretos para tareas comunes
    if "como crear un pedido" in m or "como hago un pedido" in m:
        return (
            "Para crear un pedido:\n"
            "1. Ve a 'Pedidos' → botón 'Nuevo Pedido'.\n"
            "2. Selecciona los materiales y cantidades.\n"
            "3. Elige la ubicación de entrega en el mapa y confirma."
        )
    if "como subir comprobante" in m or "como subir un comprobante" in m or "como pagar" in m:
        return (
            "Para registrar un comprobante de pago:\n"
            "1. Entra a 'Pagos' (o 'Mis Pagos').\n"
            "2. Abre el pago pendiente y adjunta la foto o PDF del comprobante.\n"
            "3. El administrador lo validará y recibirás notificación."
        )
    if "como reportar una novedad" in m or "como reporto una novedad" in m:
        return (
            "Para reportar una novedad:\n"
            "1. Abre 'Logística' → 'Entregas' (o 'Mis Entregas').\n"
            "2. Selecciona la entrega afectada y pulsa 'Reportar novedad'.\n"
            "3. Describe el incidente y guarda para notificar al equipo."
        )
    if "como descargar backup" in m or "como hacer backup" in m or "respaldo" in m and "como" in m:
        return (
            "Para descargar el respaldo actualizado:\n"
            "1. En el panel de Administrador, abre la opción 'Backup BD'.\n"
            "2. El sistema sincroniza local y nube antes de generar el ZIP y te lo descarga listo."
        )

    return None


def expandir_mensaje_contextual(mensaje: str, historial: list) -> str:
    m = (mensaje or "").strip().lower()

    if not historial:
        return mensaje

    if m.startswith("y en "):
        ultimos_usuario = [
            h.get("content") or h.get("text") or ""
            for h in reversed(historial)
            if (h.get("role") == "user" or h.get("sender") == "user")
        ]
        ultimo = ultimos_usuario[0].lower() if ultimos_usuario else ""

        if any(
            k in ultimo for k in ["hora", "horas", "día", "dia", "noche", "qué hora", "que hora"]
        ):
            lugar = mensaje.strip()[4:].strip()
            return f"¿Qué hora es en {lugar} y si es de día o de noche?"

    return mensaje


def normalizar_texto(texto):
    """Elimina acentos, puntuación y pasa a minúsculas"""
    texto = texto.lower()
    # Eliminar puntuación
    texto = re.sub(r"[^\w\s]", "", texto)
    # Eliminar acentos
    replacements = {
        "á": "a",
        "é": "e",
        "í": "i",
        "ó": "o",
        "ú": "u",
        "à": "a",
        "è": "e",
        "ì": "i",
        "ò": "o",
        "ù": "u",
        "ä": "a",
        "ë": "e",
        "ï": "i",
        "ö": "o",
        "ü": "u",
    }
    for a, b in replacements.items():
        texto = texto.replace(a, b)
    return texto


def has_keywords(check_strings, keywords):
    """Check if any keyword exists in any of the check_strings, with normalization"""
    # Normalize all keywords first
    normalized_keywords = []
    for k in keywords:
        normalized_keywords.append(k)
        normalized_keywords.append(normalizar_texto(k))
    normalized_keywords = list(set(normalized_keywords))  # Remove duplicates

    # Check both original and normalized check strings
    for s in check_strings:
        normalized_s = normalizar_texto(s)
        for k in normalized_keywords:
            if k in s or k in normalized_s:
                return True
    return False


def obtener_respuesta_fija(parte, check_strings):
    """Devuelve respuestas fijas para preguntas sobre la plataforma"""
    # 1) Preguntas sobre la empresa/web
    if has_keywords(
        check_strings,
        [
            "que es",
            "qué es",
            "que es constru trans",
            "qué es constru trans",
            "que es constru",
            "qué es constru",
        ],
    ):
        return "Constru-Trans es una plataforma integral de gestión para empresas de construcción y transporte. Te ayuda a administrar inventario, pedidos, compras, facturación, vehículos, conductores y más."

    if has_keywords(
        check_strings,
        [
            "para que sirve",
            "para qué sirve",
            "que puedo hacer",
            "qué puedo hacer",
            "modulos",
            "módulos",
            "que tiene",
            "qué tiene",
        ],
    ):
        return """¿Qué puedes hacer en Constru-Trans?
- 📦 Gestión de inventario y materiales
- 🛒 Gestión de pedidos de clientes
- 🛒 Gestión de compras a proveedores
- 🧾 Facturación y pagos
- 🚛 Gestión de flota de vehículos
- 🧑✈ Gestión de conductores y usuarios
- 📊 Reportes y estadísticas
- 📝 Historial de actividades

Sí es para clientes, administradores y conductores: cada uno tiene su propio panel adaptado."""

    if has_keywords(check_strings, ["como funciona", "cómo funciona"]):
        return "Constru-Trans funciona como sistema de gestión empresarial. Los clientes crean pedidos, los administradores procesan y supervisan, y los conductores hacen las entregas. Todo integrado para optimizar la logística y el flujo de trabajo."

    if has_keywords(
        check_strings,
        [
            "para clientes",
            "para admin",
            "para administrador",
            "para conductores",
            "tambien sirve",
            "también sirve",
        ],
    ):
        return "¡Sí! Constru-Trans está diseñado para todos: clientes (hacen pedidos y siguen sus entregas), administradores (supervisan todo), conductores (gestionan entregas y vehículos)."

    # 2) Preguntas de navegación y clientes
    if has_keywords(
        check_strings,
        [
            "como creo un pedido",
            "cómo creo un pedido",
            "solicitar materiales",
            "crear pedido",
            "hacer un pedido",
        ],
    ):
        return "Para crear un pedido: 1) Ve al menú > Pedidos > Crear pedido; 2) Selecciona los materiales; 3) Confirma el pedido y envía!"

    if has_keywords(
        check_strings,
        ["como veo mis pedidos", "ver mis pedidos", "ver historial de pedidos", "mis pedidos"],
    ):
        return "Para ver tus pedidos: Menú > Mis pedidos o Pedidos > Historial."

    if has_keywords(
        check_strings,
        [
            "seguimiento entrega",
            "seguimiento de entrega",
            "como sigo una entrega",
            "cómo sigo una entrega",
        ],
    ):
        return "Para hacer seguimiento de tu pedido: Mis pedidos > Selecciona el pedido > Ver seguimiento de entrega!"

    if has_keywords(
        check_strings, ["cancelar pedido", "como cancelo un pedido", "cómo cancelo un pedido"]
    ):
        return "Para cancelar un pedido: Mis pedidos > Selecciona el pedido > Cancelar (solo si el pedido esté en estado pendiente)."

    if has_keywords(
        check_strings,
        [
            "descargar factura",
            "descargar facturas",
            "descargar una factura",
            "ver facturas",
            "mis facturas",
        ],
    ):
        return "Para ver y descargar tus facturas: Facturas > Mis facturas > Selecciona la factura y descarga!"

    if has_keywords(
        check_strings,
        ["realizar un pago", "realizar pago", "como hago un pago", "cómo hago un pago"],
    ):
        return "Para hacer un pago: Mis facturas > Selecciona la factura pendiente > Realizar pago!"

    if has_keywords(check_strings, ["contacto soporte", "contactar soporte", "soporte", "ayuda"]):
        return "Para contactar a soporte: Página de Ayuda > Formulario o botón de Soporte en la barra de navegación!"

    if has_keywords(
        check_strings,
        ["donde esta boton", "dónde está el boton", "boton para pedido", "botón para pedido"],
    ):
        return "El botón para crear un pedido está en la página principal o en el menú Pedidos!"

    if has_keywords(
        check_strings,
        [
            "diferencia entre pedidos",
            "compras",
            "facturacion",
            "facturación",
            "que diferencia",
            "qué diferencia",
        ],
    ):
        return "Diferencia entre módulos:\n- Pedidos: Solicitudes de clientes\n- Compras: Pedidos a proveedores\n- Facturación: Facturas y cobros"

    if has_keywords(
        check_strings,
        [
            "que guarda",
            "qué guarda",
            "informacion guarda",
            "información guarda",
            "que registra",
            "qué registra",
        ],
    ):
        return "El sistema registra: usuarios, clientes, proveedores, materiales y stock, pedidos, compras, facturas, pagos, vehículos, conductores y todo el historial de actividades."

    if has_keywords(
        check_strings,
        [
            "sin internet",
            "offline first",
            "offline-first",
            "que significa offline",
            "qué significa offline",
        ],
    ):
        return "Constru-Trans es offline-first: funciona sin internet. Las operaciones locales, y cuando reestableces la conexión, se sincroniza!"

    # 3) Reportes
    if has_keywords(
        check_strings,
        ["reportes", "que reportes", "qué reportes", "exportar", "pdf", "excel", "xml"],
    ):
        return "¡Sí! Puedes generar reportes de clientes, inventario, ventas y pedidos, y exportarlos a PDF, Excel y XML! Ve al menú Reportes."

    # 4) Historial y auditoría
    if has_keywords(
        check_strings,
        [
            "historial de actividades",
            "auditoria",
            "auditoría",
            "que acciones registra",
            "qué acciones registra",
            "inicios de sesion",
            "inicios de sesión",
            "cierre de sesion",
            "cierre de sesión",
        ],
    ):
        return "El sistema registra todas las acciones importantes! Ve a Menú > Historial para revisar todas las actividades, incluyendo inicios y cierres de sesión, y puedes filtrar por fecha!"

    # 5) Preguntas de conductores
    if has_keywords(
        check_strings,
        [
            "panel del conductor",
            "panel conductor",
            "historial de entregas",
            "historial entregas",
            "donde veo",
            "dónde veo",
        ],
    ):
        return "Para conductores: Menú principal es tu panel! Historial de entregas está en el menú del conductor."

    return None


def procesar_parte_pregunta(parte, datos, secciones_vistas=None, usuario=None, rol_usuario=None):
    """Procesa una parte individual de la pregunta y devuelve la respuesta"""
    if secciones_vistas is None:
        secciones_vistas = set()

    parte_normalizada = normalizar_texto(parte)
    parte_lower = parte.lower()
    # Also create a combined check list that includes both normalized and original lower
    check_strings = [parte_normalizada, parte_lower]
    respuestas = []

    # 0. VERIFICAR PRIMERO RESPUESTAS FIJAS
    respuesta_fija = obtener_respuesta_fija(parte, check_strings)
    if respuesta_fija:
        return [respuesta_fija]

    # --- 0. OPERACIONES MATEMÁTICAS PRIMERO (para esta parte) ---
    try:
        tiene_numeros = bool(re.search(r"\d", parte))
        tiene_palabras_matematicas = has_keywords(
            check_strings,
            [
                "cuanto es",
                "cuánto es",
                "calcular",
                "calcula",
                "resultado de",
                "sumar",
                "restar",
                "multiplicar",
                "dividir",
            ],
        )

        if tiene_numeros or tiene_palabras_matematicas:
            allowed_chars = re.compile(
                r"[\d\.\(\)\+\-\*/\^\s]|más|menos|por|entre|ra[íi]z|sqrt|sen|sin|cos|tan|log|ln|exp|pi|e|fact|factorial|abs|round",
                re.IGNORECASE,
            )
            extracted_parts = allowed_chars.findall(parte_lower)
            if extracted_parts:
                extracted_expr = "".join(extracted_parts).strip()
                tiene_digito = bool(re.search(r"\d", extracted_expr))
                tiene_operacion = bool(
                    re.search(
                        r"[\+\-\*/\^]|más|menos|por|entre|ra[íi]z|sqrt|sen|sin|cos|tan|log|ln|exp|pi|fact|factorial|abs|round",
                        extracted_expr,
                        re.IGNORECASE,
                    )
                )
                if tiene_digito or tiene_operacion:
                    if extracted_expr and len(extracted_expr) >= 3:
                        resultado = evaluar_expresion_matematica(extracted_expr)
                        if resultado is not None:
                            respuestas.append(f"{resultado}")
    except Exception:
        logger.exception("Error en procesar_parte_pregunta matemáticas")

    # --- SECCIONES ADMINISTRATIVAS: solo admin ---
    es_admin = rol_usuario in ("admin", "administrador") or rol_usuario is None

    if es_admin:
        # --- USUARIOS ---
        if (
            has_keywords(
                check_strings,
                [
                    "usuario",
                    "usuarios",
                    "admin",
                    "administrador",
                    "administradores",
                    "adminds",
                    "conductor",
                    "conductores",
                    "cliente",
                    "clientes",
                ],
            )
            and "ESTADO DE USUARIOS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE USUARIOS"]

            hay_vehiculos = has_keywords(
                check_strings,
                [
                    "vehiculo",
                    "vehiculos",
                    "vehículo",
                    "vehículos",
                    "auto",
                    "autos",
                    "carro",
                    "carros",
                    "camion",
                    "camiones",
                    "asociado",
                    "asignado",
                    "cada conductor",
                ],
            )
            if not hay_vehiculos or has_keywords(
                check_strings,
                [
                    "usuario",
                    "usuarios",
                    "total",
                    "hay",
                    "cuantos",
                    "cautnos",
                    "qué hay",
                    "hay cuantos",
                    "hay cautnos",
                    "activos",
                    "activo",
                    "admin",
                    "administrador",
                    "administradores",
                    "cliente",
                    "clientes",
                ],
            ):
                if has_keywords(
                    check_strings,
                    ["total", "hay", "cuantos", "cautnos", "qué hay", "hay cuantos", "hay cautnos"],
                ):
                    lineas.append(
                        f"- Usuarios totales: {format_number_es(datos.get('total_usuarios', 0))}"
                    )
                    lineas.append(
                        f"- Usuarios activos: {format_number_es(datos.get('usuarios_activos', 0))}"
                    )
                if has_keywords(check_strings, ["admin", "administrador", "administradores"]):
                    lineas.append(
                        f"- Administradores: {format_number_es(datos.get('admin_count', 0))}"
                    )
                if has_keywords(check_strings, ["cliente", "clientes"]) and not has_keywords(
                    check_strings, ["cliente registrado", "clientes registrados"]
                ):
                    lineas.append(f"- Clientes: {format_number_es(datos.get('cliente_count', 0))}")
                # Solo agregamos conductores si NO hay nada de vehículos en la misma parte de pregunta
                if has_keywords(check_strings, ["conductor", "conductores"]) and not hay_vehiculos:
                    lineas.append(
                        f"- Conductores: {format_number_es(datos.get('conductor_count', 0))}"
                    )

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE USUARIOS")
                respuestas.append("\n".join(lineas))

        # --- CLIENTES ---
        if (
            has_keywords(check_strings, ["cliente", "clientes"])
            and "CLIENTES" not in secciones_vistas
        ):
            if has_keywords(
                check_strings,
                ["registrado", "registrados", "total", "hay", "cuantos", "cautnos", "cuántos"],
            ):
                lineas = ["CLIENTES"]
                lineas.append(
                    f"- Clientes registrados: {format_number_es(datos.get('clientes_registrados', 0))}"
                )
                secciones_vistas.add("CLIENTES")
                respuestas.append("\n".join(lineas))

        # --- TOP CLIENTE ---
        if (
            has_keywords(
                check_strings,
                [
                    "cliente",
                    "clientes",
                    "más pedidos",
                    "mas pedidos",
                    "que mas pedidos",
                    "que más pedidos",
                    "top cliente",
                    "cliente top",
                ],
            )
            and "TOP CLIENTE" not in secciones_vistas
        ):
            top_cliente = datos.get("top_cliente")
            if top_cliente:
                lineas = ["CLIENTE CON MÁS PEDIDOS"]
                lineas.append(
                    f"- {top_cliente['nombre']} con {format_number_es(top_cliente['num_pedidos'])} pedidos"
                )
                secciones_vistas.add("TOP CLIENTE")
                respuestas.append("\n".join(lineas))
            else:
                respuestas.append("Aún no hay pedidos registrados para los clientes.")

        # --- PROVEEDORES ---
        if (
            has_keywords(
                check_strings,
                ["proveedor", "proveedores", "provdores", "providores", "provedor", "provedores"],
            )
            and "PROVEEDORES" not in secciones_vistas
        ):
            if has_keywords(
                check_strings,
                [
                    "total",
                    "hay",
                    "cuantos",
                    "cautnos",
                    "cuántos",
                    "que hay",
                    "hay cuantos",
                    "hay cautnos",
                    "activos",
                ],
            ):
                lineas = ["PROVEEDORES"]
                lineas.append(
                    f"- Proveedores registrados: {format_number_es(datos.get('proveedores_count', 0))}"
                )
                secciones_vistas.add("PROVEEDORES")
                respuestas.append("\n".join(lineas))

        # --- MATERIALES / STOCK ---
        if (
            has_keywords(check_strings, ["material", "materiales", "stock"])
            and "ESTADO DEL INVENTARIO" not in secciones_vistas
        ):
            lineas = ["ESTADO DEL INVENTARIO"]

            if has_keywords(
                check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos", "que hay"]
            ):
                lineas.append(
                    f"- Tipos de materiales: {format_number_es(datos.get('total_materiales', 0))}"
                )
            if has_keywords(check_strings, ["total stock", "total de stock"]):
                lineas.append(
                    f"- Unidades totales en stock: {format_number_es(datos.get('total_stock', 0))}"
                )

            if has_keywords(
                check_strings,
                ["poco", "bajo", "alerta", "alertas", "acabando", "terminando", "sin stock"],
            ):
                if datos.get("stock_bajo", 0) > 0:
                    lineas.append(
                        f"- ⚠️ Materiales con stock bajo: {format_number_es(datos.get('stock_bajo', 0))}"
                    )
                else:
                    lineas.append("- ✅ No hay materiales con stock bajo")

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DEL INVENTARIO")
                respuestas.append("\n".join(lineas))

        # --- VEHÍCULOS ---
        if (
            has_keywords(
                check_strings,
                [
                    "vehiculo",
                    "vehiculos",
                    "vehículo",
                    "vehículos",
                    "auto",
                    "autos",
                    "carro",
                    "carros",
                    "camion",
                    "camiones",
                    "conductor",
                    "conductores",
                    "asociado",
                    "asignado",
                ],
            )
            and "ESTADO DE VEHÍCULOS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE VEHÍCULOS"]

            incluir_resumen = has_keywords(
                check_strings,
                [
                    "total",
                    "hay",
                    "cuantos",
                    "cautnos",
                    "cuántos",
                    "vehiculo",
                    "vehiculos",
                    "vehículo",
                    "vehículos",
                    "conductor",
                    "conductores",
                ],
            )
            incluir_asignacion = has_keywords(
                check_strings, ["asociado", "asignado", "cada conductor"]
            )

            if incluir_resumen or incluir_asignacion:
                if incluir_resumen and has_keywords(
                    check_strings,
                    [
                        "vehiculo",
                        "vehiculos",
                        "vehículo",
                        "vehículos",
                        "total",
                        "hay",
                        "cuantos",
                        "cautnos",
                        "cuántos",
                    ],
                ):
                    lineas.append(
                        f"- Vehículos totales: {format_number_es(datos.get('vehiculos_count', 0))}"
                    )
                    if has_keywords(
                        check_strings, ["disponible", "disponibles", "libre", "libres"]
                    ):
                        lineas.append(
                            f"- Vehículos disponibles: {format_number_es(datos.get('vehiculos_disponibles', 0))}"
                        )
                    if has_keywords(check_strings, ["en ruta", "ruta", "ocupados"]):
                        lineas.append(
                            f"- Vehículos en ruta: {format_number_es(datos.get('vehiculos_en_ruta', 0))}"
                        )
                if has_keywords(
                    check_strings,
                    ["conductor", "conductores", "total", "hay", "cuantos", "cautnos", "cuántos"],
                ):
                    lineas.append(
                        f"- Conductores totales: {format_number_es(datos.get('conductor_count', 0))}"
                    )
                if incluir_asignacion:
                    total_asignados = datos.get("total_conductores_con_vehiculo", 0)
                    lineas.append(
                        f"- Conductores con vehículo asignado: {format_number_es(total_asignados)}"
                    )

                    if total_asignados > 0:
                        lineas.append("\nCONDUCTORES ASIGNADOS")
                        lista = datos.get("vehiculos_por_conductor_lista", [])
                        for _idx, item in enumerate(lista, 1):
                            lineas.append(
                                f"{item['nombre']} (Vehículo: {item['marca']} {item['modelo']} | Placa: {item['placa']})"
                            )

                    total_conductores = datos.get("conductor_count", 0)
                    if total_conductores > total_asignados:
                        lineas.append("\nOBSERVACIONES")
                        lineas.append(
                            f"- Existen {format_number_es(total_conductores - total_asignados)} conductores sin vehículo asignado"
                        )

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE VEHÍCULOS")
                respuestas.append("\n".join(lineas))

        # --- PEDIDOS ---
        if (
            has_keywords(check_strings, ["pedido", "pedidos"])
            and "ESTADO DE PEDIDOS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE PEDIDOS"]

            if has_keywords(check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos"]):
                lineas.append(
                    f"- Pedidos totales: {format_number_es(datos.get('pedidos_totales', 0))}"
                )
            if has_keywords(check_strings, ["pendiente", "pendientes"]):
                lineas.append(
                    f"- Pendientes: {format_number_es(datos.get('pedidos_pendientes', 0))}"
                )
            if has_keywords(check_strings, ["aprobado", "aprobados"]):
                lineas.append(f"- Aprobados: {format_number_es(datos.get('pedidos_aprobados', 0))}")
            if has_keywords(check_strings, ["en camino", "camino"]):
                lineas.append(f"- En camino: {format_number_es(datos.get('pedidos_en_camino', 0))}")
            if has_keywords(check_strings, ["entregado", "entregados"]):
                lineas.append(
                    f"- Entregados: {format_number_es(datos.get('pedidos_entregados', 0))}"
                )
            if has_keywords(check_strings, ["cancelado", "cancelados"]):
                lineas.append(
                    f"- Cancelados: {format_number_es(datos.get('pedidos_cancelados', 0))}"
                )

            if has_keywords(check_strings, ["ventas", "total vendido", "ventas totales"]):
                lineas.append("\nVENTAS")
                lineas.append(
                    f"- Total de ventas: {format_number_es(datos.get('total_ventas', 0))}"
                )

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE PEDIDOS")
                respuestas.append("\n".join(lineas))

        # --- COMPRAS ---
        if (
            has_keywords(check_strings, ["compra", "compras"])
            and "ESTADO DE COMPRAS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE COMPRAS"]

            if has_keywords(check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos"]):
                lineas.append(
                    f"- Compras totales: {format_number_es(datos.get('compras_totales', 0))}"
                )
            if has_keywords(check_strings, ["pendiente", "pendientes"]):
                lineas.append(
                    f"- Pendientes: {format_number_es(datos.get('compras_pendientes', 0))}"
                )
            if has_keywords(check_strings, ["recibida", "recibidas"]):
                lineas.append(f"- Recibidas: {format_number_es(datos.get('compras_recibidas', 0))}")

            if has_keywords(check_strings, ["total compras", "total de compras"]):
                lineas.append("\nMONTOS")
                lineas.append(
                    f"- Total de compras: {format_number_es(datos.get('total_compras', 0))}"
                )

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE COMPRAS")
                respuestas.append("\n".join(lineas))

        # --- FACTURAS ---
        if (
            has_keywords(check_strings, ["factura", "facturas"])
            and "ESTADO DE FACTURAS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE FACTURAS"]

            if has_keywords(check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos"]):
                lineas.append(
                    f"- Facturas totales: {format_number_es(datos.get('facturas_totales', 0))}"
                )
            if has_keywords(check_strings, ["pendiente", "pendientes"]):
                lineas.append(
                    f"- Pendientes: {format_number_es(datos.get('facturas_pendientes', 0))}"
                )
            if has_keywords(check_strings, ["pagada", "pagadas"]):
                lineas.append(f"- Pagadas: {format_number_es(datos.get('facturas_pagadas', 0))}")

            if has_keywords(check_strings, ["total facturado", "facturado total"]):
                lineas.append("\nMONTOS")
                lineas.append(
                    f"- Total facturado: {format_number_es(datos.get('total_facturado', 0))}"
                )

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE FACTURAS")
                respuestas.append("\n".join(lineas))

        # --- PAGOS ---
        if (
            has_keywords(check_strings, ["pago", "pagos"])
            and "ESTADO DE PAGOS" not in secciones_vistas
        ):
            lineas = ["ESTADO DE PAGOS"]

            if has_keywords(check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos"]):
                lineas.append(
                    f"- Pagos registrados: {format_number_es(datos.get('pagos_totales', 0))}"
                )
            if has_keywords(check_strings, ["total pagado", "pagado total"]):
                lineas.append(f"- Total pagado: {format_number_es(datos.get('total_pagado', 0))}")

            if len(lineas) > 1:
                secciones_vistas.add("ESTADO DE PAGOS")
                respuestas.append("\n".join(lineas))

    # --- VISTA DE CONDUCTOR: solo sus propios datos ---
    if (
        rol_usuario == "conductor"
        and has_keywords(
            check_strings,
            [
                "entrega",
                "entregas",
                "mis entregas",
                "vehiculo",
                "vehículo",
                "mi vehiculo",
                "mi vehículo",
            ],
        )
        and "MI PANEL CONDUCTOR" not in secciones_vistas
    ):
        lineas = ["MI PANEL"]
        if has_keywords(check_strings, ["pendiente", "pendientes"]):
            lineas.append(
                f"- Entregas pendientes: {format_number_es(datos.get('mis_entregas_pendientes', 0))}"
            )
        if has_keywords(
            check_strings, ["completada", "completadas", "realizada", "realizadas", "historial"]
        ):
            lineas.append(
                f"- Entregas completadas: {format_number_es(datos.get('mis_entregas_completadas', 0))}"
            )
        if has_keywords(check_strings, ["vehiculo", "vehículo", "mi vehiculo", "mi vehículo"]):
            lineas.append(
                f"- Vehículo asignado: {datos.get('mi_vehiculo', 'Sin vehículo asignado')}"
            )
        if len(lineas) > 1:
            secciones_vistas.add("MI PANEL CONDUCTOR")
            respuestas.append("\n".join(lineas))

    # --- VISTA DE CLIENTE: solo sus propios pedidos/facturas ---
    if (
        rol_usuario == "cliente"
        and has_keywords(
            check_strings,
            ["pedido", "pedidos", "mis pedidos", "factura", "facturas", "mis facturas"],
        )
        and "MI PANEL CLIENTE" not in secciones_vistas
    ):
        lineas = ["MI PANEL"]
        if has_keywords(check_strings, ["pedido", "pedidos"]):
            if has_keywords(check_strings, ["total", "hay", "cuantos", "cautnos", "cuántos"]):
                lineas.append(
                    f"- Mis pedidos totales: {format_number_es(datos.get('mis_pedidos_totales', 0))}"
                )
            if has_keywords(check_strings, ["pendiente", "pendientes"]):
                lineas.append(
                    f"- Mis pedidos pendientes: {format_number_es(datos.get('mis_pedidos_pendientes', 0))}"
                )
            if has_keywords(check_strings, ["entregado", "entregados"]):
                lineas.append(
                    f"- Mis pedidos entregados: {format_number_es(datos.get('mis_pedidos_entregados', 0))}"
                )
        if has_keywords(check_strings, ["factura", "facturas"]):
            if has_keywords(check_strings, ["pendiente", "pendientes"]):
                lineas.append(
                    f"- Mis facturas pendientes: {format_number_es(datos.get('mis_facturas_pendientes', 0))}"
                )
            if has_keywords(check_strings, ["pagada", "pagadas"]):
                lineas.append(
                    f"- Mis facturas pagadas: {format_number_es(datos.get('mis_facturas_pagadas', 0))}"
                )
        if len(lineas) > 1:
            secciones_vistas.add("MI PANEL CLIENTE")
            respuestas.append("\n".join(lineas))

    return respuestas


def verificar_pregunta_especifica(mensaje, usuario, historial, datos):
    """Verifica si la pregunta es específica y devuelve la respuesta (incluye múltiples partes)"""
    mensaje_lower = mensaje.lower()
    mensaje_normalizado = normalizar_texto(mensaje)
    es_primera_interaccion = len(historial or []) == 0
    respuestas = []
    secciones_vistas = set()

    # Obtener rol del usuario
    rol_usuario = getattr(usuario, "rol", None) if usuario and usuario.is_authenticated else None

    # Construir saludo (solo primer nombre, coincidencia por palabra completa)
    primer_nombre = _primer_nombre_usuario(usuario)
    saludo = ""
    es_saludo = _contiene_palabra_completa(
        mensaje_normalizado,
        [
            "hola",
            "buenos dias",
            "buenas tardes",
            "buenas noches",
            "que tal",
            "como estas",
            "buen dia",
            "hey",
            "holi",
            "holis",
        ],
    )
    if es_primera_interaccion or es_saludo:
        saludo = f"¡Hola {primer_nombre}!" if primer_nombre else "¡Hola!"

    # 1. Preprocesar: separar "y" que está pegado a palabras (ej: "conductory" → "conductor y")
    # Primero, manejar el caso específico "conductory"
    mensaje_procesado = re.sub(r"conductory", r"conductor y", mensaje_lower, flags=re.IGNORECASE)
    # Ahora, reemplazamos separadores claros
    mensaje_procesado = re.sub(r"\s+y que\s+", " | ", mensaje_procesado, flags=re.IGNORECASE)
    mensaje_procesado = re.sub(r"\s+y qué\s+", " | ", mensaje_procesado, flags=re.IGNORECASE)
    # NO reemplazamos solo "que" o "qué" para evitar romper preguntas como "cuantos proveedores hay"
    # Luego, reemplazamos " y " por " | " para separar las preguntas
    mensaje_procesado = re.sub(r"\s+y\s+", " | ", mensaje_procesado, flags=re.IGNORECASE)

    # 3. Separar la pregunta en partes usando el separador " | " que creamos
    partes = mensaje_procesado.split(" | ")
    # Limpiar partes vacías o muy cortas
    partes = [p.strip() for p in partes if p.strip() and len(p.strip()) > 2]

    # 3. Procesar cada parte
    for parte in partes:
        parte_respuestas = procesar_parte_pregunta(
            parte, datos, secciones_vistas, usuario=usuario, rol_usuario=rol_usuario
        )
        respuestas.extend(parte_respuestas)

    # 4. Si no se procesaron partes, intentar con la pregunta ORIGINAL (no normalizada, para que procesar_parte_pregunta use both)
    if not respuestas:
        respuestas.extend(
            procesar_parte_pregunta(
                mensaje, datos, secciones_vistas, usuario=usuario, rol_usuario=rol_usuario
            )
        )

    # 5. Resumen general si aún no hay respuestas
    if not respuestas and any(
        k in mensaje_normalizado
        for k in ["resumen", "sistema", "que hay", "qué hay", "que tiene", "qué tiene"]
    ):
        if "RESUMEN DEL SISTEMA" not in secciones_vistas:
            secciones_vistas.add("RESUMEN DEL SISTEMA")
            if rol_usuario == "conductor":
                respuestas.append(f"""RESUMEN DE TU PANEL
- Entregas pendientes: {format_number_es(datos.get("mis_entregas_pendientes", 0))}
- Entregas completadas: {format_number_es(datos.get("mis_entregas_completadas", 0))}
- Vehículo asignado: {datos.get("mi_vehiculo", "Sin vehículo asignado")}""")
            elif rol_usuario == "cliente":
                respuestas.append(f"""RESUMEN DE TU CUENTA
- Mis pedidos totales: {format_number_es(datos.get("mis_pedidos_totales", 0))}
- Pedidos pendientes: {format_number_es(datos.get("mis_pedidos_pendientes", 0))}
- Facturas pendientes: {format_number_es(datos.get("mis_facturas_pendientes", 0))}""")
            else:
                respuestas.append(f"""RESUMEN DEL SISTEMA
- Usuarios: {format_number_es(datos.get("total_usuarios", 0))} totales, {format_number_es(datos.get("usuarios_activos", 0))} activos
- Clientes: {format_number_es(datos.get("clientes_registrados", 0))} registrados
- Proveedores: {format_number_es(datos.get("proveedores_count", 0))}
- Materiales: {format_number_es(datos.get("total_materiales", 0))} tipos
- Vehículos: {format_number_es(datos.get("vehiculos_count", 0))} total
- Pedidos: {format_number_es(datos.get("pedidos_totales", 0))} totales""")

    if respuestas:
        # Eliminar duplicados (mantener orden)
        respuestas_unicas = []
        visto = set()
        for r in respuestas:
            if r not in visto:
                visto.add(r)
                respuestas_unicas.append(r)
        if saludo:
            return f"{saludo}\n\n" + "\n\n".join(respuestas_unicas)
        return "\n\n".join(respuestas_unicas)

    return None


def obtener_respuesta_inteligente(mensaje, usuario=None, historial=None, datos=None):
    if historial is None:
        historial = []

    if datos is None:
        datos = obtener_contexto_datos(usuario=usuario)

    es_primera_interaccion = len(historial or []) == 0
    mensaje_lower = mensaje.lower()
    es_saludo = any(
        palabra in mensaje_lower
        for palabra in [
            "hola",
            "buenos días",
            "buenas tardes",
            "buenas noches",
            "qué tal",
            "cómo estás",
            "como estas",
            "buen día",
            "hey",
            "holi",
            "holis",
        ]
    )
    es_saludo = _es_saludo_puro(mensaje)

    primer_nombre = _primer_nombre_usuario(usuario)
    cuenta_nueva = _es_cuenta_recien_creada(usuario)

    saludo = ""
    if es_primera_interaccion or es_saludo:
        saludo = f"¡Hola {primer_nombre}!" if primer_nombre else "¡Hola!"

    if es_saludo:
        if cuenta_nueva:
            return (
                f"{saludo} Veo que tu cuenta es nueva. ¿Qué te gustaría aprender primero para manejar el sistema?"
            ).strip()
        return f"{saludo} ¿En qué te ayudo hoy?".strip()

    if any(
        palabra in mensaje_lower
        for palabra in [
            "ayuda",
            "ayúdame",
            "ayudame",
            "que puedes hacer",
            "qué puedes hacer",
            "que haces",
            "qué haces",
            "que sabes",
            "qué sabes",
            "puedes hacer",
            "que puedo hacer",
        ]
    ):
        respuesta_ayuda = """AYUDA

¿QUÉ PUEDO HACER?

- Hora y fecha: Preguntar la hora actual, incluyendo en otros países y zonas horarias
- Cálculos matemáticos: Realizar operaciones aritméticas básicas
- Información del sistema:
  - Usuarios, clientes y proveedores
  - Materiales y estado del inventario
  - Vehículos y asignaciones a conductores
  - Pedidos, compras, facturas y pagos

Puedes preguntar sobre cualquier aspecto del sistema o hacer preguntas generales!"""
        return f"{saludo}\n\n{respuesta_ayuda}".strip()

    respuestas_por_defecto = [
        "No he podido resolver esa consulta con el motor principal en este momento. Si quieres, reformula la pregunta o prueba preguntarme algo específico del sistema como '¿cuántos pedidos hay?'",
        "Estoy aquí para ayudarte. Prueba preguntarme sobre la hora, el inventario, los pedidos, los proveedores o los vehículos!",
    ]

    return f"{saludo} {random.choice(respuestas_por_defecto)}".strip()


def preguntar_ia(mensaje, usuario=None, historial=None, session_id=None):
    start_time = time.time()

    conversation = get_conversation(usuario, session_id)
    add_message_to_conversation(conversation, "user", mensaje)

    # Obtener historial real de la BD
    historial_db = [
        {"role": m.role, "content": m.content}
        for m in conversation.messages.order_by("timestamp")[:20]
    ]

    # Expandir mensaje contextual
    mensaje = expandir_mensaje_contextual(mensaje, historial_db)

    datos = obtener_contexto_datos(usuario=usuario)
    nombre_usuario = _primer_nombre_usuario(usuario)
    perfil_auditoria = _obtener_perfil_auditoria(usuario)
    if isinstance(datos, dict):
        datos["cuenta_nueva"] = perfil_auditoria.get("es_cuenta_reciente", False)
        datos["cuenta_dias_antiguedad"] = perfil_auditoria.get("dias_antiguedad")
        datos["cuenta_origen_auditoria"] = perfil_auditoria.get("origen_fecha")
        datos["cuenta_total_acciones"] = perfil_auditoria.get("total_acciones", 0)

    try:
        # 1. Saludo puro (corto, primer nombre y detección de cuenta nueva por Auditoría)
        respuesta_saludo = _responder_saludo_puro(mensaje, usuario, perfil_auditoria)
        if respuesta_saludo:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_saludo,
                prompt_used="Greeting-Audit",
                model_used="Rule-Based",
                response_time=time.time() - start_time,
            )
            return respuesta_saludo, bot_message.id if bot_message else None

        # 2. Guías prácticas por rol y estado/antigüedad de cuenta desde Auditoría
        respuesta_guia = _responder_guia_o_cuenta(mensaje, usuario, perfil_auditoria)
        if respuesta_guia:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_guia,
                prompt_used="Onboarding-Audit-Guide",
                model_used="Rule-Based",
                response_time=time.time() - start_time,
            )
            return respuesta_guia, bot_message.id if bot_message else None

        # 3. Hora y fecha actual (solo con coincidencia exacta de palabra, nunca "ahora")
        respuesta_hora = responder_hora(mensaje)
        if respuesta_hora:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_hora,
                prompt_used="Time-Service",
                model_used="Rule-Based",
                response_time=time.time() - start_time,
            )
            return respuesta_hora, bot_message.id if bot_message else None

        # 4. Base de conocimiento aprendida
        kb_entry = check_knowledge_base(mensaje)
        if kb_entry:
            respuesta = kb_entry.best_response
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta,
                prompt_used="Knowledge Base",
                model_used="Knowledge Base",
                response_time=time.time() - start_time,
            )
            return respuesta, bot_message.id if bot_message else None

        respuesta_orm = consultar_datos(mensaje, usuario)
        if respuesta_orm:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_orm,
                prompt_used="ORM-Query",
                model_used="Django ORM",
                response_time=time.time() - start_time,
            )
            return respuesta_orm, bot_message.id if bot_message else None

        respuesta_proyecto = responder_conocimiento_proyecto(mensaje, usuario=usuario, datos=datos)
        if respuesta_proyecto:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_proyecto,
                prompt_used="Project-Knowledge",
                model_used="Constru-Trans KB",
                response_time=time.time() - start_time,
            )
            return respuesta_proyecto, bot_message.id if bot_message else None

        respuesta_especifica = verificar_pregunta_especifica(mensaje, usuario, historial, datos)
        if respuesta_especifica:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_especifica,
                prompt_used="Rule-Based",
                model_used="Rule-Based",
                response_time=time.time() - start_time,
            )
            return respuesta_especifica, bot_message.id if bot_message else None

        contexto_web = buscar_web_si_aplica(mensaje)

        # Intentar LLM directamente
        respuesta_llm = preguntar_llm(
            mensaje,
            datos,
            nombre_usuario,
            historial_db,
            contexto_web=contexto_web,
        )
        if respuesta_llm:
            bot_message = add_message_to_conversation(
                conversation,
                "assistant",
                respuesta_llm,
                prompt_used=f"{LLM_PROVIDER} Chat",
                model_used=f"{LLM_PROVIDER}:{LLM_MODEL}",
                response_time=time.time() - start_time,
            )

            return respuesta_llm, bot_message.id if bot_message else None

        # Fallback
        respuesta_default = obtener_respuesta_inteligente(mensaje, usuario, historial, datos)
        bot_message = add_message_to_conversation(
            conversation,
            "assistant",
            respuesta_default,
            prompt_used="Default",
            model_used="Default",
            response_time=time.time() - start_time,
        )
        return respuesta_default, bot_message.id if bot_message else None
    except Exception:
        logger.exception("Fallo general en preguntar_ia")
        respuesta_error = "Ha ocurrido un problema procesando tu solicitud. Inténtalo de nuevo."
        bot_message = add_message_to_conversation(
            conversation,
            "assistant",
            respuesta_error,
            prompt_used="Error Fallback",
            model_used="Default",
            response_time=time.time() - start_time,
        )
        return respuesta_error, bot_message.id if bot_message else None


def save_feedback(message_id, feedback, comment=None, user=None):
    """Guarda el feedback y actualiza la base de conocimiento"""
    try:
        message = ConversationMessage.objects.get(id=message_id)

        UserFeedback.objects.create(
            message=message, user=user, feedback=feedback, comment=comment
        )

        user_message = (
            message.conversation.messages.filter(role="user", timestamp__lte=message.timestamp)
            .order_by("-timestamp")
            .first()
        )
        if user_message:
            update_knowledge_base(user_message.content, message.content, feedback)

        for template in AIPromptTemplate.objects.filter(is_active=True):
            template.update_success_rate()

        return True
    except Exception:
        logger.exception("Error en save_feedback")
        return False


def auto_optimize_prompts():
    """Auto-optimiza prompts basado en feedback"""
    try:
        low_performing = AIPromptTemplate.objects.filter(
            is_active=True, success_rate__lt=50, usage_count__gt=5
        )

        for template in low_performing:
            template.is_active = False
            template.save()

        return True
    except Exception:
        logger.exception("Error en auto_optimize_prompts")
        return False
