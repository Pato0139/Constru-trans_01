from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.http import HttpResponseForbidden
from django.test import RequestFactory, SimpleTestCase

from config.middleware import RoleNamespaceMiddleware


class RoleNamespaceMiddlewareTests(SimpleTestCase):
    def test_conductor_can_reach_order_detail_route(self):
        request = RequestFactory().get("/pedidos/detalle/170/")
        request.user = SimpleNamespace(
            is_authenticated=True,
            is_superuser=False,
            email="driver@example.invalid",
            username="driver",
            rol="conductor",
        )
        response_marker = object()
        middleware = RoleNamespaceMiddleware(lambda _request: response_marker)

        self.assertIs(middleware(request), response_marker)

    def test_acceso_a_panel_ajeno_cierra_sesion_y_envia_al_login(self):
        for path, rol in (
            ("/usuarios/panel-conductor/", "cliente"),
            ("/clientes/panel/", "conductor"),
        ):
            with self.subTest(path=path, rol=rol):
                request = RequestFactory().get(path)
                request.user = SimpleNamespace(
                    is_authenticated=True,
                    is_superuser=False,
                    email="usuario@example.invalid",
                    username="usuario",
                    rol=rol,
                )
                request.session = SessionStore()
                request.session["_auth_user_id"] = "42"
                middleware = RoleNamespaceMiddleware(lambda _request: self.fail("Panel accesible"))
                with (
                    patch("config.middleware.registrar_warning"),
                    patch("config.middleware.registrar_evento") as registrar_evento,
                    patch("config.middleware.contar_warnings_ventana", return_value=(1, None)),
                    patch("config.middleware._respuesta_no_autorizada", return_value=HttpResponseForbidden()),
                ):
                    response = middleware(request)

                self.assertRedirects(response, "/usuarios/login/", fetch_redirect_response=False)
                self.assertNotIn("_auth_user_id", request.session)
                self.assertFalse(request.user.is_authenticated)
                registrar_evento.assert_called_once()
