import unicodedata

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, router
from django.utils import timezone

from apps.usuarios.models import Usuario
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
    nombre_empresa = models.CharField(max_length=150, validators=[texto_sin_simbolos])
    activo = models.BooleanField(default=True)
    estado = models.CharField(max_length=10, choices=ESTADOS_PRODUCTO, default="activo")

    class Meta:
        db_table = "catalogo"

    def validar_nombre_unico(self, using=None):
        def clave(nombre):
            normalizado = unicodedata.normalize("NFD", nombre.casefold())
            sin_tildes = "".join(
                c for c in normalizado if not unicodedata.combining(c) or c == "\N{COMBINING TILDE}"
            )
            return " ".join(sin_tildes.split())

        if not self.nombre_empresa:
            return
        alias = using or router.db_for_write(type(self), instance=self)
        categorias = type(self).objects.using(alias)
        if not self._state.adding:
            categorias = categorias.exclude(pk=self.pk)
        nombre = clave(self.nombre_empresa)
        if any(clave(otro) == nombre for otro in categorias.values_list("nombre_empresa", flat=True).iterator()):
            raise ValidationError({"nombre_empresa": "Ya existe una categoría con este nombre."})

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

    def __str__(self):
        return f"{self.nombre} ({self.abreviatura})"

    @property
    def id(self):
        return self.id_unidad


class Marca(models.Model):
    nombre = models.CharField(max_length=100, unique=True, validators=[texto_sin_simbolos])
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
            models.CheckConstraint(
                check=models.Q(precio_referencia__gte=0),
                name="chk_material_precio_referencia_gte_0",
            ),
        ]

    def __str__(self):
        return self.nombre

    def save(self, *args, **kwargs):
        # El campo 'activo' queda como espejo de 'estado' para compatibilidad
        # con el código existente que todavía lee el booleano.
        self.activo = self.estado == "activo"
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
