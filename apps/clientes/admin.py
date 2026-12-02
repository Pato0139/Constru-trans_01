from django.contrib import admin

from .models import Cliente


@admin.register(Cliente)
class ClienteAdmin(admin.ModelAdmin):
    list_display = (
        "usuario",
        "direccion",
        "tipo_cliente",
        "nombre_empresa",
        "nit",
        "gasto_acumulado",
    )
    list_filter = ("tipo_cliente", "fecha_registro")
    search_fields = (
        "usuario__nombres",
        "usuario__apellidos",
        "usuario__documento",
        "nombre_empresa",
        "nit",
        "direccion",
        "contacto_alternativo",
        "observaciones",
    )
    readonly_fields = ("fecha_registro",)
    list_select_related = ("usuario",)
