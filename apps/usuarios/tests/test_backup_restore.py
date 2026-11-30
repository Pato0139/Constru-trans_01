import io
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase

from apps.usuarios.backup_restore import restore_sqlite


class BackupRestoreTests(SimpleTestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.active = self.root / "active.sqlite3"
        self.source = self.root / "source.sqlite3"
        for path, text in ((self.active, "actual"), (self.source, "recuperado")):
            with closing(sqlite3.connect(path)) as db:
                db.executescript("CREATE TABLE django_migrations (app TEXT, name TEXT); CREATE TABLE datos (valor TEXT);")
                db.execute("INSERT INTO django_migrations VALUES ('demo', '0001')")
                db.execute("INSERT INTO datos VALUES (?)", (text,))
                db.commit()

    def value(self, path):
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT valor FROM datos").fetchone()[0]

    def test_zip_recupera_datos_y_conserva_respaldo_previo(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("default.sqlite3", self.source.read_bytes())
            archive.writestr("usuarios.json", "[]")
        upload = SimpleUploadedFile("copia.zip", buffer.getvalue())
        backup = restore_sqlite(upload, self.active, self.root / "backups")
        self.assertEqual(self.value(self.active), "recuperado")
        self.assertEqual(self.value(backup), "actual")

    def test_sqlite_directo(self):
        restore_sqlite(SimpleUploadedFile("copia.sqlite3", self.source.read_bytes()), self.active, self.root / "backups")
        self.assertEqual(self.value(self.active), "recuperado")

    def test_estructura_incompatible_no_modifica_destino(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("CREATE TABLE otra (id INTEGER)")
        with self.assertRaises(ValueError):
            restore_sqlite(SimpleUploadedFile("copia.sqlite3", self.source.read_bytes()), self.active, self.root / "backups")
        self.assertEqual(self.value(self.active), "actual")

    def test_archivo_invalido_no_modifica_destino(self):
        with self.assertRaises(ValueError):
            restore_sqlite(SimpleUploadedFile("copia.sqlite3", b"invalido"), self.active, self.root / "backups")
        self.assertEqual(self.value(self.active), "actual")

    def test_exportar_rechaza_sqlite_con_referencias_rotas(self):
        from apps.usuarios.management.commands.backup_db import _copiar_sqlite

        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(
                "CREATE TABLE padre (id INTEGER PRIMARY KEY);"
                "CREATE TABLE hijo (padre_id INTEGER REFERENCES padre(id));"
                "INSERT INTO hijo VALUES (1);"
            )
        with self.assertRaisesRegex(ValueError, "1 referencias"):
            _copiar_sqlite("default", {"NAME": self.source}, "prueba", self.root, lambda _: None)
        self.assertFalse((self.root / "default_prueba.sqlite3").exists())
        self.assertEqual(self.value(self.source), "recuperado")
