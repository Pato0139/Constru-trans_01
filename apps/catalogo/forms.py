from decimal import Decimal
from difflib import SequenceMatcher

from django import forms
from django.conf import settings
from django.db import connections, router, transaction

from apps.compras.models import Proveedor
from config.forms_base import StrictModelForm
from config.validators import texto_sin_simbolos
from config.identity import normalize_name

from .models import (
    ESTADOS_PRODUCTO,
    MARCAS_MATERIAL,
    Catalogo,
    Marca,
    MaterialConstruccion,
    Stock,
    UnidadMedida,
)


class FiltrosMaterialForm(forms.Form):
    ESTADOS_STOCK = [
        ("agotado", "Sin stock"),
        ("bajo", "Stock bajo"),
        ("disponible", "Stock disponible"),
    ]
    marca = forms.CharField(required=False, max_length=100)
    estado = forms.ChoiceField(choices=ESTADOS_PRODUCTO, required=False)
    stock = forms.ChoiceField(choices=ESTADOS_STOCK, required=False)
    precio_min = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2)
    precio_max = forms.DecimalField(required=False, min_value=0, max_digits=12, decimal_places=2)

    def clean(self):
        datos = super().clean()
        minimo, maximo = datos.get("precio_min"), datos.get("precio_max")
        if maximo and maximo % 1000 == 0:
            maximo += Decimal("999.99")
            datos["precio_max"] = maximo
        if minimo is not None and maximo is not None and minimo > maximo:
            self.add_error("precio_max", "El precio máximo debe ser igual o mayor que el mínimo.")
        return datos


class MaterialForm(StrictModelForm):
    campos_extra_permitidos = {"confirmar_similitud"}

    tipo = forms.ModelChoiceField(
        queryset=Catalogo.objects.all().order_by("nombre_empresa"),
        required=False,
        label="Tipo de Material",
        empty_label="-- Seleccione un tipo --",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )
    marca_nombre = forms.ChoiceField(
        required=False,
        label="Marca",
        choices=[],  # se completan en __init__ con las marcas permitidas
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )
    estado = forms.ChoiceField(
        choices=ESTADOS_PRODUCTO,
        required=False,
        label="Estado",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            }
        ),
    )
    stock = forms.IntegerField(
        required=False,
        min_value=0,
        label="Stock actual",
        widget=forms.NumberInput(
            attrs={
                "class": "form-control numeric-only",
                "min": 0,
                "step": 1,
                "placeholder": "0",
            }
        ),
    )
    stock_minimo = forms.IntegerField(
        required=True,
        min_value=0,
        label="Stock mínimo para alerta",
        widget=forms.NumberInput(
            attrs={
                "class": "form-control numeric-only",
                "min": 0,
                "step": 1,
                "placeholder": "Configura el mínimo de este material",
            }
        ),
        help_text="Se generará una alerta cuando las existencias sean iguales o inferiores a esta cantidad.",
    )
    ubicacion = forms.CharField(
        required=False,
        label="Ubicación en bodega",
        validators=[texto_sin_simbolos],
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Ej: Almacén 1",
                "pattern": r"[A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ\s\-#\/.,°]*",
                "title": "Sin símbolos (solo letras, números y - # / . , )",
                "oninput": r"this.value = this.value.replace(/[^A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ\s\-#\/.,°]/g, '')",
            }
        ),
    )

    class Meta:
        model = MaterialConstruccion
        fields = ["nombre", "unidad_medida", "descripcion", "precio_referencia"]
        widgets = {
            "nombre": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej: Cemento Gris",
                }
            ),
            "unidad_medida": forms.Select(
                attrs={
                    "class": "form-select",
                }
            ),
            "descripcion": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Descripción detallada...",
                }
            ),
            "precio_referencia": forms.TextInput(
                attrs={
                    "class": "form-control decimal-only",
                    "inputmode": "decimal",
                    "placeholder": "0.00",
                }
            ),
        }

    def __init__(self, *args, using=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.similitudes = []
        self.using = using or self.instance._state.db or router.db_for_write(MaterialConstruccion)
        self.fields["tipo"].queryset = self.fields["tipo"].queryset.using(self.using)

        self.fields["unidad_medida"].queryset = UnidadMedida.objects.using(self.using).filter(activa=True).order_by(
            "orden", "nombre"
        )
        self.fields["unidad_medida"].empty_label = "-- Seleccione una unidad --"

        self.fields["marca_nombre"].choices = self._marca_choices()

        if self.instance and self.instance.pk and self.instance.catalogo:
            self.fields["tipo"].initial = self.instance.catalogo
        if self.instance and self.instance.pk and self.instance.marca:
            self.fields["marca_nombre"].initial = self.instance.marca.nombre
        if self.instance and self.instance.pk:
            self.fields["estado"].initial = self.instance.estado
            try:
                stock = self.instance.stock_info
                self.fields["stock"].initial = stock.cantidad_actual
                self.fields["stock_minimo"].initial = stock.stock_minimo
                self.fields["ubicacion"].initial = stock.ubicacion
            except Stock.DoesNotExist:
                self.fields["stock"].initial = 0

    def _marca_choices(self):
        """Lista de marcas permitidas: sugeridas + las ya registradas en el catálogo."""
        nombres = set(MARCAS_MATERIAL)
        nombres.update(Marca.objects.using(self.using).values_list("nombre", flat=True))
        if self.instance and self.instance.pk and self.instance.marca_id:
            nombres.add(self.instance.marca.nombre)
        opciones = [(nombre, nombre) for nombre in sorted(nombres, key=str.lower)]
        return [("", "-- Seleccione una marca --")] + opciones

    def clean_nombre(self):
        nombre = self.cleaned_data.get("nombre", "").strip()
        if not nombre:
            raise forms.ValidationError("El nombre del material es obligatorio.")
        return nombre

    def clean_precio_referencia(self):
        precio = self.cleaned_data.get("precio_referencia")
        if precio is not None and precio < 0:
            raise forms.ValidationError("El precio no puede ser negativo.")
        return precio

    def clean_stock(self):
        stock = self.cleaned_data.get("stock")
        if stock is not None and stock < 0:
            raise forms.ValidationError("El stock no puede ser negativo.")
        return stock

    def clean(self):
        datos = super().clean()
        nombre = datos.get("nombre")
        unidad = datos.get("unidad_medida")
        tipo = datos.get("tipo")
        marca_nombre = datos.get("marca_nombre") or ""
        if not nombre or not unidad:
            return datos

        nombre_norm = normalize_name(nombre)
        marca = None
        if marca_nombre:
            marca = Marca.objects.using(self.using).filter(
                nombre_normalizado=normalize_name(marca_nombre)
            ).first()
        self.instance.catalogo = tipo
        self.instance.marca = marca
        if marca_nombre and marca is None:
            # La marca sugerida se crea al guardar; no equivale a un material sin marca.
            self.instance._skip_normalized_identity_validation = True

        existentes = MaterialConstruccion.objects.using(self.using).filter(
            unidad_medida_id=unidad.pk,
            nombre_normalizado=nombre_norm,
        )
        existentes = existentes.filter(catalogo_id=tipo.pk) if tipo else existentes.filter(catalogo__isnull=True)
        if marca:
            existentes = existentes.filter(marca_id=marca.pk)
        elif marca_nombre:
            existentes = existentes.none()
        else:
            existentes = existentes.filter(marca__isnull=True)
        if self.instance.pk:
            existentes = existentes.exclude(pk=self.instance.pk)
        if existentes.exists():
            self.add_error("nombre", "Ya existe un material con ese nombre dentro de la misma categoría, marca y unidad.")
            return datos

        candidatos = MaterialConstruccion.objects.using(self.using).filter(
            unidad_medida_id=unidad.pk,
        )
        candidatos = candidatos.filter(catalogo_id=tipo.pk) if tipo else candidatos.filter(catalogo__isnull=True)
        if marca:
            candidatos = candidatos.filter(marca_id=marca.pk)
        elif marca_nombre:
            candidatos = candidatos.none()
        else:
            candidatos = candidatos.filter(marca__isnull=True)
        if self.instance.pk:
            candidatos = candidatos.exclude(pk=self.instance.pk)
        threshold = max(0.0, min(1.0, float(getattr(settings, "DUPLICADOS_SIMILITUD_UMBRAL", 0.78))))
        for pk, nombre_existente in candidatos.values_list("pk", "nombre"):
            existente_norm = normalize_name(nombre_existente)
            similarity = SequenceMatcher(None, nombre_norm, existente_norm).ratio()
            prefix_match = any(
                len(a) >= 6 and len(b) >= 6 and (a.startswith(b) or b.startswith(a))
                for a in nombre_norm.split() for b in existente_norm.split()
            )
            if similarity >= threshold or prefix_match:
                self.similitudes.append({"id": pk, "nombre": nombre_existente})
        return datos

    def save(self, commit=True):
        material = super().save(commit=False)
        tipo = self.cleaned_data.get("tipo")
        material.catalogo = tipo

        marca_nombre = self.cleaned_data.get("marca_nombre") or ""
        if marca_nombre:
            marcas = Marca.objects.using(self.using)
            marca = marcas.filter(nombre_normalizado=normalize_name(marca_nombre)).first()
            material.marca = marca or marcas.get_or_create(nombre=marca_nombre)[0]
        else:
            material.marca = None

        # Estado (columna del MER): si no se envía, queda 'activo'
        material.estado = self.cleaned_data.get("estado") or "activo"

        stock_value = self.cleaned_data.get("stock")
        if stock_value is not None:
            material.stock = stock_value

        if not commit:
            return material
        material.save(using=self.using)

        ubicacion = self.cleaned_data.get("ubicacion", "")

        minimo_value = self.cleaned_data["stock_minimo"]
        stock_obj, created = Stock.objects.using(self.using).get_or_create(
            material=material,
            defaults={
                "cantidad_actual": stock_value if stock_value is not None else 0,
                "stock_minimo": minimo_value,
                "ubicacion": ubicacion or "",
            },
        )
        update_fields = []
        if stock_value is not None:
            stock_obj.cantidad_actual = stock_value
            update_fields.append("cantidad_actual")
        if stock_obj.stock_minimo != minimo_value:
            stock_obj.stock_minimo = minimo_value
            update_fields.append("stock_minimo")
        if ubicacion:
            stock_obj.ubicacion = ubicacion
            update_fields.append("ubicacion")
        if not created and update_fields:
            stock_obj.save(using=self.using, update_fields=update_fields)

        return material


class NuevoMaterialForm(MaterialForm):
    proveedor = forms.ModelChoiceField(
        queryset=Proveedor.objects.none(),
        empty_label="Selecciona el proveedor",
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    costo_compra = forms.DecimalField(
        label="Costo de compra unitario", min_value=Decimal("0.01"), max_digits=12, decimal_places=2,
        widget=forms.NumberInput(attrs={"class": "form-control", "step": "0.01"}),
    )

    def __init__(self, *args, proveedor_origen=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["proveedor"].queryset = Proveedor.objects.using(self.using).filter(
            activo=True
        ).order_by("nombre_empresa")
        if proveedor_origen:
            self.initial.update(proveedor=proveedor_origen, stock=0)
            self.fields["proveedor"].disabled = True
            self.fields["stock"].disabled = True
            self.fields["stock"].help_text = "El stock aumenta cuando confirmes la entrada del proveedor."


class MarcaForm(StrictModelForm):
    nombre = forms.CharField(
        label="Nombre de la marca",
        max_length=10,
        help_text="Hasta 10 caracteres. Empieza con una letra o un número.",
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Ej.: Argos",
            "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
        }),
    )

    class Meta:
        model = Marca
        fields = ["nombre"]

    def clean_nombre(self):
        nombre = self.cleaned_data["nombre"]
        if not nombre[0].isalnum():
            raise forms.ValidationError("El nombre debe empezar con una letra o un número.")
        if Marca.objects.filter(nombre__iexact=nombre).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Ya existe una marca con este nombre.")
        return nombre


class UnidadMedidaForm(StrictModelForm):
    nombre = forms.CharField(
        label="Nombre de la Unidad",
        max_length=10,
        help_text="Hasta 10 caracteres.",
        widget=forms.TextInput(attrs={
            "class": "form-control",
            "placeholder": "Ej: Kilogramo",
            "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
        }),
    )

    class Meta:
        model = UnidadMedida
        fields = ["codigo", "nombre", "abreviatura"]
        labels = {
            "codigo": "Código de Unidad",
            "abreviatura": "Abreviatura",
        }
        widgets = {
            "codigo": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej: M3",
                    "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
                }
            ),
            "abreviatura": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej: m³",
                    "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
                }
            ),
        }

    def clean_codigo(self):
        codigo = self.cleaned_data.get("codigo")
        if codigo:
            codigo = codigo.strip().upper()
            if not self.instance.pk and UnidadMedida.objects.filter(codigo=codigo).exists():
                raise forms.ValidationError("Ya existe una unidad con este código.")
        return codigo

class CatalogoForm(StrictModelForm):
    campos_extra_permitidos = {"confirmar_similitud"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.similitudes = []
        if not self.instance._state.adding:
            self.fields["codigo_catalogo"].disabled = True
        else:
            self.fields["codigo_catalogo"].widget.attrs["maxlength"] = 7
        self.fields["nombre_empresa"].widget.attrs["maxlength"] = 30

    class Meta:
        model = Catalogo
        fields = ["codigo_catalogo", "nombre_empresa"]
        labels = {
            "codigo_catalogo": "Código Único del Tipo",
            "nombre_empresa": "Nombre del Tipo de Material",
        }
        widgets = {
            "codigo_catalogo": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej: TIPO-CEM",
                    "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
                }
            ),
            "nombre_empresa": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Ej: Cementos y Hormigón",
                    "style": "background: var(--color-surface) !important; color: var(--color-text) !important; border: 1px solid var(--color-border) !important;",
                }
            ),
        }

    def clean_codigo_catalogo(self):
        codigo = self.cleaned_data.get("codigo_catalogo")
        if codigo and self.instance._state.adding:
            codigo = codigo.strip().upper()
            if len(codigo) > 7:
                raise forms.ValidationError("El código debe tener máximo 7 caracteres.")
            alias = router.db_for_write(Catalogo, instance=self.instance)
            if Catalogo.objects.using(alias).filter(pk=codigo).exists():
                raise forms.ValidationError("Ya existe un tipo de material con este código.")
        return codigo

    def clean_nombre_empresa(self):
        nombre = " ".join((self.cleaned_data.get("nombre_empresa") or "").split())
        if not nombre:
            return nombre
        normalizado = normalize_name(nombre)
        umbral = max(0.0, min(1.0, float(getattr(settings, "DUPLICADOS_SIMILITUD_UMBRAL", 0.78))))
        alias = router.db_for_write(Catalogo, instance=self.instance)
        existentes = Catalogo.objects.using(alias)
        if self.instance.pk:
            existentes = existentes.exclude(pk=self.instance.pk)
        for codigo, nombre_existente in existentes.values_list("codigo_catalogo", "nombre_empresa"):
            nombre_existente_norm = normalize_name(nombre_existente)
            tokens_actual = normalizado.split()
            tokens_existentes = nombre_existente_norm.split()
            razon_similar = SequenceMatcher(None, normalizado, nombre_existente_norm).ratio() >= umbral
            razon_prefijo = any(
                len(token_a) >= 6 and len(token_b) >= 6
                and (token_a.startswith(token_b) or token_b.startswith(token_a))
                for token_a in tokens_actual for token_b in tokens_existentes
            )
            if nombre_existente_norm and (razon_similar or razon_prefijo):
                self.similitudes.append({"codigo": codigo, "nombre": nombre_existente})
        return nombre

    def save(self, commit=True):
        tipo = super().save(commit=False)
        if not commit:
            return tipo
        if len(tipo.nombre_empresa or "") > 30:
            raise forms.ValidationError({"nombre_empresa": "El nombre admite máximo 30 caracteres."})
        if tipo._state.adding and len(tipo.codigo_catalogo or "") > 7:
            raise forms.ValidationError({"codigo_catalogo": "El código admite máximo 7 caracteres."})
        alias = router.db_for_write(Catalogo, instance=tipo)
        conexion = connections[alias]
        with transaction.atomic(using=alias):
            if conexion.vendor == "postgresql":
                # Serializa la comprobación del nombre con otros cambios al catálogo.
                tabla = conexion.ops.quote_name(Catalogo._meta.db_table)
                with conexion.cursor() as cursor:
                    cursor.execute(f"LOCK TABLE {tabla} IN SHARE ROW EXCLUSIVE MODE")
            tipo.validar_nombre_unico(using=alias)
            if tipo._state.adding and Catalogo.objects.using(alias).filter(pk=tipo.pk).exists():
                raise forms.ValidationError({"codigo_catalogo": "Ya existe un tipo de material con este código."})
            tipo.save(using=alias, force_insert=tipo._state.adding)
            self.save_m2m()
        return tipo
