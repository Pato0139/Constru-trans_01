from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router
from django.utils import timezone

from apps.usuarios.models import Usuario
from config.identity import normalize_code, normalize_name, validate_normalized_unique
from config.validators import texto_multilinea, texto_sin_simbolos

numeric_and_space_validator = []

# Estados posibles de un registro habilitable (productos y categorías)
ESTADOS_PRODUCTO = [("activo", "Activo"), ("inactivo", "Inactivo")]

# Marcas de materiales de construcción sugeridas en el formulario. El listado
# final combina estas con las marcas ya registradas en el catálogo.
MARCAS_MATERIAL = [
    "Acerías Paz del Río",
    "Argos",
    "Cemex",
    "Cemento Andino",
    "Corona",
    "Diamante",
    "Eternit",
    "Gerdau",
    "Gerfor",
    "Holcim",
    "Monalisa",
    "Pavco",
    "Pintuco",
    "Sika",
    "Superboard",
    "Tequendama",
    "Toxement",
    "Tumacro",
    "Wavin",
]


class Catalogo(models.Model):
    codigo_catalogo = models.CharField(max_length=20, primary_key=True, validators=[texto_sin_simbolos])
    nombre_empresa = models.CharField(max_length=30, validators=[texto_sin_simbolos])
    codigo_catalogo_normalizado = models.CharField(max_length=20, blank=True, default="", editable=False)
    nombre_empresa_normalizado = models.CharField(max_length=60, blank=True, default="", editable=False)
    activo = models.BooleanField(default=True)
    estado = models.CharField(max_length=10, choices=ESTADOS_PRODUCTO, default="activo")

    class Meta:
        db_table = "catalogo"
        constraints = [
            models.UniqueConstraint(fields=["codigo_catalogo_normalizado"], name="uq_catalogo_codigo_normalizado"),
            models.UniqueConstraint(fields=["nombre_empresa_normalizado"], name="uq_catalogo_nombre_normalizado"),
        ]

    def validar_nombre_unico(self, using=None):
        if not self.nombre_empresa:
            return
        if len(self.nombre_empresa) > 30:
            raise ValidationError({"nombre_empresa": "El nombre de la categoría admite máximo 30 caracteres."})
        if self._state.adding and len(self.codigo_catalogo or "") > 7:
            raise ValidationError({"codigo_catalogo": "El código de la categoría admite máximo 7 caracteres."})
        alias = using or router.db_for_write(type(self), instance=self)
        categorias = type(self).objects.using(alias)
        if not self._state.adding:
            categorias = categorias.exclude(pk=self.pk)
        nombre = normalize_name(self.nombre_empresa)
        if categorias.exclude(nombre_empresa_normalizado="").filter(nombre_empresa_normalizado=nombre).exists():
            raise ValidationError({"nombre_empresa": "Ya existe una categoría con este nombre (ignorando mayúsculas, tildes y espacios)."})

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.codigo_catalogo = normalize_code(self.codigo_catalogo)
        self.nombre_empresa = " ".join((self.nombre_empresa or "").split())
        self.codigo_catalogo_normalizado = normalize_code(self.codigo_catalogo)
        self.nombre_empresa_normalizado = normalize_name(self.nombre_empresa)
        validate_normalized_unique(
            self, "codigo_catalogo_normalizado", error_field="codigo_catalogo", label="ese código de categoría"
        )
        validate_normalized_unique(
            self, "nombre_empresa_normalizado", error_field="nombre_empresa", label="ese nombre de categoría"
        )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if any(
            any(c.isalpha() for c in palabra) and any(c.isdigit() for c in palabra)
            for palabra in (self.nombre_empresa or "").split()
        ):
            raise ValidationError({
                "nombre_empresa": "Separa las palabras y los números con un espacio. Ejemplo: Acero grado 60.",
            })
        self.validar_nombre_unico()

    def __str__(self):
        return self.nombre_empresa


class UnidadMedida(models.Model):
    id_unidad = models.AutoField(primary_key=True)
    codigo = models.CharField(max_length=10, unique=True, db_index=True, validators=[texto_sin_simbolos])
    nombre = models.CharField(max_length=50, unique=True, validators=[texto_sin_simbolos])
    codigo_normalizado = models.CharField(max_length=10, blank=True, default="", editable=False)
    nombre_normalizado = models.CharField(max_length=100, blank=True, default="", editable=False)
    abreviatura = models.CharField(max_length=10, validators=[texto_sin_simbolos])
    descripcion = models.TextField(blank=True, validators=[texto_multilinea])

    activa = models.BooleanField(default=True)
    orden = models.PositiveIntegerField(default=0, help_text="Para ordenar en select")
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "unidad_medida"
        verbose_name = "Unidad de Medida"
        verbose_name_plural = "Unidades de Medida"
        ordering = ["orden", "nombre"]
        constraints = [
            models.UniqueConstraint(fields=["codigo_normalizado"], name="uq_unidad_codigo_normalizado"),
            models.UniqueConstraint(fields=["nombre_normalizado"], name="uq_unidad_nombre_normalizado"),
        ]

    def clean(self):
        super().clean()
        self.codigo_normalizado = normalize_code(self.codigo)
        self.nombre_normalizado = normalize_name(self.nombre)
        validate_normalized_unique(self, "codigo_normalizado", error_field="codigo", label="ese código de unidad")
        validate_normalized_unique(self, "nombre_normalizado", error_field="nombre", label="ese nombre de unidad")

    def save(self, *args, **kwargs):
        self.codigo_normalizado = normalize_code(self.codigo)
        self.nombre_normalizado = normalize_name(self.nombre)
        validate_normalized_unique(self, "codigo_normalizado", error_field="codigo", label="ese código de unidad")
        validate_normalized_unique(self, "nombre_normalizado", error_field="nombre", label="ese nombre de unidad")
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            if "codigo" in update_fields:
                update_fields.add("codigo_normalizado")
            if "nombre" in update_fields:
                update_fields.add("nombre_normalizado")
            kwargs["update_fields"] = update_fields
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} ({self.abreviatura})"

    @property
    def id(self):
        return self.id_unidad


class Marca(models.Model):
    nombre = models.CharField(max_length=100, unique=True, validators=[texto_sin_simbolos])
    nombre_normalizado = models.CharField(max_length=200, blank=True, default="", editable=False)
    activo = models.BooleanField(default=True)
    estado = models.CharField(
        max_length=20,
        choices=ESTADOS_PRODUCTO,
        default="activo",
    )

    class Meta:
        db_table = "marca"
        ordering = ["nombre"]
        verbose_name = "Marca"
        verbose_name_plural = "Marcas"
        constraints = [models.UniqueConstraint(fields=["nombre_normalizado"], name="uq_marca_nombre_normalizado")]

    def clean(self):
        super().clean()
        self.nombre_normalizado = normalize_name(self.nombre)
        validate_normalized_unique(self, "nombre_normalizado", error_field="nombre", label="esa marca")

    def save(self, *args, **kwargs):
        self.nombre_normalizado = normalize_name(self.nombre)
        validate_normalized_unique(self, "nombre_normalizado", error_field="nombre", label="esa marca")
        if kwargs.get("update_fields") is not None and "nombre" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"nombre_normalizado"}
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre


class MaterialConstruccion(models.Model):
    cod_material = models.AutoField(primary_key=True)
    catalogo = models.ForeignKey(
        Catalogo, on_delete=models.SET_NULL, null=True, blank=True, related_name="materiales"
    )
    marca = models.ForeignKey(
        Marca,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="materiales",
    )
    nombre = models.CharField(max_length=100, validators=[texto_sin_simbolos])
    nombre_normalizado = models.CharField(max_length=200, blank=True, default="", editable=False)
    unidad_medida = models.ForeignKey(
        UnidadMedida,
        on_delete=models.PROTECT,
        related_name="materiales",
        help_text="Seleccione una unidad de medida estándar",
    )
    descripcion = models.TextField(validators=[texto_multilinea])
    precio_referencia = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(0.01), MaxValueValidator(9999999999.99)],
    )
    stock = models.IntegerField(
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100000)],
        help_text="Cantidad disponible (se sincroniza con el registro de Stock)",
    )
    estado = models.CharField(
        max_length=20,
        choices=ESTADOS_PRODUCTO,
        default="activo",
        help_text="Estado del producto en el catálogo",
    )
    activo = models.BooleanField(
        default=True, help_text="Indica si el material está disponible para uso"
    )
    sincronizado = models.BooleanField(default=False)

    class Meta:
        db_table = "material_construccion"
        verbose_name = "Material de Construcción"
        verbose_name_plural = "Materiales de Construcción"
        permissions = (("gestionar_inventario", "Puede gestionar inventario"),)
        constraints = [
            models.UniqueConstraint(
                fields=["catalogo", "marca", "unidad_medida", "nombre_normalizado"],
                condition=models.Q(catalogo__isnull=False, marca__isnull=False),
                name="uq_material_identidad_cat_marca",
            ),
            models.UniqueConstraint(
                fields=["catalogo", "unidad_medida", "nombre_normalizado"],
                condition=models.Q(catalogo__isnull=False, marca__isnull=True),
                name="uq_material_identidad_cat_sin_marca",
            ),
            models.UniqueConstraint(
                fields=["marca", "unidad_medida", "nombre_normalizado"],
                condition=models.Q(catalogo__isnull=True, marca__isnull=False),
                name="uq_material_identidad_sin_cat_marca",
            ),
            models.UniqueConstraint(
                fields=["unidad_medida", "nombre_normalizado"],
                condition=models.Q(catalogo__isnull=True, marca__isnull=True),
                name="uq_material_identidad_sin_cat_marca_sin",
            ),
            models.CheckConstraint(
                check=models.Q(precio_referencia__gte=0),
                name="chk_material_precio_referencia_gte_0",
            ),
        ]

    def __str__(self):
        return self.nombre

    def clean(self):
        super().clean()
        self.nombre_normalizado = normalize_name(self.nombre)
        if not getattr(self, "_skip_normalized_identity_validation", False):
            validate_normalized_unique(
                self, "nombre_normalizado", scope_fields=("catalogo", "marca", "unidad_medida"),
                error_field="nombre", label="ese material en la categoría, marca y unidad seleccionadas",
            )

    def save(self, *args, **kwargs):
        # El campo 'activo' queda como espejo de 'estado' para compatibilidad
        # con el código existente que todavía lee el booleano.
        self.activo = self.estado == "activo"
        self.nombre_normalizado = normalize_name(self.nombre)
        validate_normalized_unique(
            self, "nombre_normalizado", scope_fields=("catalogo", "marca", "unidad_medida"),
            error_field="nombre", label="ese material en la categoría, marca y unidad seleccionadas",
        )
        if kwargs.get("update_fields") is not None:
            update_fields = set(kwargs["update_fields"])
            if "nombre" in update_fields:
                update_fields.add("nombre_normalizado")
            kwargs["update_fields"] = update_fields
        super().save(*args, **kwargs)

    @property
    def id(self):
        return self.cod_material

    @property
    def precio(self):
        return self.precio_referencia

    @precio.setter
    def precio(self, value):
        self.precio_referencia = value

    @property
    def tipo(self):
        return self.catalogo.nombre_empresa if self.catalogo else ""


Material = MaterialConstruccion


class HistorialPrecioMaterial(models.Model):
    material = models.ForeignKey(
        MaterialConstruccion, on_delete=models.CASCADE, related_name="historial_precios"
    )
    precio_anterior = models.DecimalField(max_digits=12, decimal_places=2)
    precio_nuevo = models.DecimalField(max_digits=12, decimal_places=2)
    fecha_cambio = models.DateTimeField(auto_now_add=True)
    usuario = models.ForeignKey(
        Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name="cambios_precios"
    )
    observaciones = models.TextField(
        blank=True, help_text="Detalles o razones del cambio de precio", validators=[texto_multilinea]
    )
    mes = models.IntegerField(editable=False)
    año = models.IntegerField(editable=False)

    class Meta:
        db_table = "historial_precio_material"
        ordering = ["-fecha_cambio"]
        verbose_name = "Historial de Precio"
        verbose_name_plural = "Historial de Precios"

    def __str__(self):
        return f"{self.material.nombre} - {self.fecha_cambio.strftime('%d/%m/%Y')}"

    def save(self, *args, **kwargs):
        fecha = self.fecha_cambio or timezone.now()
        if not self.mes:
            self.mes = fecha.month
        if not self.año:
            self.año = fecha.year
        super().save(*args, **kwargs)


class Stock(models.Model):
    material = models.OneToOneField(
        MaterialConstruccion, on_delete=models.CASCADE, primary_key=True, related_name="stock_info"
    )
    cantidad_actual = models.IntegerField(
        default=0, validators=[MinValueValidator(0), MaxValueValidator(100000)]
    )
    stock_minimo = models.IntegerField(default=0, validators=[MinValueValidator(0)])
    ubicacion = models.CharField(max_length=120, blank=True, default="", validators=[texto_sin_simbolos])
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "stock"
        constraints = [
            models.CheckConstraint(
                check=models.Q(cantidad_actual__gte=0),
                name="chk_stock_cantidad_actual_gte_0",
            ),
            models.CheckConstraint(
                check=models.Q(stock_minimo__gte=0),
                name="chk_stock_minimo_gte_0",
            ),
        ]

    def __str__(self):
        return f"Stock {self.material.nombre}: {self.cantidad_actual}"

    @property
    def id(self):
        return self.material.cod_material

    @property
    def cantidad(self):
        return self.cantidad_actual

    @property
    def ultima_actualizacion(self):
        return self.fecha_actualizacion


from .conteos import ConteoItem, SesionConteo
from .lotes import LoteMaterial
from .movimientos import MovimientoInventario
