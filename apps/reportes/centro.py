from dataclasses import dataclass, replace
from datetime import timedelta

from django import forms
from django.db.models import Avg, Count, F, Q, Sum
from django.db.models.functions import Coalesce
from django.http import Http404
from django.utils import timezone

from apps.auditoria.models import Historial
from apps.catalogo.models import MaterialConstruccion
from apps.catalogo.models.movimientos import MovimientoInventario
from apps.catalogo.services.kardex import STOCK_CRITICO_PORCENTAJE
from apps.compras.models import Compra, DetalleCompra, Proveedor
from apps.logistica.models import ConductorVehiculo, Entrega
from apps.pagos.models import Factura, Pago, PagoFactura
from apps.pedidos.models import DetallePedido, Pedido
from apps.usuarios.models import Conductor, Usuario

AREAS = {
    "comercial": "Comerciales",
    "logistica": "Pedidos y logística",
    "inventario": "Inventario",
    "compras": "Compras y proveedores",
    "finanzas": "Financieros y pagos",
    "auditoria": "Gestión y auditoría",
}

PERIODOS = [
    ("", "Historial completo"), ("hoy", "Hoy"), ("7", "Últimos 7 días"),
    ("30", "Últimos 30 días"), ("mes", "Este mes"), ("anterior", "Mes anterior"),
    ("anio", "Este año"), ("rango", "Rango personalizado"),
]
ESTADOS_PEDIDO = {
    "pendiente": ("Pendientes", Q(estado=Pedido.PENDIENTE)),
    "autorizado_despacho": ("Autorizados para despacho", Q(estado__in=[
        Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO,
    ])),
    "en_ruta": ("En ruta", Q(estado=Pedido.EN_RUTA)),
    "entregado": ("Entregados", Q(estado=Pedido.ENTREGADO)),
    "cancelado": ("Cancelados", Q(estado=Pedido.CANCELADO)),
}
SUBESTADOS = {
    "revision": ("Pendientes de revisión", Q(estado=Pedido.PENDIENTE, pago__estado=Pago.PENDIENTE)),
    "correccion": ("Pendientes de corrección de pago", Q(estado=Pedido.PENDIENTE, pago__estado=Pago.RECHAZADO)),
}
CLIENTE = ("Cliente", {"cliente__usuario__nombres__icontains": None,
                       "cliente__usuario__apellidos__icontains": None,
                       "cliente__nombre_empresa__icontains": None})
MATERIAL = ("Material", {"material__nombre__icontains": None})
PROVEEDOR = ("Proveedor", {"proveedor__nombre_empresa__icontains": None})


@dataclass(frozen=True)
class Reporte:
    area: str
    titulo: str
    descripcion: str
    modelo: type
    fecha: str
    columnas: tuple
    filtros: dict
    grupos: tuple = ()


REPORTES = {
    "facturacion": Reporte("comercial", "Historial de ventas facturadas",
        "Facturas emitidas, valor vendido y clientes atendidos.", Factura, "fecha_emision",
        (("numero", "Factura"), ("pedido_id", "Pedido"), ("cliente__usuario__nombres", "Nombre"),
         ("cliente__usuario__apellidos", "Apellido"), ("fecha_emision", "Emisión"),
         ("total", "Total COP"), ("estado", "Estado")),
        {"cliente": CLIENTE, "estado": ("Estado", Factura.Estado.choices),
         "material": ("Material", {"pedido__detalles__material__nombre__icontains": None}),
         "metodo": ("Método de pago", list(dict(Pago.METODOS + list(PagoFactura.Metodo.choices)).items()))},
        (("cliente", "Ventas por cliente"), ("periodo", "Ventas por mes"), ("metodo", "Ventas por método"))),
    "vendidos": Reporte("comercial", "Materiales vendidos",
        "Cantidades de pedidos con factura vigente.", DetallePedido, "pedido__factura__fecha_emision",
        (("material__nombre", "Material"), ("cantidad", "Cantidad"), ("subtotal", "Subtotal COP")),
        {"material": MATERIAL}, (("material", "Materiales más vendidos"),)),
    "ordenes": Reporte("logistica", "Pedidos por estado",
        "Distribución por fecha de registro. Los subestados pertenecen a pendientes.", Pedido, "registro",
        (("pk", "Pedido"), ("registro", "Registro"), ("cliente__usuario__nombres", "Nombre"),
         ("cliente__usuario__apellidos", "Apellido"), ("estado", "Estado")),
        {"cliente": CLIENTE, "estado": ("Estado", [(k, v[0]) for k, v in (ESTADOS_PEDIDO | SUBESTADOS).items()]),
         "conductor": ("Conductor", None), "vehiculo": ("Placa", None),
         "tipo": ("Tipo de entrega", [("principal", "Principal"), ("complementaria", "Complementaria")])}),
    "entregas": Reporte("logistica", "Pedidos por conductor",
        "Asignaciones principales y complementarias por fecha de registro del pedido.", Entrega, "registro",
        (("pedido_id", "Pedido"), ("conductor__usuario__nombres", "Nombre"),
         ("conductor__usuario__apellidos", "Apellido"), ("conductor_usuario__username", "Cuenta asignada"),
         ("vehiculo__placa", "Placa"), ("es_complementaria", "Complementaria"),
         ("fecha_salida", "Salida"), ("fecha_entrega", "Entrega"), ("estado", "Estado")),
        {"estado": ("Estado", Entrega.ESTADOS), "conductor": ("Conductor", None),
         "vehiculo": ("Placa", None), "tipo": ("Tipo de entrega", [
             ("principal", "Principal"), ("complementaria", "Complementaria")])},
        (("conductor", "Resumen por conductor"),)),
    "existencias": Reporte("inventario", "Existencias actuales",
        "Inventario vigente. El valor estimado usa el precio de referencia.", MaterialConstruccion, "",
        (("nombre", "Material"), ("unidad_medida__abreviatura", "Unidad"), ("actual", "Existencias"),
         ("minimo", "Stock mínimo"), ("precio_referencia", "Precio de referencia COP")),
        {"material": ("Material", {"nombre__icontains": None}),
         "estado": ("Existencias", [("disponible", "Disponible"), ("bajo", "Bajo"), ("critico", "Crítico"),
                                    ("agotado", "Agotado")])},
        (("unidad", "Existencias por unidad de medida"),)),
    "movimientos": Reporte("inventario", "Movimientos de inventario",
        "Entradas y salidas registradas en inventario.", MovimientoInventario, "fecha_movimiento",
        (("pk", "Movimiento"), ("material__nombre", "Material"), ("tipo_movimiento", "Tipo"),
         ("cantidad", "Cantidad"), ("fecha_movimiento", "Fecha"), ("usuario__username", "Responsable"),
         ("compra_id", "Compra"), ("pedido_id", "Pedido"), ("stock_anterior", "Antes"), ("stock_posterior", "Después")),
        {"material": MATERIAL, "estado": ("Tipo de movimiento", MovimientoInventario.TIPOS)},
        (("material", "Rotación por salidas"),)),
    "adquisiciones": Reporte("compras", "Historial de adquisiciones",
        "Compras registradas y valor recibido de proveedores.", Compra, "fecha_compra",
        (("pk", "Compra"), ("proveedor__nombre_empresa", "Proveedor"), ("fecha_compra", "Fecha"),
         ("numero_factura", "Factura"), ("total_compra", "Total COP"), ("estado", "Estado")),
        {"proveedor": PROVEEDOR, "material": ("Material", {"detallecompra__material__nombre__icontains": None}),
         "estado": ("Estado", Compra.ESTADOS)},
        (("proveedor", "Compras por proveedor"), ("periodo", "Compras por mes"))),
    "precios": Reporte("compras", "Materiales comprados y precios de adquisición",
        "Cantidad y costo unitario registrados en el detalle de compras.", DetalleCompra, "compra__fecha_compra",
        (("compra_id", "Compra"), ("compra__proveedor__nombre_empresa", "Proveedor"),
         ("material__nombre", "Material"), ("compra__fecha_compra", "Fecha"), ("cantidad", "Cantidad"),
         ("precio_unitario", "Costo unitario COP"), ("subtotal", "Subtotal COP"), ("compra__estado", "Estado")),
        {"material": MATERIAL, "proveedor": ("Proveedor", {"compra__proveedor__nombre_empresa__icontains": None}),
         "estado": ("Estado", Compra.ESTADOS)}, (("material", "Materiales más adquiridos"),)),
    "pagos-pedido": Reporte("finanzas", "Pagos de pedidos",
        "Transacciones por método y estado, con referencia al pedido.", Pago, "fecha_transaccion",
        (("pk", "Pago"), ("pedido_id", "Pedido"), ("metodo", "Método"), ("estado", "Estado"),
         ("fecha_registro", "Registro"), ("fecha_revision", "Revisión"), ("monto", "Importe COP"),
         ("tiene_comprobante", "Comprobante asociado")),
        {"metodo": ("Método", Pago.METODOS), "estado": ("Estado", Pago.ESTADOS)},
        (("metodo", "Importes recibidos por método"),)),
    "pagos-factura": Reporte("finanzas", "Pagos de facturas",
        "Transacciones registradas en facturación.", PagoFactura, "fecha_transaccion",
        (("pk", "Pago"), ("factura__numero", "Factura"), ("metodo", "Método"), ("estado", "Estado"),
         ("fecha_registro", "Registro"), ("fecha_revision", "Revisión"), ("monto", "Importe COP"),
         ("tiene_comprobante", "Comprobante asociado")),
        {"metodo": ("Método", PagoFactura.Metodo.choices), "estado": ("Estado", PagoFactura.Estado.choices)},
        (("metodo", "Importes recibidos por método"),)),
    "actividad": Reporte("auditoria", "Historial de actividad",
        "Acciones registradas en la bitácora del sistema.", Historial, "fecha",
        (("fecha", "Fecha"), ("usuario__username", "Usuario"), ("accion", "Acción"),
         ("modulo_reporte", "Módulo"), ("elemento_id", "Registro afectado"), ("descripcion", "Detalle")),
        {"usuario": ("Usuario", {"usuario__username__icontains": None}),
         "rol": ("Rol", Usuario.ROLES), "accion": ("Acción", {"accion__iexact": None}),
         "modulo": ("Módulo", {"modulo_reporte__iexact": None}),
         "clase_evento": ("Evento", [("reagendada", "Reprogramaciones"), ("reasignacion", "Reasignaciones de transporte"),
                                     ("pedido", "Modificaciones de pedidos")]),
         "evento": ("Detalle o motivo", {"descripcion__icontains": None})}),
    "clientes-centro": Reporte("comercial", "Registro de clientes",
        "Clientes registrados en el período.", Usuario, "date_joined",
        (("pk", "ID"), ("nombres", "Nombre"), ("apellidos", "Apellido"),
         ("estado", "Estado"), ("date_joined", "Registro")),
        {"estado": ("Estado", [("activo", "Activo"), ("inactivo", "Inactivo"), ("suspendido", "Suspendido")])}),
}


AREAS.update(clientes="Clientes", conductores="Conductores")
REPORTES["clientes-centro"] = replace(
    REPORTES["clientes-centro"], area="clientes", titulo="Reporte general de clientes",
    columnas=(("documento", "Identificación"), ("nombres", "Nombre"), ("apellidos", "Apellidos"),
              ("email", "Correo"), ("telefono", "Teléfono"), ("date_joined", "Registro"),
              ("estado", "Estado del cliente")),
    filtros={"buscar": ("Nombre o identificación", {"nombre_completo__icontains": None, "documento__icontains": None}),
             "estado": ("Estado del cliente", Usuario.ESTADO_USUARIO)},
)
REPORTES["conductores"] = Reporte(
    "conductores", "Reporte general de conductores", "Disponibilidad según las entregas activas de cada conductor.",
    Conductor, "",
    (("usuario__documento", "Identificación"), ("nombre_completo", "Conductor"),
     ("usuario__email", "Correo"), ("contacto", "Teléfono"), ("estado", "Estado del conductor"),
     ("disponibilidad", "Disponibilidad"), ("placa_actual", "Vehículo asignado")),
    {"buscar": ("Nombre o identificación", {"nombre_completo__icontains": None, "usuario__documento__icontains": None}),
     "estado": ("Estado del conductor", Conductor.ESTADO_CONDUCTOR),
     "disponibilidad": ("Disponibilidad", [("sin_entrega", "Activo sin entregas activas"),
                                            ("con_entrega", "Con entregas activas"), ("inactivo", "Inactivo")])},
)
REPORTES["existencias"] = replace(
    REPORTES["existencias"], titulo="Materiales e inventario vigente",
    columnas=(("pk", "Código"), ("nombre", "Material"), ("catalogo__nombre_empresa", "Categoría"),
              ("unidad_medida__abreviatura", "Unidad"), ("actual", "Existencias"), ("minimo", "Stock mínimo"),
              ("estado_material", "Estado del material"), ("alerta", "Alerta de existencias"),
              ("precio_referencia", "Precio de referencia COP")),
    filtros={"material": ("Nombre o código", {"nombre__icontains": None, "codigo_texto__icontains": None}),
             "categoria": ("Categoría", {"catalogo__nombre_empresa__icontains": None}),
             "estado_material": ("Estado del material", [("activo", "Activo"), ("inactivo", "Inactivo")]),
             "estado": ("Existencias", [("disponible", "Stock suficiente"), ("con_stock", "Con existencias"),
                 ("bajo", "Stock bajo"), ("critico", "Crítico"), ("agotado", "Sin existencias")])},
)
REPORTES["facturacion"] = replace(
    REPORTES["facturacion"], titulo="Reporte general de ventas",
    columnas=REPORTES["facturacion"].columnas + (("detalle_materiales", "Materiales vendidos"),
                                                ("detalle_pagos", "Métodos y estados del pago")),
    filtros={**REPORTES["facturacion"].filtros, "estado": ("Estado de factura", Factura.Estado.choices),
             "material": ("Material vendido", {"pedido__detalles__material__nombre__icontains": None})},
)
REPORTES["ordenes"] = replace(
    REPORTES["ordenes"], titulo="Reporte general de pedidos",
    columnas=REPORTES["ordenes"].columnas + (("total", "Total COP"), ("detalle_entregas", "Conductores y vehículos"),
                                             ("detalle_cancelacion", "Motivo de cancelación")),
)
REPORTES["adquisiciones"] = replace(
    REPORTES["adquisiciones"], titulo="Reporte general de compras",
    columnas=REPORTES["adquisiciones"].columnas + (("detalle_compra", "Materiales, cantidades y costos unitarios"),),
    filtros={**REPORTES["adquisiciones"].filtros, "estado": ("Estado de compra", Compra.ESTADOS)},
)
REPORTES["pagos"] = Reporte(
    "finanzas", "Reporte general de pagos", "Cobros de clientes registrados en pedidos y facturas.",
    Pago, "fecha_transaccion",
    (("operacion", "Origen"), ("pago_id", "Pago"), ("relacion", "Pedido o factura"),
     ("cliente_pago", "Cliente"), ("fecha_pago", "Fecha"), ("importe", "Importe COP"),
     ("metodo", "Método"), ("estado", "Estado del pago"), ("referencia_pago", "Referencia"),
     ("comprobante_pago", "Comprobante asociado")),
    {"metodo": ("Método de pago", list(dict(Pago.METODOS + list(PagoFactura.Metodo.choices)).items())),
     "estado": ("Estado del pago", Pago.ESTADOS),
     "operacion": ("Tipo de operación", [("pedido", "Cobro de pedido"), ("factura", "Cobro de factura")])},
)


class Filtros(forms.Form):
    periodo = forms.ChoiceField(choices=PERIODOS, required=False)
    desde = forms.DateField(label="Fecha inicial", required=False,
                            widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    hasta = forms.DateField(label="Fecha final", required=False,
                            widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))

    def __init__(self, data, reporte):
        super().__init__(data)
        if not reporte.fecha:
            for campo in ("periodo", "desde", "hasta"):
                del self.fields[campo]
        else:
            hoy = timezone.localdate().isoformat()
            for campo in ("desde", "hasta"):
                self.fields[campo].widget.attrs["max"] = hoy
        for campo, (label, opciones) in reporte.filtros.items():
            if campo == "proveedor":
                proveedores = Proveedor.objects.order_by("nombre_empresa", "pk").values_list("pk", "nombre_empresa")
                self.fields[campo] = forms.ChoiceField(
                    label=label, required=False,
                    choices=[("", "Todos los proveedores"), *((str(pk), nombre) for pk, nombre in proveedores)],
                    widget=forms.Select(attrs={"data-search-placeholder": "Buscar proveedor"}),
                )
            elif isinstance(opciones, list):
                self.fields[campo] = forms.ChoiceField(label=label, required=False, choices=[("", "Todos"), *opciones])
            else:
                self.fields[campo] = forms.CharField(
                    label=label, required=False, max_length=100,
                    widget=forms.TextInput(attrs={"placeholder": f"Buscar por {label.lower()}"}))
        if reporte.grupos:
            self.fields["agrupar"] = forms.ChoiceField(label="Vista", required=False,
                choices=[("", "Detalle"), *reporte.grupos])

    def clean(self):
        datos = super().clean()
        periodo = datos.get("periodo")
        hoy = timezone.localdate()
        for campo in ("desde", "hasta"):
            if datos.get(campo) and datos[campo] > hoy:
                self.add_error(campo, "La fecha debe ser hoy o anterior.")
        inicio_mes = hoy.replace(day=1)
        if periodo in ("hoy", "7", "30"):
            dias = {"hoy": 1, "7": 7, "30": 30}[periodo]
            datos.update(desde=hoy - timedelta(days=dias - 1), hasta=hoy)
        elif periodo == "mes":
            datos.update(desde=inicio_mes, hasta=hoy)
        elif periodo == "anterior":
            anterior = inicio_mes - timedelta(days=1)
            datos.update(desde=anterior.replace(day=1), hasta=anterior)
        elif periodo == "anio":
            datos.update(desde=hoy.replace(month=1, day=1), hasta=hoy)
        desde, hasta = datos.get("desde"), datos.get("hasta")
        if periodo == "rango" and not (desde or hasta):
            raise forms.ValidationError("Indica al menos una fecha.")
        if desde and hasta and desde > hasta:
            raise forms.ValidationError("La fecha inicial debe ser anterior o igual a la final.")
        return datos


def preparar(tipo, params):
    reporte = REPORTES.get(tipo)
    if reporte is None:
        raise Http404("Reporte no disponible.")
    form = Filtros(params, reporte)
    if not form.is_valid():
        return reporte, form, None
    return reporte, form, consultar(tipo, reporte, form.cleaned_data)


def consultar(tipo, reporte, datos, *, using=None):
    from django.db.models import (
        BooleanField,
        Case,
        CharField,
        DurationField,
        Exists,
        OuterRef,
        Subquery,
        Value,
        When,
    )
    from django.db.models.functions import Cast, Concat, NullIf, TruncMonth

    if tipo == "pagos":
        return consultar_pagos(reporte, datos, using)

    qs = reporte.modelo.objects.using(using) if using else reporte.modelo.objects.all()
    critico = Q(actual__gt=0, porcentaje_stock__lte=F("minimo") * STOCK_CRITICO_PORCENTAJE)
    bajo = Q(actual__gt=0, actual__lte=F("minimo")) & ~critico
    recibido = Q(estado=Pago.APROBADO)
    if tipo == "pagos-pedido":
        recibido &= ~Q(metodo=Pago.METODO_CONTRAENTREGA) | Q(pedido__estado=Pedido.ENTREGADO)
    if tipo == "ordenes":
        qs = qs.annotate(registro=Coalesce("fecha", "fecha_solicitud"),
                         detalle_entregas=Value(""), detalle_cancelacion=Value(""))
    elif tipo == "entregas":
        qs = qs.annotate(registro=Coalesce("pedido__fecha", "pedido__fecha_solicitud"))
    elif tipo == "existencias":
        qs = qs.annotate(actual=Coalesce("stock_info__cantidad_actual", "stock"),
                         minimo=Coalesce("stock_info__stock_minimo", 0),
                         codigo_texto=Cast("pk", CharField()), estado_material=F("estado")
                         ).alias(porcentaje_stock=F("actual") * 100).annotate(
            alerta=Case(When(actual__lte=0, then=Value("Agotado")), When(critico, then=Value("Crítico")),
                        When(bajo, then=Value("Bajo")), default=Value("Suficiente")))
    elif tipo == "actividad":
        qs = qs.annotate(modulo_reporte=Coalesce(NullIf("modulo", Value("")), "tabla"))
    elif tipo == "vendidos":
        qs = qs.filter(pedido__factura__isnull=False).exclude(pedido__factura__estado=Factura.Estado.ANULADA)
    elif tipo == "clientes-centro":
        qs = qs.filter(rol="cliente").annotate(nombre_completo=Concat("nombres", Value(" "), "apellidos"))
    elif tipo == "conductores":
        activas = Entrega.objects.filter(
            Q(conductor_id=OuterRef("pk")) | Q(conductor_usuario_id=OuterRef("usuario_id")),
            estado__in=["pendiente", "en_ruta"],
            pedido__estado__in=[Pedido.AUTORIZADO_DESPACHO, Pedido.VEHICULO_ASIGNADO, Pedido.EN_RUTA],
        )
        asignacion = ConductorVehiculo.objects.filter(conductor_id=OuterRef("pk"), fecha_fin__isnull=True)
        qs = qs.annotate(
            nombre_completo=Concat("usuario__nombres", Value(" "), "usuario__apellidos"),
            contacto=Coalesce(NullIf("telefono_empresarial", Value("")), "usuario__telefono"),
            placa_actual=Subquery(asignacion.order_by("-pk").values("vehiculo__placa")[:1]),
            disponibilidad=Case(
                When(Exists(activas), then=Value("con_entrega")),
                When(estado="activo", usuario__estado="activo", then=Value("sin_entrega")),
                default=Value("inactivo"),
            ),
        )
    elif tipo == "facturacion":
        qs = qs.annotate(detalle_materiales=Value(""), detalle_pagos=Value(""))
    elif tipo == "adquisiciones":
        qs = qs.annotate(detalle_compra=Value(""))
    elif tipo.startswith("pagos-"):
        campo = "comprobante" if tipo == "pagos-pedido" else "evidencia"
        qs = qs.annotate(
            tiene_comprobante=Case(When(Q(**{campo + "__isnull": False}) & ~Q(**{campo: ""}),
                                        then=Value(True)), default=Value(False), output_field=BooleanField()),
            fecha_transaccion=Case(When(recibido, then=Coalesce(
                "pedido__fecha_entrega_real" if tipo == "pagos-pedido" else "fecha_revision",
                "fecha_revision", "fecha_registro",
            )), default=F("fecha_registro")),
        ) if tipo == "pagos-factura" else qs.annotate(
            tiene_comprobante=Case(When(Q(comprobante__isnull=False) & ~Q(comprobante=""),
                                        then=Value(True)), default=Value(False), output_field=BooleanField()),
            fecha_transaccion=Case(
                When(recibido & Q(metodo=Pago.METODO_CONTRAENTREGA),
                     then=Coalesce("pedido__fecha_entrega_real", "fecha_revision", "fecha_registro")),
                When(recibido, then=Coalesce("fecha_revision", "fecha_registro")),
                default=F("fecha_registro"),
            ),
        )

    for clave, operador in (("desde", "gte"), ("hasta", "lte")):
        if reporte.fecha and datos.get(clave):
            qs = qs.filter(**{f"{reporte.fecha}__date__{operador}": datos[clave]})

    for clave, (_, opciones) in reporte.filtros.items():
        valor = datos.get(clave)
        if not valor:
            continue
        if clave == "proveedor":
            campo = "compra__proveedor_id" if tipo == "precios" else "proveedor_id"
            qs = qs.filter(**{campo: valor})
        elif tipo == "facturacion" and clave == "material":
            qs = qs.filter(Exists(DetallePedido.objects.filter(
                pedido_id=OuterRef("pedido_id"), material__nombre__icontains=valor)))
        elif tipo == "adquisiciones" and clave == "material":
            qs = qs.filter(Exists(DetalleCompra.objects.filter(
                compra_id=OuterRef("pk"), material__nombre__icontains=valor)))
        elif clave == "conductor" or clave == "vehiculo" or clave == "tipo":
            continue
        elif isinstance(opciones, dict):
            predicado = Q()
            for campo in opciones:
                predicado |= Q(**{campo: valor})
            qs = qs.filter(predicado)
        elif clave == "estado" and tipo == "ordenes":
            qs = qs.filter((ESTADOS_PEDIDO | SUBESTADOS)[valor][1])
        elif clave == "clase_evento":
            qs = qs.filter({
                "reagendada": Q(descripcion__startswith="Entrega reagendada"),
                "reasignacion": Q(descripcion__startswith="Reasignación logística"),
                "pedido": Q(modulo_reporte="pedido", accion="editar"),
            }[valor])
        elif clave == "estado" and tipo == "existencias":
            qs = qs.filter({
                "agotado": Q(actual__lte=0), "critico": critico, "bajo": bajo, "con_stock": Q(actual__gt=0),
                "disponible": Q(actual__gt=F("minimo")),
            }[valor])
        else:
            campo = {
                ("facturacion", "metodo"): "pagos_factura__metodo",
                ("precios", "estado"): "compra__estado", ("movimientos", "estado"): "tipo_movimiento",
            }.get((tipo, clave), "usuario__rol" if clave == "rol" else clave)
            if campo == "pagos_factura__metodo":
                qs = qs.filter(Exists(PagoFactura.objects.filter(factura_id=OuterRef("pk"), metodo=valor))
                               | Q(pedido__pago__metodo=valor))
            else:
                qs = qs.filter(**{campo: valor})
    if tipo in {"ordenes", "entregas"}:
        recursos = Q()
        if datos.get("conductor"):
            nombre = datos["conductor"]
            recursos &= (Q(conductor__usuario__nombres__icontains=nombre)
                         | Q(conductor__usuario__apellidos__icontains=nombre)
                         | Q(conductor_usuario__nombres__icontains=nombre)
                         | Q(conductor_usuario__apellidos__icontains=nombre))
        if datos.get("vehiculo"):
            recursos &= Q(vehiculo__placa__icontains=datos["vehiculo"])
        if datos.get("tipo"):
            recursos &= Q(es_complementaria=datos["tipo"] == "complementaria")
        if recursos:
            if tipo == "ordenes":
                qs = qs.filter(Exists(Entrega.objects.filter(recursos, pedido_id=OuterRef("pk"))))
            else:
                qs = qs.filter(recursos)

    indicadores = {}
    grafico = []
    if tipo == "ordenes":
        estados = ESTADOS_PEDIDO | SUBESTADOS
        cifras = qs.aggregate(total=Count("pk"), **{k: Count("pk", filter=v[1]) for k, v in estados.items()},
            duracion=Avg(F("fecha_entrega_real") - F("fecha_toma_entrega"),
                filter=Q(estado=Pedido.ENTREGADO, fecha_entrega_real__gte=F("fecha_toma_entrega")),
                output_field=DurationField()))
        total = cifras["total"]
        indicadores["Total histórico" if not any(datos.get(k) for k in ("desde", "hasta", *reporte.filtros)) else "Total de pedidos filtrados"] = total
        indicadores.update((titulo, cifras[k]) for k, (titulo, _) in estados.items())
        indicadores["Pedidos activos"] = total - cifras["entregado"] - cifras["cancelado"]
        for clave, etiqueta in (("entregado", "Entregados del total"), ("cancelado", "Cancelados del total")):
            indicadores[etiqueta] = f"{100 * cifras[clave] / total:.1f} %" if total else "—"
        duracion = cifras["duracion"]
        indicadores["Tiempo medio desde la toma de entrega"] = (
            f"{duracion.total_seconds() / 3600:.1f} h" if duracion is not None else "Sin datos")
        grafico = [(titulo, cifras[k], round(cifras[k] * 100 / total) if total else 0)
                   for k, (titulo, _) in ESTADOS_PEDIDO.items()]
        if otros := total - sum(cifras[k] for k in ESTADOS_PEDIDO):
            grafico.append(("Otros estados registrados", otros, round(otros * 100 / total)))
    elif tipo == "facturacion":
        vigentes = qs.exclude(estado=Factura.Estado.ANULADA)
        cifras = vigentes.aggregate(ventas=Count("pk"), valor=Sum("total"), promedio=Avg("total"),
                                    clientes=Count("cliente_id", distinct=True))
        indicadores.update(zip(("Ventas vigentes", "Valor vendido (COP)", "Promedio de venta (COP)", "Clientes atendidos"),
                               cifras.values(), strict=True))
    elif tipo == "existencias":
        cifras = qs.aggregate(materiales=Count("pk"), disponibles=Count("pk", filter=Q(actual__gt=F("minimo"))),
            bajos=Count("pk", filter=bajo), criticos=Count("pk", filter=critico),
            agotados=Count("pk", filter=Q(actual__lte=0)), valor=Sum(F("actual") * F("precio_referencia")))
        indicadores.update(zip(("Materiales", "Stock suficiente", "Stock bajo", "Críticos", "Agotados", "Valor de referencia (COP)"),
                               cifras.values(), strict=True))
    elif tipo == "movimientos":
        cifras = qs.aggregate(entradas=Sum("cantidad", filter=Q(tipo_movimiento="entrada")),
                              salidas=Sum("cantidad", filter=Q(tipo_movimiento="salida")))
        indicadores = {"Cantidad ingresada": cifras["entradas"] or 0, "Cantidad retirada": cifras["salidas"] or 0}
    elif tipo == "adquisiciones":
        cifras = qs.aggregate(compras=Count("pk"), valor=Sum("total_compra", filter=Q(estado="recibida")),
                              proveedores=Count("proveedor_id", distinct=True))
        indicadores.update(zip(("Compras registradas", "Valor de compras recibidas (COP)", "Proveedores en el resultado"),
                               cifras.values(), strict=True))
    elif tipo.startswith("pagos-"):
        cifras = qs.aggregate(transacciones=Count("pk"), valor=Sum("monto", filter=recibido),
                              pendientes=Count("pk", filter=Q(estado=Pago.PENDIENTE)),
                              rechazados=Count("pk", filter=Q(estado=Pago.RECHAZADO)))
        indicadores.update(zip(("Transacciones", "Importe recibido (COP)", "Pendientes de verificación", "Rechazados"),
                               cifras.values(), strict=True))

    columnas = reporte.columnas
    agrupacion = datos.get("agrupar")
    if agrupacion == "periodo":
        importe = "total" if tipo == "facturacion" else "total_compra"
        vigentes = ~Q(estado="anulada") if tipo == "facturacion" else Q(estado="recibida")
        columnas = (("mes", "Mes"), ("registros", "Registros"), ("valor", "Importe vigente COP"))
        qs = qs.annotate(mes=TruncMonth(reporte.fecha)).values("mes").annotate(
            registros=Count("pk"), valor=Sum(importe, filter=vigentes)).order_by("-mes")
    elif agrupacion == "cliente":
        campos = ("cliente_id", "cliente__usuario__nombres", "cliente__usuario__apellidos")
        columnas = tuple(zip(campos, ("Cliente", "Nombre", "Apellido"), strict=True)) + (("registros", "Ventas"), ("valor", "Valor COP"))
        qs = qs.exclude(estado=Factura.Estado.ANULADA).values(*campos).annotate(
            registros=Count("pk"), valor=Sum("total")).order_by("-valor", "cliente_id")
    elif agrupacion == "proveedor":
        columnas = (("proveedor_id", "Proveedor ID"), ("proveedor__nombre_empresa", "Proveedor"),
                    ("registros", "Compras"), ("valor", "Compras recibidas COP"))
        qs = qs.values("proveedor_id", "proveedor__nombre_empresa").annotate(
            registros=Count("pk"), valor=Sum("total_compra", filter=Q(estado="recibida"))).order_by("-valor", "proveedor_id")
    elif agrupacion == "material":
        if tipo == "movimientos":
            qs = qs.filter(tipo_movimiento="salida")
        elif tipo == "precios":
            qs = qs.filter(compra__estado="recibida")
        columnas = (("material_id", "Material ID"), ("material__nombre", "Material"), ("unidades", "Cantidad"))
        qs = qs.values("material_id", "material__nombre").annotate(unidades=Sum("cantidad")).order_by("-unidades", "material_id")
    elif agrupacion == "unidad":
        columnas = (("unidad_medida__abreviatura", "Unidad"), ("materiales", "Materiales"),
                    ("unidades", "Existencias"))
        qs = qs.values("unidad_medida_id", "unidad_medida__abreviatura").annotate(
            materiales=Count("pk"), unidades=Sum("actual"),
        ).order_by("unidad_medida__abreviatura", "unidad_medida_id")
    elif agrupacion == "conductor":
        # La cuenta del perfil y la referencia anterior pueden representar al mismo conductor.
        columnas = (("cuenta", "Conductor"), ("pedidos", "Pedidos únicos"))
        qs = qs.annotate(cuenta=Coalesce("conductor__usuario__username", "conductor_usuario__username")).values(
            "cuenta",
        ).annotate(pedidos=Count("pedido_id", distinct=True)).order_by("-pedidos", "cuenta")
    elif agrupacion == "metodo":
        columnas = (("metodo", "Método"), ("registros", "Registros"), ("valor", "Importe recibido COP"))
        if tipo == "facturacion":
            vigentes = qs.exclude(estado=Factura.Estado.ANULADA)
            pagos = PagoFactura.objects.using(qs.db).filter(factura_id__in=vigentes.values("pk"),
                                                            estado=PagoFactura.Estado.APROBADO)
            pagos_pedido = Pago.objects.using(qs.db).filter(
                pedido_id__in=vigentes.values("pedido_id"), estado=Pago.APROBADO,
            ).filter(~Q(metodo=Pago.METODO_CONTRAENTREGA) | Q(pedido__estado=Pedido.ENTREGADO))
            if datos.get("metodo"):
                pagos = pagos.filter(metodo=datos["metodo"])
                pagos_pedido = pagos_pedido.filter(metodo=datos["metodo"])
            # Un abono aprobado en facturación prevalece sobre el registro del pedido.
            pagos_pedido = pagos_pedido.exclude(pedido_id__in=PagoFactura.objects.using(qs.db).filter(
                estado=PagoFactura.Estado.APROBADO,
            ).values("factura__pedido_id"))
            columnas = (("metodo", "Método"), ("fuente", "Origen"),
                        ("registros", "Facturas con ese método"), ("valor", "Cobrado por método COP"))
            detalle_factura = pagos.values("metodo").annotate(
                fuente=Value("Facturación"),
                registros=Count("factura_id", distinct=True), valor=Sum("monto")).order_by()
            detalle_pedido = pagos_pedido.values("metodo").annotate(
                fuente=Value("Pedido"),
                registros=Count("pedido_id"), valor=Sum("monto")).order_by()
            qs = detalle_factura.union(detalle_pedido, all=True).order_by("metodo", "fuente")
        else:
            qs = qs.filter(recibido).values("metodo").annotate(registros=Count("pk"), valor=Sum("monto")).order_by("metodo")
    else:
        orden = "nombre_completo" if tipo == "conductores" else "nombre"
        qs = qs.order_by(*([f"-{reporte.fecha}", "-pk"] if reporte.fecha else [orden, "pk"]))
    return qs, columnas, indicadores, grafico


def consultar_pagos(reporte, datos, using):
    from django.db.models import CharField, Value
    from django.db.models.functions import Cast, Concat

    partes = []
    for origen, tipo in (("pedido", "pagos-pedido"), ("factura", "pagos-factura")):
        if datos.get("operacion") not in (None, "", origen):
            continue
        qs, _, _, _ = consultar(tipo, REPORTES[tipo], datos, using=using)
        es_pedido = origen == "pedido"
        cliente = "pedido__cliente__usuario" if es_pedido else "factura__cliente__usuario"
        partes.append(qs.order_by().annotate(
            operacion=Value(origen), pago_id=F("pk"),
            relacion=Cast("pedido_id" if es_pedido else "factura__numero", CharField()),
            cliente_pago=Concat(f"{cliente}__nombres", Value(" "), f"{cliente}__apellidos"),
            fecha_pago=F("fecha_transaccion"), importe=F("monto"),
            referencia_pago=Value("") if es_pedido else F("referencia"),
            comprobante_pago=F("tiene_comprobante"),
            metodo_reporte=F("metodo"), estado_reporte=F("estado"),
        ).values_list("operacion", "pago_id", "relacion", "cliente_pago", "fecha_pago", "importe",
                      "metodo_reporte", "estado_reporte", "referencia_pago", "comprobante_pago"))
    qs = partes[0].union(*partes[1:], all=True) if len(partes) > 1 else partes[0]
    return qs.order_by("-fecha_pago", "operacion", "-pago_id"), reporte.columnas, {}, []


def _detalle_por_lote(tipo, ids, using):
    from collections import defaultdict

    detalle = defaultdict(dict)

    def agregar(pk, campo, texto):
        if texto:
            detalle[pk].setdefault(campo, []).append(texto)

    if tipo == "facturacion":
        facturas = dict(Factura.objects.using(using).filter(pk__in=ids).values_list("pedido_id", "pk"))
        lineas = DetallePedido.objects.using(using).filter(pedido_id__in=facturas).values_list(
            "pedido_id", "material__nombre", "cantidad")
        for pedido_id, nombre, cantidad in lineas:
            agregar(facturas[pedido_id], "detalle_materiales", f"{nombre} × {cantidad}")
        for pago in PagoFactura.objects.using(using).filter(factura_id__in=ids):
            agregar(pago.factura_id, "detalle_pagos", f"{pago.get_metodo_display()} · {pago.get_estado_display()}")
        for pago in Pago.objects.using(using).filter(pedido_id__in=facturas):
            agregar(facturas[pago.pedido_id], "detalle_pagos",
                    f"{pago.get_metodo_display()} · {pago.get_estado_display()} (pedido)")
    elif tipo == "adquisiciones":
        lineas = DetalleCompra.objects.using(using).filter(compra_id__in=ids).values_list(
            "compra_id", "material_nombre", "material__nombre", "cantidad", "precio_unitario")
        for compra_id, nombre_guardado, nombre, cantidad, precio in lineas:
            agregar(compra_id, "detalle_compra", f"{nombre_guardado or nombre} × {cantidad} · {precio} COP/u")
    elif tipo == "ordenes":
        entregas = Entrega.objects.using(using).filter(pedido_id__in=ids).values_list(
            "pedido_id", "conductor__usuario__nombres", "conductor__usuario__apellidos",
            "conductor_usuario__nombres", "conductor_usuario__apellidos", "vehiculo__placa",
            "motivo_cancelacion")
        for pedido_id, nombre, apellido, alterno, apellido_alterno, placa, motivo in entregas:
            conductor = " ".join(filter(None, (nombre or alterno, apellido or apellido_alterno)))
            if conductor or placa:
                agregar(pedido_id, "detalle_entregas",
                        f"{conductor or 'Conductor sin registrar'} · {placa or 'Vehículo sin registrar'}")
            agregar(pedido_id, "detalle_cancelacion", motivo)
        pedidos = Pedido.objects.using(using).filter(pk__in=ids).values_list(
            "pk", "estado", "observacion_admin", "conductor__usuario__nombres",
            "conductor__usuario__apellidos", "conductor_usuario_legacy__nombres",
            "conductor_usuario_legacy__apellidos")
        for pk, estado, observacion, nombre, apellido, alterno, apellido_alterno in pedidos:
            if not detalle[pk].get("detalle_entregas"):
                conductor = " ".join(filter(None, (nombre or alterno, apellido or apellido_alterno)))
                if conductor:
                    transporte = f"{conductor} · Vehículo sin registrar"
                elif estado in {Pedido.PENDIENTE, Pedido.AUTORIZADO_DESPACHO}:
                    transporte = "Sin transporte asignado"
                else:
                    transporte = "Sin registro de transporte"
                agregar(pk, "detalle_entregas", transporte)
            if estado != Pedido.CANCELADO:
                detalle[pk].pop("detalle_cancelacion", None)
            elif not detalle[pk].get("detalle_cancelacion") and observacion:
                for linea in reversed(observacion.splitlines()):
                    if linea.strip().startswith("[Cancelado") and ":" in linea:
                        agregar(pk, "detalle_cancelacion", linea.split(":", 1)[1].rstrip("]").strip())
                        break
    return detalle


def _filas_reporte(qs, columnas, tipo):
    from itertools import islice

    if tipo == "pagos":
        yield from qs.iterator(chunk_size=250)
        return
    campos = [campo for campo, _ in columnas]
    if not any(campo.startswith("detalle_") for campo in campos):
        yield from qs.values_list(*campos).iterator(chunk_size=250)
        return
    origen = qs.values_list(*campos, "pk").iterator(chunk_size=250)
    while lote := list(islice(origen, 250)):
        detalle = _detalle_por_lote(tipo, [fila[-1] for fila in lote], qs.db)
        for *fila, pk in lote:
            yield ["; ".join(dict.fromkeys(detalle[pk].get(campo, []))) if campo.startswith("detalle_") else valor
                   for campo, valor in zip(campos, fila, strict=True)]


def celdas(qs, columnas, tipo):
    from datetime import datetime

    reporte = REPORTES[tipo]
    choices = {campo: dict(etiquetas) for campo, (_, etiquetas) in reporte.filtros.items()
               if isinstance(etiquetas, list)}
    choices.setdefault("metodo", dict(Pago.METODOS + list(PagoFactura.Metodo.choices)))
    if tipo == "ordenes":
        choices["estado"] = dict(Pedido.ESTADOS)
    if tipo == "movimientos":
        choices["tipo_movimiento"] = dict(MovimientoInventario.TIPOS)
    if tipo == "precios":
        choices["compra__estado"] = dict(Compra.ESTADOS)
    for fila in _filas_reporte(qs, columnas, tipo):
        resultado = []
        for (campo, _), valor in zip(columnas, fila, strict=True):
            if valor is None:
                valor = ""
            elif isinstance(valor, bool):
                valor = "Sí" if valor else "No"
            elif isinstance(valor, datetime):
                fecha = timezone.localtime(valor) if timezone.is_aware(valor) else valor
                valor = fecha.strftime("%Y-%m" if campo == "mes" else "%Y-%m-%d %H:%M")
            else:
                valor = choices.get(campo, {}).get(valor, valor)
            resultado.append(valor)
        yield resultado
