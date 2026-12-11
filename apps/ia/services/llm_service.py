import logging
import os
import re

logger = logging.getLogger(__name__)

try:
    from httpx import Client
    from openai import OpenAI

    LLM_PROVIDER = os.getenv("LLM_PROVIDER", "openai").lower()
    if LLM_PROVIDER == "ollama":
        LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434/v1")
        LLM_API_KEY = os.getenv("LLM_API_KEY", "ollama")
        LLM_MODEL = os.getenv("LLM_MODEL", "llama3.2")
    else:
        LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1")
        LLM_API_KEY = os.getenv("LLM_API_KEY", "")
        LLM_MODEL = os.getenv("LLM_MODEL", "gpt-4o-mini")

    http_client = Client(timeout=5.0)
    client = (
        OpenAI(base_url=LLM_BASE_URL, api_key=LLM_API_KEY, http_client=http_client)
        if LLM_API_KEY
        else None
    )
except ImportError:
    LLM_PROVIDER = "none"
    LLM_BASE_URL = ""
    LLM_API_KEY = ""
    LLM_MODEL = ""
    client = None

try:
    from . import tools_registry
except Exception:  # Las herramientas son opcionales y no deben romper el chat.
    tools_registry = None


def verificar_conexion_llm():
    if client is None:
        return False
    try:
        client.models.list()
        return True
    except Exception:
        logger.warning(
            "No se pudo conectar al proveedor LLM %s (%s).",
            LLM_PROVIDER,
            LLM_BASE_URL,
        )
        return False


def construir_prompt_sistema(contexto, nombre_usuario, contexto_web=""):
    contexto_texto = "\n".join(f"- {k}: {v}" for k, v in contexto.items() if k != "generated_at")
    web_texto = f"\nInformación web actualizada:\n{contexto_web}" if contexto_web else ""
    return f"""Eres el asistente virtual oficial de Constru-Trans.

Puedes responder dos tipos de preguntas:
1. Preguntas del sistema Constru-Trans (inventario, pedidos, compras, pagos, transporte, clientes, reportes).
2. Preguntas generales, triviales, educativas, conversacionales o cotidianas, aunque no tengan que ver con el sistema.

Reglas:
- Responde siempre en español, de forma corta, clara y directa (evita párrafos largos innecesarios).
- Usa siempre solo el primer nombre del usuario (nunca el nombre completo con apellidos).
- Si `cuenta_nueva` es True y el usuario saluda o pide orientación, dale una bienvenida breve y pregúntale qué quiere aprender primero para manejar el sistema.
- Si la pregunta usa datos del sistema, utiliza el contexto disponible.
- Si la pregunta NO usa datos del sistema, responde como un asistente general útil y natural.
- Para historia, política, fechas, personas o eventos concretos, no completes los datos por intuición: si no tienes una fuente o contexto verificable, dilo claramente.
- No inventes guerras, presidentes, fechas, lugares ni nombres. Es preferible reconocer incertidumbre que dar una respuesta falsa.
- Si recibes información web, úsala como fuente principal y menciona cuando no sea concluyente.
- Si el usuario hace una continuación corta como "y en Bogotá", entiende que se refiere al tema anterior.
- No inventes datos internos del sistema.
- Para números grandes, usa punto como separador de miles y coma para decimales.
- Si algo no está claro, pide precisión sin responder de forma genérica vacía.
- No inventes datos internos; si no aparecen en el contexto, dilo claramente.
- Puedes responder preguntas generales de ciencia, historia, cultura, tecnología, traducción y redacción.

Usuario actual: {nombre_usuario or "No identificado"}

Datos actuales del sistema:
{contexto_texto}
{web_texto}
""".strip()


def _contiene_palabra(texto, palabras):
    return any(re.search(rf"\b{re.escape(p)}\b", texto) for p in palabras)


def responder_fallback(mensaje, contexto, nombre_usuario):
    mensaje_lower = (mensaje or "").lower().strip()

    # Primero intentar conocimiento funcional completo del proyecto Constru-Trans
    try:
        from .project_knowledge_service import responder_conocimiento_proyecto

        resp_proyecto = responder_conocimiento_proyecto(mensaje, datos=contexto)
        if resp_proyecto:
            return resp_proyecto
    except Exception:
        logger.debug("Fallback project_knowledge_service no disponible", exc_info=True)

    # Saludos por palabra completa (evita falsos positivos como "hi" en "vehiculo" o "historia")
    if len(mensaje_lower.split()) <= 5 and _contiene_palabra(
        mensaje_lower,
        [
            "hola",
            "buenas",
            "buenos dias",
            "buenos días",
            "buenas tardes",
            "buenas noches",
            "saludos",
            "hi",
            "hello",
            "hey",
            "como estas",
            "cómo estás",
            "que tal",
            "qué tal",
        ],
    ):
        primer_nombre = (nombre_usuario or "").strip().split()[0] if nombre_usuario else ""
        saludo = f"¡Hola {primer_nombre}!" if primer_nombre else "¡Hola!"
        if isinstance(contexto, dict) and contexto.get("cuenta_nueva"):
            return (
                f"{saludo} Veo que tu cuenta es nueva. ¿Qué te gustaría aprender primero para manejar Constru-Trans? "
                "(por ejemplo: pedidos, materiales o entregas)"
            )
        return f"{saludo} ¿En qué te ayudo hoy?"

    # Preguntas sobre usuarios (por palabra completa para evitar falsos positivos como "rol" en "control")
    if _contiene_palabra(
        mensaje_lower,
        ["usuario", "usuarios", "conductor", "conductores", "cliente", "clientes", "admin", "administrador", "rol", "roles"],
    ):
        total = contexto.get("total_usuarios", 0)
        activos = contexto.get("usuarios_activos", 0)
        clientes = contexto.get("cliente_count", 0)
        conductores = contexto.get("conductor_count", 0)
        admins = contexto.get("admin_count", 0)
        return f"Usuarios del sistema: {total} totales ({activos} activos) — {clientes} clientes, {conductores} conductores y {admins} administradores."

    # Preguntas sobre pedidos
    if _contiene_palabra(mensaje_lower, ["pedido", "pedidos", "orden", "ordenes", "órdenes", "venta", "ventas"]):
        totales = contexto.get("pedidos_totales", 0)
        pendientes = contexto.get("pedidos_pendientes", 0)
        en_camino = contexto.get("pedidos_en_camino", 0)
        entregados = contexto.get("pedidos_entregados", 0)
        cancelados = contexto.get("pedidos_cancelados", 0)
        total_ventas = contexto.get("total_ventas", 0)
        top = contexto.get("top_cliente")

        resp = f"Pedidos: {totales} totales ({pendientes} pendientes, {en_camino} en ruta, {entregados} entregados, {cancelados} cancelados). Ventas: ${total_ventas:,.0f} COP."
        if top:
            resp += f"\nCliente principal: {top.get('nombre')} ({top.get('num_pedidos')} pedidos)."
        return resp

    # Preguntas sobre inventario o materiales
    if _contiene_palabra(
        mensaje_lower,
        ["inventario", "material", "materiales", "stock", "cemento", "arena", "ladrillo"],
    ):
        materiales = contexto.get("total_materiales", 0)
        stock_total = contexto.get("total_stock", 0)
        stock_bajo = contexto.get("stock_bajo", 0)
        return f"Inventario: {materiales} materiales registrados, {stock_total} unidades totales y {stock_bajo} con stock bajo."

    # Preguntas sobre compras o proveedores
    if _contiene_palabra(mensaje_lower, ["compra", "compras", "proveedor", "proveedores", "adquisicion", "adquisición"]):
        compras = contexto.get("compras_totales", 0)
        pendientes = contexto.get("compras_pendientes", 0)
        recibidas = contexto.get("compras_recibidas", 0)
        proveedores = contexto.get("proveedores_count", 0)
        total_compras = contexto.get("total_compras", 0)
        return f"Compras y proveedores: {proveedores} proveedores, {compras} compras ({pendientes} pendientes, {recibidas} recibidas). Total: ${total_compras:,.0f} COP."

    # Preguntas sobre vehículos o entregas/transporte
    if _contiene_palabra(
        mensaje_lower,
        ["vehiculo", "vehículo", "vehiculos", "vehículos", "transporte", "camion", "camión", "placa", "ruta", "rutas", "entrega", "entregas"],
    ):
        count = contexto.get("vehiculos_count", 0)
        disponibles = contexto.get("vehiculos_disponibles", 0)
        en_ruta = contexto.get("vehiculos_en_ruta", 0)
        asignados = contexto.get("total_conductores_con_vehiculo", 0)
        return f"Flota y entregas: {count} vehículos ({disponibles} disponibles, {en_ruta} en ruta) y {asignados} conductores asignados."

    # Ayuda o comandos
    if _contiene_palabra(mensaje_lower, ["ayuda", "ayudame", "ayúdame", "opciones", "guia", "guía", "que haces", "qué haces"]):
        return (
            "Puedo ayudarte con:\n"
            "- Datos en tiempo real: pedidos, pagos, inventario, entregas y vehículos.\n"
            "- Guías paso a paso: crear pedidos, subir comprobantes, reportar novedades o backups.\n"
            "- Estado y auditoría de tu cuenta.\n"
            "¿Qué necesitas consultar?"
        )

    return "No entendí bien tu consulta. Prueba preguntarme por pedidos, materiales, entregas, pagos, guía rápida o la hora actual."


def preguntar_llm(mensaje, contexto, nombre_usuario, historial, contexto_web=""):
    if client is None:
        logger.error("Cliente LLM no está disponible: falta LLM_API_KEY")
        return responder_fallback(mensaje, contexto, nombre_usuario)

    system_prompt = construir_prompt_sistema(contexto, nombre_usuario, contexto_web)

    messages = [{"role": "system", "content": system_prompt}]

    for msg in (historial or [])[-12:]:
        role = "user" if msg.get("role") == "user" or msg.get("sender") == "user" else "assistant"
        text = (msg.get("content") or msg.get("text") or "").strip()
        if text:
            messages.append({"role": role, "content": text[:1200]})

    messages.append({"role": "user", "content": mensaje[:3000]})

    tools = (
        tools_registry._tools_definiciones()
        if tools_registry and tools_registry.hay_tools()
        else None
    )
    for _ in range((tools_registry.MAX_TOOL_ROUNDS if tools_registry else 1) + 1):
        try:
            kwargs = {"model": LLM_MODEL, "messages": messages, "temperature": 0.3}
            if tools:
                kwargs["tools"] = tools
            response = client.chat.completions.create(**kwargs)
            message = response.choices[0].message
            tool_calls = getattr(message, "tool_calls", None)
            if tools and tool_calls:
                messages.append(message)
                for tool_call in tool_calls:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call.id,
                            "content": tools_registry.ejecutar_tool(
                                tool_call.function.name, tool_call.function.arguments
                            ),
                        }
                    )
                continue
            return (message.content or "").strip() or None
        except Exception:
            logger.warning("API del LLM desconectada o inaccesible. Activando fallback local.")
            break
    return responder_fallback(mensaje, contexto, nombre_usuario)
