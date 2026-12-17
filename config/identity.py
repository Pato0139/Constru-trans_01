"""Normalización compartida para comparar identidades sin alterar su presentación."""

import unicodedata

from django.core.exceptions import ValidationError
from django.db import router


def normalize_name(value: str) -> str:
    """Compara nombres ignorando tildes, mayúsculas y espacios redundantes."""
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return " ".join(value.split())


def normalize_code(value: str) -> str:
    """Normaliza códigos sin borrar separadores que pueden ser significativos."""
    return " ".join(str(value or "").strip().upper().split())


def normalize_compact_identifier(value: str) -> str:
    """Para documentos, NIT, placas y licencias: conserva solo letras y números."""
    return "".join(char for char in normalize_name(value) if char.isalnum()).upper()


def validate_normalized_unique(instance, normalized_field, *, scope_fields=(), error_field=None, label=None):
    """Validación de aplicación; la restricción UNIQUE correspondiente resuelve concurrencia."""
    value = getattr(instance, normalized_field, None)
    if value in (None, ""):
        return
    alias = instance._state.db or router.db_for_write(type(instance), instance=instance)
    filters = {normalized_field: value}
    filters.update({field: getattr(instance, field) for field in scope_fields})
    matches = type(instance)._default_manager.using(alias).filter(**filters)
    if instance.pk is not None and not instance._state.adding:
        matches = matches.exclude(pk=instance.pk)
    if matches.exists():
        label = label or error_field or normalized_field
        raise ValidationError({error_field or normalized_field: f"Ya existe un registro con {label} equivalente."})
