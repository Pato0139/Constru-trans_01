from unittest.mock import MagicMock, patch

from django.db import ProgrammingError
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase

from config.db_preference import PREF_AUTO, PREF_LOCAL, get_db_preference
from config.middleware import DatabasePreferenceMiddleware
from config.utils import conexion_remota_disponible_cached


class DatabasePreferenceMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get(
            "/usuarios/panel/",
            HTTP_COOKIE="bd_preferida=local",
        )
        self.request.session = {}

    def test_missing_local_pedido_table_does_not_force_remote(self):
        selected_preferences = []

        def get_response(request):
            selected_preferences.append(get_db_preference())
            return HttpResponse()

        with patch("config.middleware.conexion_remota_disponible", return_value=True):
            response = DatabasePreferenceMiddleware(get_response)(self.request)

        self.assertEqual(selected_preferences, [PREF_LOCAL])
        self.assertNotIn("bd_preferida", self.request.session)
        self.assertNotIn("bd_preferida", response.cookies)

    def test_base_remota_sin_tabla_cliente_no_esta_disponible(self):
        conexion = MagicMock()
        conexion.in_atomic_block = False
        conexion.ops.quote_name.return_value = '"cliente"'
        cursor = conexion.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect = ProgrammingError("falta la tabla cliente")
        conexiones = MagicMock()
        conexiones.databases = {"remota": {}}
        conexiones.__getitem__.return_value = conexion

        with (
            self.settings(OFFLINE_MODE=False),
            patch("config.utils.connections", conexiones),
            patch("config.utils._host_port_from_database_url", return_value=("db.test", 5432)),
            self.assertLogs("config.utils", level="WARNING"),
        ):
            self.assertFalse(conexion_remota_disponible_cached())

        cursor.execute.assert_called_once_with('SELECT usuario_id FROM "cliente" LIMIT 1')

    def test_comprobacion_remota_no_interrumpe_transaccion_activa(self):
        conexion = MagicMock(in_atomic_block=True, closed_in_transaction=False)
        conexiones = MagicMock()
        conexiones.databases = {"remota": {}}
        conexiones.__getitem__.return_value = conexion

        with (
            self.settings(OFFLINE_MODE=False),
            patch("config.utils.connections", conexiones),
            patch("config.utils._host_port_from_database_url", return_value=("db.test", 5432)),
        ):
            self.assertTrue(conexion_remota_disponible_cached())

        conexion.close_if_unusable_or_obsolete.assert_not_called()
        conexion.cursor.assert_not_called()

    def test_existing_local_pedido_table_preserves_local_preference(self):
        selected_preferences = []

        def get_response(request):
            selected_preferences.append(get_db_preference())
            return HttpResponse()

        with patch("config.middleware.conexion_remota_disponible", return_value=True):
            response = DatabasePreferenceMiddleware(get_response)(self.request)

        self.assertEqual(selected_preferences, [PREF_LOCAL])
        self.assertNotIn("bd_preferida", response.cookies)

    def test_auto_read_with_local_mirror_defers_remote_probe(self):
        request = RequestFactory().get("/catalogo/materiales/")
        request.session = {}

        def get_response(request):
            self.assertEqual(get_db_preference(), PREF_AUTO)
            return HttpResponse()

        with (
            self.settings(OFFLINE_MODE=False, AISLAR_BD_LOCAL=False, LECTURA_RAPIDA_ESPEJO_LOCAL=True),
            patch("config.middleware.conexion_remota_disponible") as comprobar_remota,
        ):
            DatabasePreferenceMiddleware(get_response)(request)

        comprobar_remota.assert_not_called()
