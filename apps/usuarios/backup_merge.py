"""Combina los datos operativos de un respaldo remoto con SQLite."""

import json
import re
import zipfile
from pathlib import PurePosixPath

from django.apps import apps
from django.db import connections, transaction

from apps.usuarios.backup_restore import MAX_BYTES
from config.sync_local import MODELOS_SINCRONIZABLES

MEMBER = re.compile(r"([a-z_]+)_remota_(\d{8}_\d{6})\.json")
IDENTIDADES = {
    "compras.proveedor": ("nit",),
    "usuarios.usuario": ("tipo_documento", "documento"),
}


def _registros_remotos(upload):
    if upload.size > MAX_BYTES:
        raise ValueError("La copia supera el límite de 128 MB.")
    allowed = {label.lower() for label in MODELOS_SINCRONIZABLES}
    records = {}
    with zipfile.ZipFile(upload) as archive:
        members = [
            (info, match)
            for info in archive.infolist()
            if (match := MEMBER.fullmatch(PurePosixPath(info.filename).name))
        ]
        if not members:
            raise ValueError("El ZIP no contiene exportaciones remotas por aplicación.")
        tags = {match[2] for _, match in members}
        if len(tags) != 1 or sum(info.file_size for info, _ in members) > MAX_BYTES:
            raise ValueError("El ZIP mezcla respaldos o supera el límite de datos.")
        for info, match in members:
            raw = archive.read(info)
            try:
                rows = json.loads(raw)
            except UnicodeDecodeError:
                # Versiones anteriores en Windows exportaban con la codificación local.
                rows = json.loads(raw.decode("cp1252"))
            if not isinstance(rows, list):
                raise ValueError("El ZIP contiene una exportación no válida.")
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("La exportación contiene un registro no válido.")
                label = row.get("model")
                if not isinstance(label, str) or not label.startswith(match[1] + "."):
                    raise ValueError("La exportación contiene un modelo inesperado.")
                if label not in allowed:
                    continue
                fields = row.get("fields")
                pk = row.get("pk")
                if not isinstance(fields, dict) or pk is None:
                    raise ValueError("La exportación contiene un registro sin clave o datos.")
                primary_keys = records.setdefault(label, {})
                if pk in primary_keys:
                    raise ValueError("La exportación contiene claves repetidas.")
                primary_keys[pk] = fields
    if not records:
        raise ValueError("No se encontraron datos operativos para combinar.")
    return records


def contar_registros_respaldo_remoto(upload):
    """Revisa la estructura del ZIP sin escribir en la base de datos."""
    return sum(map(len, _registros_remotos(upload).values()))


def combinar_respaldo_remoto(upload, *, using="default"):
    """Actualiza por clave primaria, conserva filas exclusivas de local y valida las FK."""
    records = _registros_remotos(upload)
    connection = connections[using]
    if connection.vendor != "sqlite":
        raise ValueError("La combinación solo está disponible para SQLite.")

    quote = connection.ops.quote_name
    changed = skipped = 0
    with transaction.atomic(using=using), connection.cursor() as cursor:
        equivalencias = {}
        for label, keys in IDENTIDADES.items():
            model = apps.get_model(label)
            local = {
                tuple(row[:-1]): row[-1]
                for row in model._base_manager.using(using).values_list(*keys, "pk")
            }
            occupied = set(local.values())
            remote = records.get(label, {})
            next_pk = max(occupied.union(remote), default=0) + 1
            mapping = {}
            for pk, values in remote.items():
                identity = tuple(values.get(key) for key in keys)
                if not all(identity):
                    raise ValueError(f"Falta el identificador de {label} en la copia.")
                target = local.get(identity, pk)
                if identity not in local and target in occupied:
                    target = next_pk
                    next_pk += 1
                mapping[pk] = target
            if len(set(mapping.values())) != len(mapping):
                raise ValueError(f"La copia repite identidades de {label}.")
            equivalencias[label] = mapping

        pending = records
        while pending:
            deferred = {}
            for label in MODELOS_SINCRONIZABLES:
                rows = pending.get(label.lower())
                if not rows:
                    continue
                model = apps.get_model(label)
                fields = [field for field in model._meta.concrete_fields if not field.primary_key]
                names = [quote(field.column) for field in fields]
                pk_field = model._meta.pk
                pk_column = quote(pk_field.column)
                table = quote(model._meta.db_table)
                assignments = ", ".join(f"{name}=excluded.{name}" for name in names)
                differences = " OR ".join(f"{table}.{name} IS NOT excluded.{name}" for name in names)
                columns = ", ".join([pk_column, *names])
                placeholders = ", ".join(["%s"] * (len(fields) + 1))
                sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders}) ON CONFLICT ({pk_column}) "
                sql += f"DO UPDATE SET {assignments} WHERE {differences}" if names else "DO NOTHING"
                for pk, values in rows.items():
                    params = [pk_field.to_python(equivalencias.get(label.lower(), {}).get(pk, pk))]
                    missing_parent = False
                    for field in fields:
                        if field.name == "sincronizado":
                            value = True
                        elif field.name in values:
                            converter = field.target_field if field.is_relation else field
                            value = converter.to_python(values[field.name])
                            if field.is_relation and converter.primary_key:
                                related_label = field.related_model._meta.label_lower
                                mapping = equivalencias.get(related_label, {})
                                if value is not None and related_label in IDENTIDADES and value not in mapping:
                                    missing_parent = True
                                if value is not None and value in deferred.get(related_label, {}):
                                    missing_parent = True
                                value = mapping.get(value, value)
                                if value is not None and not field.related_model._base_manager.using(using).filter(pk=value).exists():
                                    missing_parent = True
                        else:
                            raise ValueError(f"Falta {label}.{field.name} en la copia.")
                        params.append(field.get_db_prep_save(value, connection))
                    if missing_parent:
                        deferred.setdefault(label.lower(), {})[pk] = values
                        continue
                    cursor.execute(sql, params)
                    changed += cursor.rowcount
            if deferred == pending:
                skipped = sum(len(rows) for rows in deferred.values())
                break
            pending = deferred
        connection.check_constraints()
    return changed, skipped
