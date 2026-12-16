from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.usuarios.models import Conductor
from config.forms_base import StrictForm, StrictModelForm

from .models import ConductorVehiculo, Entrega, Novedad, Vehiculo


class AsignarVehiculoForm(StrictForm):
    vehiculo = forms.ModelChoiceField(
        queryset=Vehiculo.objects.none(),
        label="Vehículo",
        required=True,
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, conductor=None, **kwargs):
        super().__init__(*args, **kwargs)
        if conductor is None:
            self.fields["vehiculo"].queryset = Vehiculo.objects.none()
            return

        vehiculo_actual = conductor.vehiculo_actual

        asignados_activos = ConductorVehiculo.objects.filter(fecha_fin__isnull=True).values_list(
            "vehiculo_id", flat=True
        )

        if vehiculo_actual is not None:
            disponibles = Vehiculo.objects.filter(
                Q(id_vehiculo=vehiculo_actual.id_vehiculo)
                | (Q(estado="disponible") & ~Q(id_vehiculo__in=asignados_activos))
            ).distinct()
        else:
            disponibles = Vehiculo.objects.filter(estado="disponible").exclude(
                id_vehiculo__in=asignados_activos
            )

        self.fields["vehiculo"].queryset = disponibles.filter(capacidad_carga__gte=5).order_by("placa")


MOTIVOS_REASIGNACION = [
    ("conductor_incidente", "Accidente o inconveniente del conductor"),
    ("conductor_ausente", "Enfermedad o ausencia del conductor"),
    ("falla_mecanica", "Falla mecánica del vehículo"),
    ("vehiculo_indisponible", "Indisponibilidad del vehículo"),
    ("emergencia_carga", "Emergencia por mayor carga"),
    ("operativo", "Cambio operativo"),
    ("otro", "Otro motivo"),
]

MOTIVOS_REAGENDA = [
    ("clima", "Condiciones climáticas desfavorables"),
    ("via_cerrada", "Derrumbes o vías cerradas"),
    ("mecanico", "Problemas mecánicos"),
    ("preparacion", "Retrasos en la preparación"),
    ("operativo", "Inconvenientes operativos"),
    ("cliente", "Solicitud del cliente"),
    ("otro", "Otro motivo"),
]


class TransporteSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        instance = getattr(value, "instance", None)
        if isinstance(instance, Conductor):
            option["attrs"].update({
                "data-nombre": instance.usuario.nombre_mostrar,
                "data-documento": instance.usuario.documento,
                "data-vehiculo-activo": instance.vehiculo_activo_id or "",
                "data-vehiculo-reservado": instance.vehiculo_reservado_id or "",
            })
        elif isinstance(instance, Vehiculo):
            option["attrs"].update({
                "data-nombre": instance.placa,
                "data-documento": f"{instance.tipo_vehiculo} · {instance.capacidad_carga:g} t",
                "data-conductor": instance.conductor_actual_id or "",
                "data-capacidad": str(instance.capacidad_carga),
                "data-estado": instance.estado,
                "data-en-uso": "1" if instance.tiene_entrega_activa else "",
            })
        return option


class ConductorTransporteField(forms.ModelChoiceField):
    def label_from_instance(self, conductor):
        return f"{conductor.usuario.nombre_mostrar} · {conductor.usuario.documento}"


class ReasignarRecursosForm(StrictForm):
    peso_toneladas = forms.DecimalField(
        required=False, min_value=Decimal("0.001"), decimal_places=3, max_digits=10,
        label="Peso total de la carga (t)",
        widget=forms.NumberInput(attrs={"class": "form-control", "placeholder": "Ej. 1.5"}),
    )
    conductor = ConductorTransporteField(
        queryset=Conductor.objects.none(), required=False, label="Nuevo conductor",
        empty_label="Conservar conductor actual",
        widget=TransporteSelect(attrs={"class": "form-select", "data-app-select": "", "data-search-placeholder": "Buscar nombre o documento"}),
    )
    vehiculo = forms.ModelChoiceField(
        queryset=Vehiculo.objects.none(), required=False, label="Nuevo vehículo",
        empty_label="Conservar vehículo actual",
        widget=TransporteSelect(attrs={"class": "form-select", "data-app-select": "", "data-search-placeholder": "Buscar por placa"}),
    )
    motivo = forms.ChoiceField(choices=MOTIVOS_REASIGNACION, label="Motivo", widget=forms.Select(attrs={"class": "form-select"}))
    detalle_motivo = forms.CharField(
        required=False, label="Descripción del motivo",
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "maxlength": 1000}),
    )

    def __init__(self, *args, entrega=None, **kwargs):
        super().__init__(*args, **kwargs)
        from .services import peso_pedido_toneladas, priorizar_vehiculo_habitual

        alias = entrega._state.db if entrega else None
        self.peso_calculado = peso_pedido_toneladas(entrega.pedido) if entrega else None
        if self.peso_calculado is not None:
            self.fields["peso_toneladas"].initial = self.peso_calculado
            self.fields["peso_toneladas"].disabled = True
        reservas = ConductorVehiculo.objects.using(alias).filter(fecha_fin__isnull=True)
        activas = Entrega.objects.using(alias).filter(
            estado__in=("pendiente", "en_ruta"), vehiculo_id__isnull=False
        ).exclude(pedido__estado__in=("entregado", "cancelado"))
        conductores = Conductor.objects.using(alias).filter(
            Q(estado="activo", usuario__is_active=True, usuario__estado="activo")
            | Q(pk=entrega.conductor_id if entrega else None)
        )
        conductores_con_vehiculo = conductores.select_related("usuario").annotate(
            vehiculo_activo_id=Subquery(priorizar_vehiculo_habitual(
                activas.filter(conductor_id=OuterRef("pk"))
            ).values("vehiculo_id")[:1]),
            vehiculo_reservado_id=Subquery(reservas.filter(conductor_id=OuterRef("pk"))
                .order_by("fecha_asignacion", "pk").values("vehiculo_id")[:1]),
        ).order_by("usuario__nombres", "usuario__apellidos")
        conductor_actual_id = entrega.conductor_id if entrega else None
        self.conductor_actual = conductores_con_vehiculo.filter(pk=conductor_actual_id).first()
        self.fields["conductor"].queryset = conductores_con_vehiculo.exclude(pk=conductor_actual_id)
        otras_entregas = activas.filter(vehiculo_id=OuterRef("pk"))
        if entrega:
            otras_entregas = otras_entregas.exclude(pk=entrega.pk)
        reservas_vehiculo = reservas.filter(vehiculo_id=OuterRef("pk"))
        self.fields["vehiculo"].queryset = Vehiculo.objects.using(alias).annotate(
            tiene_entrega_activa=Exists(otras_entregas),
            conductor_actual_id=Coalesce(
                Subquery(otras_entregas.filter(conductor_id__isnull=False).order_by("pk").values("conductor_id")[:1]),
                Subquery(reservas_vehiculo.order_by("pk").values("conductor_id")[:1]),
            ),
        ).filter(
            Q(estado="disponible", capacidad_carga__gte=5, tiene_entrega_activa=False, conductor_actual_id__isnull=True)
            | Q(estado__in=("disponible", "en_ruta"), conductor_actual_id__in=conductores.values("pk"))
            | Q(pk=entrega.vehiculo_id if entrega else None)
        ).order_by("placa")

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("motivo") == "emergencia_carga":
            if not cleaned.get("peso_toneladas"):
                self.add_error("peso_toneladas", "Indica el peso total verificado en toneladas.")
            if not cleaned.get("vehiculo"):
                self.add_error("vehiculo", "Selecciona un vehículo de mayor capacidad.")
        if cleaned.get("motivo") == "otro" and not (cleaned.get("detalle_motivo") or "").strip():
            self.add_error("detalle_motivo", "Describe el motivo de la reasignación.")
        if not cleaned.get("conductor") and not cleaned.get("vehiculo"):
            self.add_error(None, "Selecciona al menos un recurso para reasignar.")
        return cleaned


class ReagendarEntregaForm(StrictForm):
    fecha_entrega_programada = forms.DateTimeField(
        label="Nueva fecha y hora", input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(format="%Y-%m-%dT%H:%M", attrs={"type": "datetime-local", "class": "form-control"}),
    )
    motivo = forms.ChoiceField(choices=MOTIVOS_REAGENDA, label="Motivo", widget=forms.Select(attrs={"class": "form-select"}))
    detalle_motivo = forms.CharField(
        required=False, label="Descripción del motivo",
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 2, "maxlength": 1000}),
    )

    def clean(self):
        cleaned = super().clean()
        fecha = cleaned.get("fecha_entrega_programada")
        if fecha and fecha <= timezone.now():
            self.add_error("fecha_entrega_programada", "La nueva fecha debe ser futura.")
        if cleaned.get("motivo") == "otro" and not (cleaned.get("detalle_motivo") or "").strip():
            self.add_error("detalle_motivo", "Describe el motivo del reagendamiento.")
        return cleaned


class NovedadForm(StrictModelForm):
    class Meta:
        model = Novedad
        fields = ("tipo", "descripcion", "solucion", "evidencia")
        widgets = {
            "tipo": forms.Select(attrs={"class": "form-select form-select-lg"}),
            "descripcion": forms.Textarea(attrs={"class": "form-control", "rows": 5, "maxlength": 5000}),
            "solucion": forms.Textarea(attrs={"class": "form-control", "rows": 3, "maxlength": 3000}),
            "evidencia": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/*"}),
        }
        labels = {
            "tipo": "Tipo de novedad",
            "descripcion": "Descripción detallada",
            "solucion": "Acción o solución aplicada",
            "evidencia": "Evidencia fotográfica (opcional)",
        }
        help_texts = {"evidencia": "Imagen de hasta 5 MB."}

    def __init__(self, *args, rol=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.rol = rol or "admin"
        grupos = Novedad.get_grupos_tipos_por_rol(self.rol)
        self.fields["tipo"].choices = [("", "Selecciona una opción..."), *grupos]

        if self.rol == "conductor":
            self.fields["tipo"].label = "Tipo de novedad o queja en ruta"
            self.fields["descripcion"].label = "Detalle de lo ocurrido en ruta o con el cliente"
            self.fields["descripcion"].widget.attrs["placeholder"] = (
                "Describe qué ocurrió en ruta o en el punto de entrega, detalles del incidente o queja..."
            )
            self.fields["solucion"].required = False
            self.fields["solucion"].label = "Acción inmediata tomada en ruta (opcional)"
            self.fields["solucion"].widget.attrs["placeholder"] = (
                "Ej: Se esperó 20 min, se contactó al cliente, se tomó vía alterna..."
            )
            self.fields["evidencia"].label = "Evidencia fotográfica en sitio (opcional)"
        elif self.rol == "cliente":
            self.fields["tipo"].label = "Motivo de tu novedad o queja"
            self.fields["descripcion"].label = "Cuéntanos qué ocurrió con tu pedido"
            self.fields["descripcion"].widget.attrs["placeholder"] = (
                "Indícanos qué materiales presentaron problema, qué ocurrió en la entrega o el motivo de tu queja..."
            )
            self.fields["evidencia"].label = "Foto del pedido o entrega (opcional)"
            self.fields.pop("solucion", None)
        else:
            self.fields["solucion"].required = False
            self.fields["descripcion"].widget.attrs["placeholder"] = (
                "Describe la incidencia operativa o reporte registrado..."
            )
            self.fields["solucion"].widget.attrs["placeholder"] = (
                "Acción correctiva o solución aplicada (opcional)..."
            )

    def clean_tipo(self):
        tipo = self.cleaned_data.get("tipo")
        permitidos = Novedad.TIPOS_PERMITIDOS_POR_ROL.get(
            self.rol, Novedad.TIPOS_PERMITIDOS_POR_ROL["admin"]
        )
        if tipo and tipo not in permitidos:
            raise ValidationError("El tipo de novedad seleccionado no corresponde a tu rol.")
        return tipo

    def clean_evidencia(self):
        archivo = self.cleaned_data.get("evidencia")
        if archivo and archivo.size > 5 * 1024 * 1024:
            raise ValidationError("La imagen no puede superar 5 MB.")
        return archivo
