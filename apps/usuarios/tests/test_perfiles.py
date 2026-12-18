"""
Pruebas de integración para los perfiles unificados de:
  - Administrador (/usuarios/perfil/admin/)
  - Cliente (/clientes/perfil/)
  - Conductor (/usuarios/perfil-conductor/)
Y sus funciones:
  - Cambio de foto de perfil con retorno a la vista de perfil
  - Cambio de contraseña en sitio (validando clave actual y manteniendo sesión)
  - Sincronización manual de base local para administradores
"""

import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from apps.clientes.models import Cliente
from apps.usuarios.avatar_storage import DatabaseAvatarStorage
from apps.usuarios.models import Conductor, FotoPerfilArchivo, Usuario


def _make_test_png():
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (26, 115, 232)).save(buf, format="PNG")
    return SimpleUploadedFile("avatar_test.png", buf.getvalue(), content_type="image/png")


class PerfilesUnificadosTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="Edward_Fonseca",
            email="edwardf5432@gmail.com",
            password="PasswordAdmin123!",
            nombres="Edward",
            apellidos="Fonseca",
            documento="10101010",
            telefono="3001234567",
            rol="admin",
            estado="activo",
            is_staff=True,
            is_superuser=True,
        )
        self.cliente_user = Usuario.objects.create_user(
            username="maria_cli",
            email="maria_cli@test.com",
            password="PasswordCliente123!",
            nombres="Maria",
            apellidos="Perez",
            documento="20202020",
            telefono="3002223344",
            rol="cliente",
            estado="activo",
        )
        Cliente.objects.get_or_create(usuario=self.cliente_user)

        self.conductor_user = Usuario.objects.create_user(
            username="carlos_cond",
            email="carlos_cond@test.com",
            password="PasswordCond123!",
            nombres="Carlos",
            apellidos="Lopez",
            documento="30303030",
            telefono="3005556677",
            rol="conductor",
            estado="activo",
        )
        Conductor.ensure_for_user(self.conductor_user)

    def _login(self, user):
        self.client.force_login(user)
        s = self.client.session
        s["session_version"] = user.session_version
        s.save()

    @override_settings(PROFILE_PHOTOS_IN_DATABASE=True)
    def test_foto_de_perfil_persiste_en_bd_y_se_sirve_con_sesion(self):
        self._login(self.admin)
        ruta = reverse("usuarios:editar_perfil")
        field = Usuario._meta.get_field("foto_perfil")
        with patch.object(field, "storage", DatabaseAvatarStorage()):
            response = self.client.post(ruta, {
                "action": "upload_photo", "foto_perfil": _make_test_png(),
            })
            self.assertRedirects(response, ruta)
            self.admin.refresh_from_db()
            nombre = self.admin.foto_perfil.name
            archivo = FotoPerfilArchivo.objects.get(nombre=nombre)
            url = self.admin.avatar_url
            foto = self.client.get(url)
            self.assertEqual(foto["Content-Type"], "image/png")
            self.assertEqual(foto.content, bytes(archivo.contenido))
            self.assertContains(self.client.get(ruta), url)
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302)
            self._login(self.admin)
            self.client.post(ruta, {"action": "remove_photo"})
            self.assertFalse(FotoPerfilArchivo.objects.filter(nombre=nombre).exists())
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_perfil_admin_renderiza_info_y_gestion_sistema(self):
        self._login(self.admin)
        resp = self.client.get("/usuarios/perfil/admin/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Edward Fonseca")
        self.assertContains(resp, "Gestión de Sistema")
        self.assertNotContains(resp, "Sincronizar Base Local")
        self.assertContains(resp, "Cambiar Contraseña")

    def test_copias_de_seguridad_registra_solo_descargas_generadas(self):
        self._login(self.admin)
        copias_url = reverse("usuarios:copias_seguridad")
        descargar_url = reverse("usuarios:descargar_backup")

        with self.settings(NEON_PRIMARY=False, AISLAR_BD_LOCAL=False), TemporaryDirectory() as carpeta:
            self.assertContains(self.client.get(copias_url), "Sincronizar Base Local")
            archivo = Path(carpeta) / "copia.sqlite3"
            archivo.write_bytes(b"copia de prueba")
            generador = "apps.usuarios.management.commands.backup_db.generar_backup"
            with patch(generador, return_value=[archivo]):
                descarga = self.client.post(descargar_url)
            self.assertEqual(descarga.status_code, 200)
            nombre = descarga["Content-Disposition"].split('"')[1]
            historial = self.client.get(copias_url)
            self.assertContains(historial, nombre)
            self.assertEqual(historial.context["descargas"].paginator.count, 1)
            self.assertEqual(historial.context["descargas"][0].usuario_id, self.admin.pk)

            with patch(generador, side_effect=ValueError("Copia no disponible")):
                self.assertRedirects(self.client.post(descargar_url), copias_url)
            self.assertEqual(self.client.get(copias_url).context["descargas"].paginator.count, 1)

    def test_reemplazo_sqlite_disponible_en_modo_local_aislado(self):
        self._login(self.admin)
        url = reverse("usuarios:restaurar_backup")
        with self.settings(OFFLINE_MODE=False, AISLAR_BD_LOCAL=True):
            with patch("apps.usuarios.views.get_db_preference", return_value="local"):
                self.assertContains(self.client.get(url), "Reemplazar con SQLite")
            with (
                patch("apps.usuarios.views.get_db_preference", return_value="remota"),
                patch("apps.usuarios.backup_restore.restore_sqlite") as restaurar,
            ):
                response = self.client.get(url)
                self.assertContains(response, "Validar ZIP de Neon")
                self.assertRegex(
                    response.content.decode(),
                    r'value="restaurar"\s+disabled',
                )
                self.client.post(url, {
                    "accion": "restaurar",
                    "confirmar": "si",
                    "copia": SimpleUploadedFile("copia.sqlite3", b"prueba"),
                })
                restaurar.assert_not_called()

    def test_perfil_cliente_renderiza_info_y_resumen_cuenta(self):
        self._login(self.cliente_user)
        resp = self.client.get("/clientes/perfil/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Maria Perez")
        self.assertContains(resp, "Resumen de mi Cuenta")
        self.assertContains(resp, "Nuevo Pedido")
        self.assertContains(resp, "Cambiar Contraseña")

    def test_perfil_conductor_renderiza_info_y_operacion_flota(self):
        self._login(self.conductor_user)
        resp = self.client.get("/usuarios/perfil-conductor/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Carlos Lopez")
        self.assertContains(resp, "Operación y Flota")
        self.assertContains(resp, "Vehículo Asignado")
        self.assertContains(resp, "Cambiar Contraseña")

    def test_subir_foto_desde_perfil_guarda_y_redirige_al_perfil(self):
        perfiles = (
            (self.admin, "/usuarios/perfil/admin/"),
            (self.cliente_user, "/clientes/perfil/"),
            (self.conductor_user, "/usuarios/perfil-conductor/"),
        )
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            for usuario, perfil_url in perfiles:
                with self.subTest(rol=usuario.rol):
                    self._login(usuario)
                    resp = self.client.post(
                        reverse("usuarios:editar_perfil"),
                        {
                            "action": "upload_photo",
                            "next": perfil_url,
                            "foto_perfil": _make_test_png(),
                        },
                    )
                    self.assertRedirects(resp, perfil_url)
                    usuario.refresh_from_db()
                    self.assertTrue(usuario.foto_perfil.storage.exists(usuario.foto_perfil.name))
                    self.assertContains(self.client.get(perfil_url), usuario.foto_perfil.url)

                    nombre_foto = usuario.foto_perfil.name
                    storage = usuario.foto_perfil.storage
                    self.assertContains(self.client.get(perfil_url), "Quitar foto")
                    response = self.client.post(
                        reverse("usuarios:editar_perfil"),
                        {"action": "remove_photo", "next": perfil_url},
                    )
                    self.assertRedirects(response, perfil_url)
                    usuario.refresh_from_db()
                    self.assertFalse(usuario.foto_perfil)
                    self.assertFalse(storage.exists(nombre_foto))
                    perfil = self.client.get(perfil_url)
                    self.assertContains(perfil, "ct-avatar-fallback")
                    self.assertNotContains(perfil, "Quitar foto")

    def test_gestion_usuarios_permite_subir_y_reemplazar_foto(self):
        self._login(self.admin)
        crear_url = reverse("usuarios:crear_usuario")
        self.assertContains(self.client.get(crear_url), 'id="preview-image"')
        datos = {
            "nombres": "Ana",
            "apellidos": "Ruiz",
            "email": "ana.ruiz@example.com",
            "password": "PruebaGestion123!",
            "telefono": "3009876543",
            "rol": "cliente",
            "tipo_doc": "CC",
            "documento": "1234567890",
        }
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            response = self.client.post(crear_url, {**datos, "foto_perfil": _make_test_png()})
            self.assertRedirects(response, reverse("usuarios:lista_usuarios"))
            usuario = Usuario.objects.get(email=datos["email"])
            foto_original = usuario.foto_perfil.name
            storage = usuario.foto_perfil.storage
            self.assertTrue(storage.exists(foto_original))

            editar_url = reverse("usuarios:editar_usuario", args=[usuario.pk])
            self.assertContains(self.client.get(editar_url), usuario.foto_perfil.url)

            foto_invalida = SimpleUploadedFile("avatar.png", b"no es una imagen")
            response = self.client.post(editar_url, {**datos, "foto_perfil": foto_invalida})
            self.assertContains(response, 'aria-invalid="true"', status_code=400)
            self.assertTrue(storage.exists(foto_original))

            response = self.client.post(editar_url, {**datos, "foto_perfil": _make_test_png()})
            self.assertRedirects(response, reverse("usuarios:lista_usuarios"))
            usuario.refresh_from_db()
            self.assertNotEqual(usuario.foto_perfil.name, foto_original)
            self.assertTrue(storage.exists(usuario.foto_perfil.name))
            self.assertFalse(storage.exists(foto_original))

    def test_cambiar_password_perfil_rechaza_actual_incorrecta_y_actualiza_cuando_es_valida(self):
        self._login(self.cliente_user)

        bad = self.client.post(
            "/usuarios/perfil/cambiar-password/",
            {
                "old_password": "Incorrecta999!",
                "new_password1": "NuevaClaveSegura456!",
                "new_password2": "NuevaClaveSegura456!",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()["ok"])

        ok = self.client.post(
            "/usuarios/perfil/cambiar-password/",
            {
                "old_password": "PasswordCliente123!",
                "new_password1": "NuevaClaveSegura456!",
                "new_password2": "NuevaClaveSegura456!",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["ok"])

        self.cliente_user.refresh_from_db()
        self.assertTrue(self.cliente_user.check_password("NuevaClaveSegura456!"))

    def test_sincronizar_bd_local_solo_admin_y_devuelve_resumen(self):
        # Cliente no puede sincronizar BD local
        self._login(self.cliente_user)
        forbidden = self.client.post(
            "/usuarios/bd/sincronizar/",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertIn(forbidden.status_code, (302, 403))

        # Admin sí puede
        self._login(self.admin)
        with (
            self.settings(AISLAR_BD_LOCAL=False),
            patch("apps.usuarios.views.conexion_remota_disponible", return_value=True),
            patch(
                "config.sync_local.sincronizar_cambios_remota_a_local",
                return_value={"tablas_actualizadas": 2, "registros_descargados": 5},
            ),
        ):
            ok = self.client.post(
                "/usuarios/bd/sincronizar/",
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        self.assertEqual(ok.status_code, 200)
        data = ok.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["registros_descargados"], 5)
