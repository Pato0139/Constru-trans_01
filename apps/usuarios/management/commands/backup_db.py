"""Respaldo de la base de datos desmembrado por aplicación.

En lugar de generar un único volcado gigante de toda la base, se crea un archivo
por cada aplicación de Django (por ejemplo ``pedidos_..._...sql``,
``catalogo_..._.sql``). Así el respaldo es más liviano, se puede revisar/versionar
por separado y permite recuperar solo la aplicación que haga falta.
"""

import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from contextlib import closing
from io import TextIOWrapper
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management import BaseCommand, CommandError, call_command
from django.db import connections, router, transaction
from django.utils import timezone

from apps.usuarios.backup_restore import verificar_integridad_sqlite

# Aplicaciones de sistema cuyo contenido ya se excluye al exportar JSON.
APPS_SIN_JSON = {"contenttypes", "admin", "sessions"}

MODELOS_EXCLUIDOS_JSON = [
    "contenttypes",
    "auth.permission",
    "admin.logentry",
    "sessions.session",
]


def _registros_zip_neon():
    aplicaciones = [
        (app, None) for app in apps.get_app_configs() if app.label not in MODELOS_EXCLUIDOS_JSON
    ]
    for modelo in serializers.sort_dependencies(aplicaciones, allow_cycles=True):
        meta = modelo._meta
        if meta.proxy or meta.label_lower in MODELOS_EXCLUIDOS_JSON or not router.allow_migrate_model("default", modelo):
            continue
        foraneas = [
            field.name for field in meta.local_fields
            if field.many_to_one and hasattr(field.related_model, "natural_key")
        ]
        relaciones = [
            field.name for field in meta.local_many_to_many if field.remote_field.through._meta.auto_created
        ]
        relaciones += [
            f"{field.name}__content_type" for field in meta.local_many_to_many
            if field.name in relaciones and field.related_model._meta.label_lower == "auth.permission"
        ]
        registros = modelo._base_manager.using("default").order_by("pk")
        if foraneas:
            registros = registros.select_related(*foraneas)
        yield from registros.prefetch_related(*relaciones).iterator(chunk_size=1000)


def generar_zip_neon():
    """Exporta los datos de Django desde una sola instantánea de PostgreSQL."""
    archivo = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        with transaction.atomic(using="default"):
            with connections["default"].cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '15s'")
            with zipfile.ZipFile(archivo, "w", compression=zipfile.ZIP_DEFLATED) as zip_file:
                with zip_file.open("neon_datos.json", "w") as member:
                    with TextIOWrapper(member, encoding="utf-8") as stream:
                        serializers.serialize(
                            "json",
                            _registros_zip_neon(),
                            use_natural_foreign_keys=True,
                            stream=stream,
                        )
        archivo.seek(0)
    except BaseException:
        archivo.close()
        raise
    return archivo


def _apps_con_tablas():
    """Devuelve [(app_label, [tablas...]), ...] para las apps con modelos."""
    seleccion = []
    for config in apps.get_app_configs():
        tablas = []
        for modelo in config.get_models():
            meta = modelo._meta
            if meta.proxy or not meta.managed or meta.swapped:
                continue
            if meta.db_table not in tablas:
                tablas.append(meta.db_table)
        if tablas:
            seleccion.append((config.label, tablas))
    return seleccion


def _bases_unicas():
    """Evita respaldar dos veces la misma base (ej. ``default`` y ``local``)."""
    vistas = set()
    bases = []
    for alias, config in settings.DATABASES.items():
        clave = (
            config.get("ENGINE", ""),
            str(config.get("NAME", "")),
            config.get("HOST", ""),
            str(config.get("PORT", "")),
        )
        if clave in vistas:
            continue
        vistas.add(clave)
        bases.append((alias, config))
    return bases


def _url_postgres(db_config):
    """Obtiene la cadena de conexión de PostgreSQL para ``pg_dump``."""
    db_url = os.environ.get("DATABASE_URL")
    if db_url:
        return db_url

    user = db_config.get("USER")
    host = db_config.get("HOST")
    name = db_config.get("NAME")
    if not (user and host and name):
        return None

    password = db_config.get("PASSWORD")
    port = db_config.get("PORT")
    credenciales = f"{user}:{password}@" if password else f"{user}@"
    return f"postgresql://{credenciales}{host}:{port}/{name}"


def _dump_sql_por_app(db_url, etiqueta, timestamp, destino, log):
    """Genera un archivo SQL por aplicación usando ``pg_dump``."""
    creados = []
    for app_label, tablas in _apps_con_tablas():
        archivo = destino / f"{app_label}_{etiqueta}_{timestamp}.sql"
        comando = [
            "pg_dump",
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            db_url,
        ]
        comando += [f"--table={tabla}" for tabla in tablas]

        try:
            with open(archivo, "w", encoding="utf-8") as f:
                subprocess.run(comando, stdout=f, stderr=subprocess.PIPE, check=True)
            creados.append(archivo)
        except subprocess.CalledProcessError as error:
            detalle = (error.stderr or b"").decode("utf-8", "ignore").strip()
            log(f"❌ Error en pg_dump ({app_label}): {detalle or error}")
            archivo.unlink(missing_ok=True)
        except FileNotFoundError:
            log("❌ No se encontró 'pg_dump' en el sistema.")
            archivo.unlink(missing_ok=True)
            break
    return creados


def _dump_json_por_app(alias, timestamp, destino, log):
    """Genera un archivo JSON por aplicación usando ``dumpdata``."""
    creados = []
    try:
        tablas_existentes = set(connections[alias].introspection.table_names())
    except Exception:  # noqa: BLE001
        tablas_existentes = None

    for app_label, _tablas in _apps_con_tablas():
        if app_label in APPS_SIN_JSON:
            continue

        # Incluir solo modelos cuyas tablas existan realmente en la BD destino
        modelos_app = []
        app_cfg = apps.get_app_config(app_label)
        for modelo in app_cfg.get_models():
            meta = modelo._meta
            if meta.proxy or not meta.managed or meta.swapped:
                continue
            if meta.label_lower in MODELOS_EXCLUIDOS_JSON:
                continue
            if tablas_existentes is not None and meta.db_table not in tablas_existentes:
                continue
            modelos_app.append(meta.label)

        if not modelos_app:
            continue

        archivo = destino / f"{app_label}_{alias}_{timestamp}.json"
        try:
            # Con output= Django usa la codificación regional de Windows.
            with archivo.open("w", encoding="utf-8") as stream:
                call_command(
                    "dumpdata",
                    *modelos_app,
                    database=alias,
                    indent=2,
                    use_base_manager=True,
                    exclude=MODELOS_EXCLUIDOS_JSON,
                    verbosity=0,
                    stdout=stream,
                )
            creados.append(archivo)
        except Exception as error:
            archivo.unlink(missing_ok=True)
            raise CommandError(f"Respaldo incompleto. Falló la exportación de {app_label} ({alias}).") from error
    return creados


def _copiar_sqlite(etiqueta, db_config, timestamp, destino, log):
    """Copia física del archivo SQLite, si aplica."""
    name = db_config.get("NAME", "")
    if not name:
        return None

    sqlite_file = Path(name)
    if not sqlite_file.exists():
        return None

    copia = destino / f"{etiqueta}_{timestamp}.sqlite3"
    try:
        with closing(sqlite3.connect(sqlite_file.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(copia)) as target:
                source.backup(target)
                verificar_integridad_sqlite(target)
    except (ValueError, sqlite3.Error):
        copia.unlink(missing_ok=True)
        raise
    log(f"✅ Copia SQLite creada: {copia.name}")
    return copia


def generar_backup(destino="backups", fmt="both", log=print):
    """Genera los respaldos por aplicación y devuelve la lista de archivos creados."""
    timestamp = timezone.now().strftime("%Y%m%d_%H%M%S")
    base_dir = Path(getattr(settings, "BASE_DIR", Path.cwd()))
    carpeta = base_dir / destino
    carpeta.mkdir(parents=True, exist_ok=True)

    creados = []

    for alias, db_config in _bases_unicas():
        engine = db_config.get("ENGINE", "")

        if "postgresql" in engine:
            db_url = _url_postgres(db_config)
            if not db_url:
                log(f"⚠️  Sin cadena de conexión para '{alias}'; se omite.")
                continue

            if fmt in ("sql", "both"):
                if shutil.which("pg_dump"):
                    log(f"⏳ Generando respaldos SQL por aplicación para {alias}...")
                    creados += _dump_sql_por_app(db_url, alias, timestamp, carpeta, log)
                else:
                    log(f"ℹ️  'pg_dump' no está instalado; se usará respaldo JSON para {alias}.")

            if fmt in ("json", "both"):
                log(f"⏳ Generando respaldos JSON por aplicación para {alias}...")
                creados += _dump_json_por_app(alias, timestamp, carpeta, log)

        elif "sqlite3" in engine:
            copia = _copiar_sqlite(alias, db_config, timestamp, carpeta, log)
            if copia:
                creados.append(copia)

    if creados:
        log(f"🎉 Backup terminado: {len(creados)} archivos en '{carpeta}'.")
    else:
        log("⚠️  No se generó ningún archivo de backup.")

    return creados


class Command(BaseCommand):
    help = (
        "Genera respaldos SQL (pg_dump) y JSON (dumpdata) separados por aplicación, "
        "además de una copia física de SQLite si aplica."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--destino",
            type=str,
            default="backups",
            help="Carpeta donde se guardarán los backups",
        )
        parser.add_argument(
            "--format",
            type=str,
            choices=["sql", "json", "both"],
            default="both",
            help="Formato del backup: sql, json o both",
        )

    def handle(self, *args, **options):
        silencioso = options.get("verbosity", 1) == 0
        generar_backup(
            destino=options["destino"],
            fmt=options["format"],
            log=(lambda _msg: None) if silencioso else self.stdout.write,
        )
