import uuid
from datetime import timedelta
from decimal import Decimal
from functools import cached_property

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone

from config.state_machine import TransicionMixin
from config.validators import (
    ArchivoValidator,
    monto_positivo,
    no_negativo,
    no_solo_espacios,
    texto_multilinea,
    texto_sin_simbolos,
)

OBSERVACIONES_MAX = 1000


def comprobante_upload_to(instance, filename):
    pedido_id = getattr(instance, "pedido_id", None) or "sin_pedido"
    return f"comprobantes/pedido_{pedido_id}/{filename}"


def _evidencia_upload_to(instance, filename):
    factura_id = getattr(instance, "factura_id", None) or "sin_factura"
    ts = timezone.now().strftime("%Y/%m")
    return f"comprobantes/factura_{factura_id}/{ts}/{filename}"


class Pago(TransicionMixin, models.Model):
    METODO_NEQUI = "nequi"
    METODO_DAVIPLATA = "daviplata"
    METODO_BANCOLOMBIA = "bancolombia"
    METODO_CONTRAENTREGA = "contraentrega"
    METODOS = [
        (METODO_NEQUI, "Nequi"),
        (METODO_DAVIPLATA, "DaviPlata"),
        (METODO_BANCOLOMBIA, "Bancolombia"),
        (METODO_CONTRAENTREGA, "Contraentrega"),
    ]
    METODOS_CON_COMPROBANTE = {
        METODO_NEQUI,
        METODO_DAVIPLATA,
        METODO_BANCOLOMBIA,
    }

    PENDIENTE = "pendiente"
    APROBADO = "aprobado"
    RECHAZADO = "rechazado"
    REQUIERE_CORRECCION = "requiere_correccion"
    HORAS_PLAZO_CORRECCION = 12
    MAX_RECHAZOS_PERMITIDOS = 2
    ESTADOS = [
        (PENDIENTE, "Pendiente"),
        (APROBADO, "Aprobado"),
        (RECHAZADO, "Rechazado"),
    ]
    ESTADOS_GESTION = [
        (PENDIENTE, "Pendientes"),
        (APROBADO, "Aprobados"),
        (RECHAZADO, "Rechazados"),
        (REQUIERE_CORRECCION, "Requieren corrección"),
    ]
    TIPOS_RECHAZO = {
        "comprobante_invalido": "Comprobante inválido",
        "sin_comprobante": "Ausencia de documentación",
        "datos_incorrectos": "Datos o importe inconsistentes",
        "otro_motivo": "General / Otro motivo",
    }
    TRANSICIONES = {
        PENDIENTE: {APROBADO, RECHAZADO},
        RECHAZADO: {PENDIENTE},  # el cliente reenvía comprobante
        APROBADO: set(),
    }

    pedido = models.OneToOneField(
        "pedidos.Pedido",
        on_delete=models.CASCADE,
        related_name="pago",
        db_column="pedido_id",
    )
    metodo = models.CharField(max_length=20, choices=METODOS, db_column="codigo_metodo_pago")
    monto = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    comprobante = models.FileField(
        upload_to=comprobante_upload_to,
        null=True,
        blank=True,
        db_column="comprobante",
        validators=[ArchivoValidator(("png", "jpg", "jpeg"), max_mb=5)],
    )
    estado = models.CharField(
        max_length=20, choices=ESTADOS, default=PENDIENTE, db_column="estado_pago"
    )
    fecha_registro = models.DateTimeField(auto_now_add=True, db_column="fecha_creacion")
    fecha_revision = models.DateTimeField(null=True, blank=True, db_column="fecha_actualizacion")
    revisado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="pagos_revisados",
        db_column="revisado_por_id",
    )
    observaciones = models.TextField(
        blank=True,
        db_column="motivo_rechazo",
        validators=[texto_multilinea, MaxLengthValidator(OBSERVACIONES_MAX)],
    )

    class Meta:
        db_table = "pago_pedido"
        ordering = ["-fecha_registro"]
        permissions = (
            ("revisar_pago", "Puede revisar y aprobar o rechazar pagos"),
            ("registrar_pago", "Puede registrar un pago"),
        )
        constraints = [
            models.CheckConstraint(
                check=models.Q(monto__gte=0),
                name="chk_pago_monto_gte_0",
            ),
        ]

    def __str__(self):
        return f"Pago pedido {self.pedido_id} ({self.get_estado_display()})"

    @property
    def metodo_pago(self):
        return self.metodo

    @metodo_pago.setter
    def metodo_pago(self, value):
        self.metodo = value

    @property
    def estado_pago(self):
        return self.estado

    @estado_pago.setter
    def estado_pago(self, value):
        self.estado = value

    @property
    def requiere_correccion(self):
        return (
            self.estado == self.RECHAZADO
            and getattr(self.pedido, "estado", None) != "cancelado"
            and self.total_rechazos < self.MAX_RECHAZOS_PERMITIDOS
            and not self.plazo_correccion_vencido
        )

    @property
    def fue_corregido_pendiente_revision(self) -> bool:
        """Indica si el cliente ya corrigió y reenvió un pago que había sido rechazado previamente."""
        return self.estado == self.PENDIENTE and self.total_rechazos > 0

    @property
    def total_rechazos(self):
        """Cantidad de veces que este pago ha sido rechazado en su historial."""
        rechazos_hist = sum(1 for item in self.historial_intentos if item.get("estado") == self.RECHAZADO)
        if rechazos_hist == 0 and self.estado == self.RECHAZADO:
            return 1
        return rechazos_hist

    @property
    def fecha_limite_correccion(self):
        """Fecha y hora límite (12 horas desde la revisión) para corregir el pago rechazado."""
        if self.estado != self.RECHAZADO or not self.fecha_revision:
            return None
        if getattr(self.pedido, "estado", None) == "cancelado":
            return None
        if self.total_rechazos >= self.MAX_RECHAZOS_PERMITIDOS:
            return None
        return self.fecha_revision + timedelta(hours=self.HORAS_PLAZO_CORRECCION)

    @property
    def plazo_correccion_vencido(self):
        """Indica si ya transcurrieron las 12 horas límite sin que el cliente corrigiera el pago."""
        limite = self.fecha_limite_correccion
        if not limite:
            return False
        return timezone.now() >= limite

    @property
    def segundos_restantes_correccion(self):
        limite = self.fecha_limite_correccion
        if not limite:
            return 0
        restante = int((limite - timezone.now()).total_seconds())
        return max(0, restante)

    @property
    def estado_gestion_display(self):
        if self.estado == self.PENDIENTE:
            return "Pendiente de revisión"
        if self.estado == self.APROBADO:
            return "Aprobado"
        if self.estado == self.RECHAZADO:
            if self.requiere_correccion:
                return "Rechazado · Requiere corrección"
            return "Rechazado"
        return self.get_estado_display()

    def requiere_comprobante(self):
        return self.metodo in self.METODOS_CON_COMPROBANTE

    def guardar_con_comprobante(self, using):
        """Guarda cada imagen en la misma base y transacción que el pago."""
        from apps.pedidos.validators import tipo_real, validar_comprobante_imagen

        archivo = self.comprobante
        if not archivo or archivo._committed:
            self.save(using=using)
            return

        validar_comprobante_imagen(archivo)
        extension = "png" if tipo_real(archivo) == "image/png" else "jpg"
        archivo.seek(0)
        contenido = archivo.read()
        ruta = f"db/{uuid.uuid4().hex}.{extension}"
        with transaction.atomic(using=using):
            self.comprobante = ruta
            self.save(using=using)
            ComprobantePago.objects.using(using).create(
                ruta=ruta, pago_id=self.pk, contenido=contenido,
            )
            self.__dict__.pop("_rutas_comprobantes", None)

    @cached_property
    def _rutas_comprobantes(self):
        return set(self.comprobantes.using(self._state.db).values_list("ruta", flat=True))

    def comprobante_disponible(self, ruta):
        if not ruta:
            return False
        if ruta.startswith("db/"):
            return ruta in self._rutas_comprobantes
        try:
            return self.comprobante.storage.exists(ruta)
        except OSError:
            return False

    @property
    def comprobante_existe_en_disco(self) -> bool:
        return self.comprobante_disponible(self.comprobante.name)

    def habilita_despacho(self):
        return self.estado == self.APROBADO

    def clean(self):
        errores = {}
        if self.requiere_comprobante() and not self.comprobante:
            errores["comprobante"] = "Este método de pago requiere comprobante."
        if self.estado == self.RECHAZADO and not (self.observaciones or "").strip():
            errores["observaciones"] = "Indica el motivo del rechazo."
        if errores:
            raise ValidationError(errores)

    def marcar_revision(self, *, estado, revisor, observaciones=""):
        if estado not in (self.APROBADO, self.RECHAZADO):
            raise ValueError("La revisión solo admite aprobado o rechazado.")
        self.transicionar(estado)
        self.revisado_por = revisor
        self.observaciones = observaciones or ""
        self.fecha_revision = timezone.now()

    def registrar_intento_historial(
        self,
        *,
        estado_intento=None,
        metodo=None,
        comprobante_nombre=None,
        revisor=None,
        observaciones="",
        using=None,
    ):
        """
        Registra en DetallePago una entrada inmutable de trazabilidad del intento de pago
        (conservando método, ruta del comprobante adjunto, revisor, fecha y motivo).
        """
        if not self.pk:
            return None
        db_alias = using or self._state.db or "default"
        estado_val = estado_intento or self.estado
        metodo_val = metodo or self.metodo or ""
        comp_val = (
            comprobante_nombre
            if comprobante_nombre is not None
            else (self.comprobante.name if self.comprobante else "")
        )
        rev_obj = revisor if revisor is not None else self.revisado_por
        rev_val = getattr(rev_obj, "username", "") if rev_obj else ""
        fecha_str = (self.fecha_revision or timezone.now()).strftime("%Y-%m-%d %H:%M")
        obs_val = (observaciones if observaciones is not None else (self.observaciones or "")).strip()
        obs_clean = obs_val.replace("|", "/").replace("\n", " ")

        num_intento = self.detalles.using(db_alias).count() + 1
        partes = [
            f"INTENTO:{num_intento}",
            f"ESTADO:{estado_val}",
            f"METODO:{metodo_val}",
            f"FECHA:{fecha_str}",
            f"REV:{rev_val}",
            f"COMP:{comp_val}",
            f"MOTIVO:{obs_clean}",
        ]
        concepto = " | ".join(partes)[:200]
        return DetallePago.objects.using(db_alias).create(
            pago=self,
            concepto=concepto,
            monto=self.monto or Decimal("0.00"),
        )

    @property
    def historial_intentos(self):
        """Devuelve la lista cronológica de intentos registrados en DetallePago."""
        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if "detalles" in prefetched:
            registros = sorted(prefetched["detalles"], key=lambda d: d.pk or 0)
        else:
            db_alias = self._state.db or "default"
            registros = list(self.detalles.using(db_alias).order_by("id"))
        resultado = []
        metodos_map = dict(self.METODOS)
        for idx, det in enumerate(registros, start=1):
            texto = det.concepto or ""
            info = {
                "id": det.pk,
                "numero": idx,
                "estado": "",
                "metodo": "",
                "metodo_display": "",
                "fecha": "",
                "revisor": "",
                "comprobante": "",
                "motivo": "",
                "monto": det.monto,
                "raw": texto,
            }
            if "ESTADO:" in texto and " | " in texto:
                for bloque in texto.split(" | "):
                    if ":" not in bloque:
                        continue
                    k, v = bloque.split(":", 1)
                    k = k.strip().upper()
                    v = v.strip()
                    if k == "INTENTO" and v.isdigit():
                        info["numero"] = int(v)
                    elif k == "ESTADO":
                        info["estado"] = v
                    elif k == "METODO":
                        info["metodo"] = v
                        info["metodo_display"] = metodos_map.get(v, v)
                    elif k == "FECHA":
                        info["fecha"] = v
                    elif k == "REV":
                        info["revisor"] = v
                    elif k == "COMP":
                        info["comprobante"] = v
                    elif k == "MOTIVO":
                        info["motivo"] = v
            else:
                info["motivo"] = texto
            resultado.append(info)
        return resultado


class ComprobantePago(models.Model):
    ruta = models.CharField(max_length=100, primary_key=True)
    pago = models.ForeignKey(Pago, on_delete=models.CASCADE, related_name="comprobantes")
    contenido = models.BinaryField()

    class Meta:
        db_table = "comprobante_pago"

    def __str__(self):
        return f"Comprobante del pago #{self.pago_id}"


class DetallePago(models.Model):
    pago = models.ForeignKey(
        Pago,
        on_delete=models.CASCADE,
        related_name="detalles",
        db_column="pago_id",
    )
    concepto = models.CharField(max_length=200, db_column="concepto", validators=[no_solo_espacios])
    monto = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        db_column="monto",
    )

    class Meta:
        db_table = "detalle_pago"
        constraints = [
            models.CheckConstraint(check=models.Q(monto__gte=0), name="chk_detalle_pago_monto_gte_0"),
        ]

    def __str__(self):
        return f"Detalle {self.concepto} - ${self.monto}"


class Factura(TransicionMixin, models.Model):
    class Estado(models.TextChoices):
        EMITIDA = "emitida", "Emitida"
        PARCIAL = "parcial", "Pago parcial"
        PAGADA = "pagada", "Pagada"
        VENCIDA = "vencida", "Vencida"
        ANULADA = "anulada", "Anulada"

    TRANSICIONES = {
        Estado.EMITIDA: {Estado.PARCIAL, Estado.PAGADA, Estado.VENCIDA, Estado.ANULADA},
        Estado.PARCIAL: {Estado.EMITIDA, Estado.PAGADA, Estado.VENCIDA, Estado.ANULADA},
        Estado.VENCIDA: {Estado.PARCIAL, Estado.PAGADA, Estado.ANULADA},
        Estado.PAGADA: set(),
        Estado.ANULADA: set(),
    }

    id_factura = models.AutoField(primary_key=True, db_column="id_factura")
    numero = models.CharField(max_length=20, unique=True, editable=False)
    pedido = models.OneToOneField(
        "pedidos.Pedido",
        on_delete=models.PROTECT,
        related_name="factura",
    )
    cliente = models.ForeignKey(
        "clientes.Cliente",
        on_delete=models.PROTECT,
        related_name="facturas",
    )
    fecha_emision = models.DateTimeField(default=timezone.now, db_column="fecha")
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[no_negativo])
    impuestos = models.DecimalField(max_digits=12, decimal_places=2, default=0, db_column="impuesto", validators=[no_negativo])
    total = models.DecimalField(max_digits=12, decimal_places=2, default=0, validators=[no_negativo])
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.EMITIDA)
    uuid_publico = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        db_table = "factura"
        ordering = ["-fecha_emision"]
        permissions = (
            ("ver_facturacion", "Puede ver el módulo de facturación"),
            ("emitir_factura", "Puede emitir facturas"),
            ("registrar_pago_admin", "Puede registrar un pago en nombre del cliente"),
        )
        constraints = [
            models.CheckConstraint(
                check=models.Q(subtotal__gte=0) & models.Q(impuestos__gte=0) & models.Q(total__gte=0),
                name="chk_factura_montos_gte_0",
            ),
        ]

    def __str__(self):
        return f"{self.numero} — ${self.total}"

    def clean(self):
        if self.subtotal is not None and self.impuestos is not None and self.total is not None:
            if self.total != self.subtotal + self.impuestos:
                raise ValidationError(
                    {"total": "El total debe ser igual a subtotal + impuestos."}
                )

    def save(self, *args, **kwargs):
        if not self.numero:
            # El cliente nunca envía el número: se genera con contador bloqueado.
            from config.sequences import numero_factura

            using = kwargs.get("using") or self._state.db or "default"
            anio = (self.fecha_emision or timezone.now()).year
            self.numero = numero_factura(anio, using=using)
        super().save(*args, **kwargs)

    @property
    def monto_pagado(self):
        total = self.pagos_factura.filter(estado=PagoFactura.Estado.APROBADO).aggregate(
            s=Sum("monto")
        )["s"]
        return total or Decimal("0.00")

    @property
    def saldo_pendiente(self):
        return (self.total or Decimal("0.00")) - self.monto_pagado

    def recalcular_estado(self):
        if self.estado == self.Estado.ANULADA:
            return
        pagado = self.monto_pagado
        if pagado <= 0:
            nuevo = self.Estado.EMITIDA
        elif pagado < (self.total or 0):
            nuevo = self.Estado.PARCIAL
        else:
            nuevo = self.Estado.PAGADA
        self.transicionar(nuevo)
        self.save(update_fields=["estado"])


class PagoFactura(TransicionMixin, models.Model):
    class Metodo(models.TextChoices):
        EFECTIVO = "efectivo", "Efectivo"
        TRANSFERENCIA = "transferencia", "Transferencia"
        TARJETA = "tarjeta", "Tarjeta"
        PSE = "pse", "PSE"

    class Estado(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        APROBADO = "aprobado", "Aprobado"
        RECHAZADO = "rechazado", "Rechazado"

    factura = models.ForeignKey(Factura, on_delete=models.CASCADE, related_name="pagos_factura")
    monto = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[monto_positivo]
    )
    metodo = models.CharField(max_length=20, choices=Metodo.choices)
    referencia = models.CharField(max_length=100, blank=True, validators=[texto_sin_simbolos])

    TRANSICIONES = {
        Estado.PENDIENTE: {Estado.APROBADO, Estado.RECHAZADO},
        Estado.APROBADO: set(),
        Estado.RECHAZADO: set(),
    }
    estado = models.CharField(
        max_length=10, choices=Estado.choices, default=Estado.PENDIENTE
    )
    fecha_registro = models.DateTimeField(default=timezone.now)
    fecha_revision = models.DateTimeField(null=True, blank=True)
    evidencia = models.ImageField(
        upload_to=_evidencia_upload_to,
        null=True,
        blank=True,
        help_text="Evidencia fotográfica del comprobante",
        validators=[ArchivoValidator(("png", "jpg", "jpeg"), max_mb=5)],
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    revisado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    observaciones = models.TextField(
        blank=True, validators=[texto_multilinea, MaxLengthValidator(OBSERVACIONES_MAX)]
    )

    class Meta:
        db_table = "pago_factura"
        ordering = ["-fecha_registro"]
        constraints = [
            models.CheckConstraint(check=models.Q(monto__gt=0), name="chk_pago_factura_monto_gt_0"),
        ]
        indexes = [models.Index(fields=["factura", "estado"], name="idx_pago_factura_fac_estado")]

    def __str__(self):
        return f"Pago #{self.pk} {self.factura.numero} — ${self.monto}"
