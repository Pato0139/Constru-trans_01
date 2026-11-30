"""Restauración de SQLite sin ejecutar SQL suministrado ni extraer rutas ZIP."""
import shutil
import sqlite3
import tempfile
import uuid
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

MAX_BYTES = 128 * 1024 * 1024


def _schema(connection):
    return connection.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type, name").fetchall()


def verificar_integridad_sqlite(connection):
    if connection.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
        raise ValueError("La copia SQLite está dañada.")
    referencias_invalidas = sum(1 for _ in connection.execute("PRAGMA foreign_key_check"))
    if referencias_invalidas:
        raise ValueError(
            f"La copia contiene {referencias_invalidas} referencias a registros que faltan."
        )


@contextmanager
def _abrir_copia(upload):
    if upload.size > MAX_BYTES:
        raise ValueError("La copia supera el límite de 128 MB.")
    suffix = Path(upload.name).suffix.lower()
    if suffix not in {".zip", ".sqlite3"}:
        raise ValueError("Selecciona el ZIP descargado del sistema o un archivo .sqlite3.")
    with tempfile.TemporaryDirectory(prefix="ct-restore-") as folder:
        source = Path(folder) / "source.sqlite3"
        if suffix == ".zip":
            with zipfile.ZipFile(upload) as archive:
                candidates = [item for item in archive.infolist() if not item.is_dir() and item.filename.lower().endswith(".sqlite3")]
                if len(candidates) != 1:
                    raise ValueError("El ZIP debe contener exactamente una copia SQLite local.")
                item = candidates[0]
                if item.file_size > MAX_BYTES or item.flag_bits & 1:
                    raise ValueError("La copia es demasiado grande o está cifrada.")
                with archive.open(item) as reader, source.open("wb") as writer:
                    shutil.copyfileobj(reader, writer)
        else:
            with source.open("wb") as writer:
                for chunk in upload.chunks():
                    writer.write(chunk)
        with source.open("rb") as reader:
            if reader.read(16) != b"SQLite format 3\x00":
                raise ValueError("El archivo no es una base SQLite válida.")
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            verificar_integridad_sqlite(src)
            yield src


def _base_local(destination):
    destination = Path(destination).resolve()
    if not destination.is_file():
        raise ValueError("La base local debe existir y tener sus migraciones aplicadas.")
    return destination


def _verificar_compatibilidad(src, dst):
    if _schema(src) != _schema(dst):
        raise ValueError("La copia pertenece a otra estructura o versión. Usa una copia compatible con las migraciones actuales.")
    source_migrations = set(src.execute("SELECT app, name FROM django_migrations"))
    if source_migrations != set(dst.execute("SELECT app, name FROM django_migrations")):
        raise ValueError("Las migraciones de la copia no coinciden con las actuales.")


def validar_copia_sqlite(upload, destination):
    destination = _base_local(destination)
    with _abrir_copia(upload) as src, closing(sqlite3.connect(destination.as_uri() + "?mode=ro", uri=True)) as dst:
        _verificar_compatibilidad(src, dst)


def restore_sqlite(upload, destination, backup_dir):
    destination = _base_local(destination)
    with _abrir_copia(upload) as src, closing(sqlite3.connect(destination, timeout=15)) as dst:
        _verificar_compatibilidad(src, dst)
        backup_dir = Path(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
        recovery = backup_dir / f"antes_restauracion_{uuid.uuid4().hex}.sqlite3"
        with closing(sqlite3.connect(recovery)) as saved:
            dst.backup(saved)
        # La API de SQLite mantiene el reemplazo en una transacción del destino.
        src.backup(dst)
        return recovery
