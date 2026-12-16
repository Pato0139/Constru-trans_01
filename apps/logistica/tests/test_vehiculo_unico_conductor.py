from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from apps.logistica.models import ConductorVehiculo, Vehiculo
from apps.logistica.services import (
    asignar_conductor_y_vehiculo,
    cambiar_transporte_complementario,
    confirmar_preparacion_e_iniciar_ruta,
    marcar_pedido_entregado,
    obtener_vehiculo_activo_conductor,
    reasignar_recursos_entrega,
    recursos_transporte_complementario,
)
from apps.pagos.models import Pago
from apps.pedidos.models import Pedido
from apps.pedidos.views import _obtener_recursos_transporte_para_pedido
from apps.usuarios.models import Conductor, Usuario


class VehiculoUnicoPorConductorTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            username="admin_veh_test",
            email="admin_veh@constru-trans.com",
            password="Password123!",
            nombres="Admin",
            apellidos="Test",
            documento="9900112233",
            tipo_documento="CC",
            rol="admin",
            is_staff=True,
        )
        self.cliente = Usuario.objects.create_user(
            username="cliente_veh_test",
            email="cliente_veh@constru-trans.com",
            password="Password123!",
            nombres="Cliente",
            apellidos="Test",
            documento="8800112233",
            tipo_documento="CC",
            rol="cliente",
        )
        self.zapata_user = Usuario.objects.create_user(
            username="zapata_test",
            email="zapata@constru-trans.com",
            password="Password123!",
            nombres="Andres",
            apellidos="Zapata",
            documento="1215545554",
            tipo_documento="CC",
            rol="conductor",
        )
        self.zapata_perfil, _ = Conductor.ensure_for_user(self.zapata_user)

        self.edward_user = Usuario.objects.create_user(
            username="edward_test",
            email="edward@constru-trans.com",
            password="Password123!",
            nombres="Edward",
            apellidos="Conduct",
            documento="1123456732",
            tipo_documento="CC",
            rol="conductor",
        )
        self.edward_perfil, _ = Conductor.ensure_for_user(self.edward_user)

        self.vehiculo_a = Vehiculo.objects.create(
            placa="CTV0357",
            tipo_vehiculo="Camion",
            marca="ConstruTrans",
            modelo="Modelo 14",
            capacidad_carga=Decimal("5.00"),
            estado="disponible",
        )
        self.vehiculo_b = Vehiculo.objects.create(
            placa="TR4620",
            tipo_vehiculo="Camion",
            marca="Foton",
            modelo="Aumark 2024",
            capacidad_carga=Decimal("5.00"),
            estado="disponible",
        )

    def _crear_pedido_autorizado(self):
        pedido = Pedido.objects.create(
            usuario=self.cliente,
            direccion_destino="Duitama Calle 10",
            subtotal=Decimal("100000.00"),
            total=Decimal("100000.00"),
            precio=Decimal("100000.00"),
            estado=Pedido.AUTORIZADO_DESPACHO,
        )
        Pago.objects.create(
            pedido=pedido,
            metodo=Pago.METODO_CONTRAENTREGA,
            monto=Decimal("100000.00"),
            estado=Pago.APROBADO,
        )
        return pedido

    def test_valida_limites_de_placa_modelo_y_capacidad(self):
        vehiculo = Vehiculo(
            placa="ABC123", marca="Ford", modelo="MODELO12",
            tipo_vehiculo="Turbo", capacidad_carga=Decimal("50"),
        )
        vehiculo.full_clean()
        vehiculo.placa = "ABC1234"
        vehiculo.modelo = "MODELO123"
        vehiculo.capacidad_carga = Decimal("50.01")
        with self.assertRaises(ValidationError) as error:
            vehiculo.full_clean()
        self.assertEqual(set(error.exception.message_dict), {"placa", "modelo", "capacidad_carga"})

        vehiculo.placa = "MC123456"
        vehiculo.tipo_vehiculo = "Maquinaria Amarilla"
        vehiculo.modelo = "MODELO12"
        vehiculo.capacidad_carga = Decimal("49.75")
        vehiculo.full_clean()

        self.vehiculo_a.full_clean()

    def test_asignar_pedido_libera_vehiculo_anterior_si_no_hay_entregas(self):
        reserva = ConductorVehiculo.objects.create(
            conductor=self.zapata_perfil, vehiculo=self.vehiculo_a
        )
        pedido = self._crear_pedido_autorizado()
        entrega = asignar_conductor_y_vehiculo(
            pedido, self.zapata_user, self.vehiculo_b, usuario_admin=self.admin
        )
        reserva.refresh_from_db()
        self.assertIsNotNone(reserva.fecha_fin)
        self.assertEqual(entrega.vehiculo_id, self.vehiculo_b.pk)
        self.assertEqual(list(ConductorVehiculo.objects.filter(
            conductor=self.zapata_perfil, fecha_fin__isnull=True
        ).values_list("vehiculo_id", flat=True)), [self.vehiculo_b.pk])

    def test_conductor_solo_puede_usar_su_vehiculo_activo_hasta_terminar_entregas(self):
        pedido1 = self._crear_pedido_autorizado()
        pedido2 = self._crear_pedido_autorizado()
        pedido3 = self._crear_pedido_autorizado()

        # 1. Asignar pedido 1 a Zapata con vehículo A
        asignar_conductor_y_vehiculo(pedido1, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)

        # 2. Intentar asignar pedido 2 a Zapata con vehículo B (otro carro) -> BLOQUEADO
        with self.assertRaises(ValidationError) as ctx:
            asignar_conductor_y_vehiculo(pedido2, self.zapata_user, self.vehiculo_b, usuario_admin=self.admin)
        self.assertIn("CTV0357", str(ctx.exception))

        # 3. Intentar asignar pedido 2 a Edward con vehículo A (carro de Zapata) -> BLOQUEADO
        with self.assertRaises(ValidationError):
            asignar_conductor_y_vehiculo(pedido2, self.edward_user, self.vehiculo_a, usuario_admin=self.admin)

        # 4. Asignar pedido 2 a Zapata con su MISMO vehículo A -> PERMITIDO
        entrega2 = asignar_conductor_y_vehiculo(pedido2, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        self.assertEqual(entrega2.vehiculo_id, self.vehiculo_a.pk)

        # 5. En el selector de recursos para pedido 3:
        #    - Zapata tiene vehiculo_activo_id == vehiculo_a
        #    - vehiculo_a tiene conductor_activo_id == zapata_user.id
        #    - vehiculo_b tiene conductor_activo_id is None (libre)
        conductores, vehiculos = _obtener_recursos_transporte_para_pedido(pedido3)
        zapata_en_lista = next(c for c in conductores if c.id == self.zapata_user.id)
        edward_en_lista = next(c for c in conductores if c.id == self.edward_user.id)
        self.assertEqual(zapata_en_lista.vehiculo_activo_id, self.vehiculo_a.pk)
        self.assertIsNone(edward_en_lista.vehiculo_activo_id)

        veh_map = {v.pk: v for v in vehiculos}
        self.assertEqual(veh_map[self.vehiculo_a.pk].conductor_activo_id, self.zapata_user.id)
        self.assertIsNone(veh_map[self.vehiculo_b.pk].conductor_activo_id)

        # 6. Zapata entrega pedido 1 -> aún tiene pedido 2 activo, sigue atado a vehículo A
        confirmar_preparacion_e_iniciar_ruta(pedido1, self.zapata_user)
        marcar_pedido_entregado(pedido1, self.zapata_user)
        self.assertEqual(obtener_vehiculo_activo_conductor(self.zapata_perfil).pk, self.vehiculo_a.pk)

        with self.assertRaises(ValidationError):
            asignar_conductor_y_vehiculo(pedido3, self.zapata_user, self.vehiculo_b, usuario_admin=self.admin)

        # 7. Zapata entrega pedido 2 -> ya NO tiene entregas activas, vehículo A queda libre
        confirmar_preparacion_e_iniciar_ruta(pedido2, self.zapata_user)
        marcar_pedido_entregado(pedido2, self.zapata_user)
        self.assertIsNone(obtener_vehiculo_activo_conductor(self.zapata_perfil))

        self.vehiculo_a.refresh_from_db()
        self.assertEqual(self.vehiculo_a.estado, "disponible")

        # 8. Ahora Zapata puede recibir vehículo B y Edward puede recibir vehículo A
        entrega3 = asignar_conductor_y_vehiculo(pedido3, self.zapata_user, self.vehiculo_b, usuario_admin=self.admin)
        self.assertEqual(entrega3.vehiculo_id, self.vehiculo_b.pk)

        pedido4 = self._crear_pedido_autorizado()
        entrega4 = asignar_conductor_y_vehiculo(pedido4, self.edward_user, self.vehiculo_a, usuario_admin=self.admin)
        self.assertEqual(entrega4.vehiculo_id, self.vehiculo_a.pk)

    def test_transporte_complementario_notifica_y_finaliza_para_ambos(self):
        pedido = self._crear_pedido_autorizado()
        principal = asignar_conductor_y_vehiculo(pedido, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        self.client.force_login(self.admin)
        url = reverse("pedidos:ver_pedido_admin", args=[pedido.pk])
        self.assertContains(self.client.get(url), "Agregar transporte")
        respuesta = self.client.post(url, {
            "accion": "agregar_transporte_complementario",
            "conductor_complementario": self.edward_perfil.pk,
            "vehiculo_complementario": self.vehiculo_b.pk,
        })
        self.assertRedirects(respuesta, url, fetch_redirect_response=False)
        apoyo = pedido.entregas.get(es_complementaria=True)
        self.assertEqual(pedido.envio_actual.pk, principal.pk)
        self.assertTrue(self.edward_user.notificaciones.filter(
            link=reverse("usuarios:detalle_entrega_conductor", args=[apoyo.pk]), mensaje__contains=self.vehiculo_b.placa
        ).exists())
        self.assertTrue(self.zapata_user.notificaciones.filter(titulo__startswith="Apoyo de transporte").exists())
        tercer_usuario = Usuario.objects.create_user(
            username="tercer_conductor_test",
            email="tercer_conductor@constru-trans.com",
            password="Password123!",
            nombres="Tercer",
            apellidos="Conductor",
            documento="7711223344",
            tipo_documento="CC",
            rol="conductor",
        )
        tercer_perfil, _ = Conductor.ensure_for_user(tercer_usuario)
        vehiculo_c = Vehiculo.objects.create(
            placa="TR4621",
            tipo_vehiculo="Camion",
            marca="Foton",
            modelo="Aumark 2025",
            capacidad_carga=Decimal("5.00"),
            estado="disponible",
        )
        tercer_transporte = cambiar_transporte_complementario(
            pedido, conductor_id=tercer_perfil.pk, vehiculo_id=vehiculo_c.pk
        )
        self.assertEqual(
            pedido.entregas.filter(es_complementaria=True, estado="pendiente").count(), 2
        )
        self.assertContains(self.client.get(url), "2 transportes adicionales asignados")

        self.client.force_login(self.edward_user)
        self.assertContains(
            self.client.get(reverse("usuarios:detalle_entrega_conductor", args=[apoyo.pk])),
            "coordina la carga",
        )
        panel_apoyo = self.client.get(reverse("usuarios:panel_conductor"))
        self.assertIn(apoyo, panel_apoyo.context["entregas"])
        confirmar_preparacion_e_iniciar_ruta(principal, self.zapata_user)
        apoyo.refresh_from_db()
        tercer_transporte.refresh_from_db()
        self.assertEqual(apoyo.estado, "en_ruta")
        self.assertEqual(tercer_transporte.estado, "en_ruta")
        for usuario in (self.zapata_user, self.edward_user, tercer_usuario):
            self.assertTrue(usuario.notificaciones.filter(titulo=f"Pedido en ruta - Pedido #CT-{pedido.pk}").exists())
        marcar_pedido_entregado(apoyo, self.edward_user)
        self.assertEqual(set(pedido.entregas.values_list("estado", flat=True)), {"entregado"})
        for usuario in (self.zapata_user, self.edward_user, tercer_usuario):
            self.assertTrue(usuario.notificaciones.filter(titulo=f"Pedido entregado - Pedido #CT-{pedido.pk}").exists())
        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, Pedido.ENTREGADO)
        self.assertFalse(ConductorVehiculo.objects.filter(fecha_fin__isnull=True).exists())
        self.assertEqual(set(Vehiculo.objects.values_list("estado", flat=True)), {"disponible"})

    def test_transporte_complementario_requiere_recursos_libres_y_se_puede_retirar(self):
        pedido = self._crear_pedido_autorizado()
        principal = asignar_conductor_y_vehiculo(pedido, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        with self.assertRaisesMessage(ValidationError, "conductor distinto"):
            cambiar_transporte_complementario(pedido, conductor_id=self.zapata_perfil.pk, vehiculo_id=self.vehiculo_b.pk)
        with self.assertRaisesMessage(ValidationError, "vehículo distinto"):
            cambiar_transporte_complementario(pedido, conductor_id=self.edward_perfil.pk, vehiculo_id=self.vehiculo_a.pk)
        otro = self._crear_pedido_autorizado()
        asignar_conductor_y_vehiculo(otro, self.edward_user, self.vehiculo_b, usuario_admin=self.admin)
        libres, vehiculos = recursos_transporte_complementario("default")
        self.assertFalse(libres.exists())
        self.assertFalse(vehiculos.exists())
        self.client.force_login(self.admin)
        self.assertContains(
            self.client.get(reverse("pedidos:ver_pedido_admin", args=[pedido.pk])),
            "debe haber un conductor y un vehículo libres",
        )
        confirmar_preparacion_e_iniciar_ruta(otro, self.edward_user)
        marcar_pedido_entregado(otro, self.edward_user)

        apoyo = cambiar_transporte_complementario(pedido, conductor_id=self.edward_perfil.pk, vehiculo_id=self.vehiculo_b.pk)
        cambiar_transporte_complementario(pedido, quitar=True)
        apoyo.refresh_from_db()
        self.assertEqual(apoyo.estado, "cancelado")
        self.assertEqual(pedido.envio_actual.pk, principal.pk)
        self.assertFalse(ConductorVehiculo.objects.filter(conductor=self.edward_perfil, fecha_fin__isnull=True).exists())
        nuevo_apoyo = cambiar_transporte_complementario(pedido, conductor_id=self.edward_perfil.pk, vehiculo_id=self.vehiculo_b.pk)
        self.assertNotEqual(nuevo_apoyo.pk, apoyo.pk)

    def test_selector_complementario_consulta_disponibilidad_en_base_activa(self):
        pedido = self._crear_pedido_autorizado()
        asignar_conductor_y_vehiculo(pedido, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        self.client.force_login(self.admin)
        with (
            patch("apps.pedidos.views.debe_usar_bd_remota", return_value=True),
            patch(
                "apps.pedidos.views.recursos_transporte_complementario",
                return_value=(Conductor.objects.none(), Vehiculo.objects.none()),
            ) as buscar_recursos,
        ):
            response = self.client.get(reverse("pedidos:ver_pedido_admin", args=[pedido.pk]))

        self.assertEqual(response.status_code, 200)
        buscar_recursos.assert_called_once_with("remota")

    def test_panel_muestra_reserva_sin_entregas(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("usuarios:asignar_vehiculo_conductor", args=[self.zapata_user.pk]),
            {"vehiculo": self.vehiculo_a.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.zapata_user.notificaciones.filter(
            mensaje__contains=self.vehiculo_a.placa, link=reverse("usuarios:panel_conductor")
        ).exists())
        self.client.force_login(self.zapata_user)
        response = self.client.get(reverse("usuarios:panel_conductor"))
        self.assertContains(response, self.vehiculo_a.placa)
        self.assertContains(response, "Sin entregas pendientes")

    def test_recibe_otro_pedido_en_ruta_sin_cambiar_vehiculo(self):
        primero, segundo = self._crear_pedido_autorizado(), self._crear_pedido_autorizado()
        asignar_conductor_y_vehiculo(primero, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        confirmar_preparacion_e_iniciar_ruta(primero, self.zapata_user)
        conductores, vehiculos = _obtener_recursos_transporte_para_pedido(segundo)
        self.assertIn(self.zapata_user, conductores)
        self.assertIn(self.vehiculo_a, vehiculos)
        self.client.force_login(self.admin)
        url = reverse("pedidos:crear_entrega", args=[segundo.pk])
        formulario = self.client.get(url)
        self.assertContains(formulario, f'data-vehiculo-activo="{self.vehiculo_a.pk}"')
        self.assertContains(formulario, f'data-conductor="{self.zapata_user.pk}"')

        intento = self.client.post(url, {"conductor": self.zapata_user.pk, "vehiculo": self.vehiculo_b.pk})
        self.assertContains(intento, f'data-vehiculo-activo="{self.vehiculo_a.pk}"', status_code=400)
        self.assertEqual(intento.context["conductor_seleccionado"], str(self.zapata_user.pk))
        asignar_conductor_y_vehiculo(segundo, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        with self.assertRaises(ValueError):
            self.zapata_perfil.asignar_vehiculo(self.vehiculo_b)
        marcar_pedido_entregado(primero, self.zapata_user)
        self.assertEqual(obtener_vehiculo_activo_conductor(self.zapata_perfil), self.vehiculo_a)

    def test_emergencia_exige_mayor_carga_limita_a_dos_y_libera_por_vehiculo(self):
        self.vehiculo_b.capacidad_carga = Decimal("10")
        self.vehiculo_b.save()
        primero, segundo = self._crear_pedido_autorizado(), self._crear_pedido_autorizado()
        asignar_conductor_y_vehiculo(primero, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        entrega = asignar_conductor_y_vehiculo(segundo, self.edward_user, self.vehiculo_b, usuario_admin=self.admin)
        for peso in (None, 5, 11):
            with self.assertRaises(ValidationError):
                reasignar_recursos_entrega(
                    entrega.pk, self.zapata_perfil.pk, self.vehiculo_b.pk, motivo="Emergencia",
                    emergencia=True, peso_toneladas=peso,
                )
        self.client.force_login(self.admin)
        response = self.client.post(reverse("logistica:reasignar_entrega", args=[segundo.pk]), {
            "motivo": "emergencia_carga", "conductor": self.zapata_perfil.pk,
            "vehiculo": self.vehiculo_b.pk, "peso_toneladas": "8",
        })
        self.assertEqual(response.status_code, 302)
        abiertas = ConductorVehiculo.objects.filter(conductor=self.zapata_perfil, fecha_fin__isnull=True)
        self.assertEqual(abiertas.count(), 2)
        self.client.force_login(self.zapata_user)
        with patch("apps.usuarios.views.get_route_weather", return_value=None):
            panel = self.client.get(reverse("usuarios:panel_conductor"))
        self.assertEqual(
            [(f["vehiculo"], f["pedidos"]) for f in panel.context["vehiculos_cargo"]],
            [(self.vehiculo_a, [primero.pk]), (self.vehiculo_b, [segundo.pk])],
        )
        adicional = self._crear_pedido_autorizado()
        asignar_conductor_y_vehiculo(adicional, self.zapata_user, self.vehiculo_a, usuario_admin=self.admin)
        confirmar_preparacion_e_iniciar_ruta(primero, self.zapata_user)
        marcar_pedido_entregado(primero, self.zapata_user)
        self.assertEqual(obtener_vehiculo_activo_conductor(self.zapata_perfil), self.vehiculo_a)
        tercero = self._crear_pedido_autorizado()
        grande = Vehiculo.objects.create(placa="ZZZ999", marca="Ford", modelo="F", tipo_vehiculo="Turbo", capacidad_carga=15)
        otra = asignar_conductor_y_vehiculo(tercero, self.edward_user, grande, usuario_admin=self.admin)
        with self.assertRaisesMessage(ValidationError, "dos vehículos"):
            reasignar_recursos_entrega(
                otra.pk, self.zapata_perfil.pk, grande.pk, motivo="Emergencia",
                emergencia=True, peso_toneladas=12,
            )
        confirmar_preparacion_e_iniciar_ruta(segundo, self.zapata_user)
        with self.assertRaises(ValidationError):
            confirmar_preparacion_e_iniciar_ruta(adicional, self.zapata_user)
        marcar_pedido_entregado(segundo, self.zapata_user)
        self.assertEqual(abiertas.get().vehiculo, self.vehiculo_a)
        confirmar_preparacion_e_iniciar_ruta(adicional, self.zapata_user)
        marcar_pedido_entregado(adicional, self.zapata_user)
        self.assertFalse(abiertas.exists())
