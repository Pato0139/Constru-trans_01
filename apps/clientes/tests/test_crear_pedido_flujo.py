from datetime import timedelta
from decimal import Decimal

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.catalogo.models import Catalogo, MaterialConstruccion, Stock, UnidadMedida
from apps.clientes.models import Cliente
from apps.pagos.models import Pago
from apps.pedidos.models import Pedido
from apps.usuarios.models import Usuario


class CrearPedidoFlujoTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.cliente_user = Usuario.objects.create_user(
            username="cliente_test",
            email="cliente_test@constru-trans.com",
            password="Password123!",
            nombres="Juan",
            apellidos="Pérez",
            documento="1010202030",
            tipo_documento="CC",
            rol="cliente",
        )
        self.cliente_profile, _ = Cliente.ensure_for_user(
            self.cliente_user,
            defaults={"direccion": "Calle 10 # 20-30", "telefono": "3001234567"},
        )
        self.admin_user = Usuario.objects.create_user(
            username="admin_test",
            email="admin_test@constru-trans.com",
            password="Password123!",
            nombres="Carlos",
            apellidos="Admin",
            documento="9090808070",
            tipo_documento="CC",
            rol="admin",
            is_staff=True,
        )

        self.unidad = UnidadMedida.objects.create(
            codigo="UND",
            nombre="Unidad",
            abreviatura="und",
            descripcion="Unidad simple",
            activa=True,
            orden=1,
        )
        self.catalogo = Catalogo.objects.create(nombre_empresa="Constru-Trans Materiales")
        self.material = MaterialConstruccion.objects.create(
            catalogo=self.catalogo,
            unidad_medida=self.unidad,
            nombre="Cemento Gris Especial",
            descripcion="Bolsa de cemento 50kg",
            precio_referencia=Decimal("26000.00"),
            stock=20000,
            estado="activo",
            activo=True,
        )
        self.stock = Stock.objects.create(
            material=self.material,
            cantidad_actual=20000,
        )

    def test_cliente_puede_editar_pedido_autorizado_sin_transporte_y_actualiza_pago(self):
        self.client.force_login(self.cliente_user)
        response_crear = self.client.post(
            reverse("clientes:crear_pedido"),
            data={
                "material_id[]": [str(self.material.cod_material)],
                "cantidad[]": ["2"],
                "ciudad": "Duitama",
                "direccion_detalle": "Carrera 7 # 72-41",
            },
        )
        self.assertEqual(response_crear.status_code, 302)
        pedido = Pedido.objects.get(usuario=self.cliente_user)
        pago = Pago.objects.create(
            pedido=pedido,
            metodo=Pago.METODO_DAVIPLATA,
            monto=Decimal("52000.00"),
            estado=Pago.APROBADO,
            comprobante=f"comprobantes/pedido_{pedido.codigo_pedido}/anterior.png",
        )
        pedido.estado = Pedido.AUTORIZADO_DESPACHO
        pedido.save(update_fields=["estado"])

        url_editar = reverse("clientes:editar_pedido", args=[pedido.codigo_pedido])
        response_form = self.client.get(url_editar)
        self.assertEqual(response_form.status_code, 200)

        response_guardar = self.client.post(
            url_editar,
            data={
                "material_id[]": [str(self.material.cod_material)],
                "cantidad[]": ["3"],
                "ciudad": "Duitama",
                "direccion_detalle": "Carrera 7 # 72-41",
            },
        )
        self.assertRedirects(
            response_guardar,
            reverse("pagos:registrar_pago_pedido", args=[pedido.codigo_pedido]),
            fetch_redirect_response=False,
        )

        pedido.refresh_from_db()
        pago.refresh_from_db()
        self.stock.refresh_from_db()
        self.assertEqual(pedido.estado, Pedido.PENDIENTE)
        self.assertEqual(pedido.total, Decimal("78000.00"))
        self.assertEqual(pago.estado, Pago.PENDIENTE)
        self.assertEqual(pago.monto, Decimal("78000.00"))
        self.assertFalse(pago.comprobante)
        self.assertFalse(pedido.stock_reservado)
        self.assertEqual(self.stock.cantidad_actual, 20000)

    def test_flujo_completo_pedido_y_pago(self):
        """Flujo completo: cliente crea pedido -> registra pago -> admin y cliente ven el estado."""
        self.client.force_login(self.cliente_user)

        # 1. Cliente crea el pedido
        response_crear = self.client.post(
            reverse("clientes:crear_pedido"),
            data={
                "material_id[]": [str(self.material.cod_material)],
                "cantidad[]": ["5000"],
                "ciudad": "Duitama",
                "direccion_detalle": "Carrera 7 # 72-41",
            },
        )
        self.assertEqual(response_crear.status_code, 302)

        pedido = Pedido.objects.first()
        self.assertIsNotNone(pedido)
        self.assertEqual(pedido.usuario, self.cliente_user)
        self.assertEqual(pedido.total, Decimal("130000000.00"))
        self.assertEqual(pedido.subtotal, Decimal("130000000.00"))
        self.assertEqual(pedido.estado, "pendiente")
        self.stock.refresh_from_db()
        self.material.refresh_from_db()
        self.assertFalse(pedido.stock_reservado)
        self.assertEqual(self.stock.cantidad_actual, 20000)
        self.assertEqual(self.material.stock, 20000)

        Pedido.objects.filter(pk=pedido.pk).update(
            fecha_solicitud=timezone.now() - timedelta(hours=1)
        )
        lista = self.client.get(reverse("clientes:mis_pedidos"))
        self.assertContains(lista, "Pendiente de pago")
        self.assertTrue(Pedido.objects.filter(pk=pedido.pk).exists())

        url_pago = reverse("pagos:registrar_pago_pedido", args=[pedido.codigo_pedido])
        self.stock.cantidad_actual = 4000
        self.stock.save(update_fields=["cantidad_actual"])
        pago_sin_stock = self.client.post(url_pago, {"metodo": "contraentrega"})
        self.assertContains(pago_sin_stock, "Stock insuficiente")
        self.assertFalse(Pago.objects.filter(pedido=pedido).exists())
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.cantidad_actual, 4000)
        self.stock.cantidad_actual = 20000
        self.stock.save(update_fields=["cantidad_actual"])

        # 2. Cliente registra el pago
        response_pago = self.client.post(
            url_pago,
            data={
                "metodo": "contraentrega",
            },
        )
        self.assertEqual(response_pago.status_code, 302)

        pago = Pago.objects.filter(pedido=pedido).first()
        self.assertIsNotNone(pago)
        self.assertEqual(pago.estado, "pendiente")
        self.assertEqual(pago.monto, Decimal("130000000.00"))
        pedido.refresh_from_db()
        self.stock.refresh_from_db()
        self.material.refresh_from_db()
        self.assertTrue(pedido.stock_reservado)
        self.assertEqual(self.stock.cantidad_actual, 15000)
        self.assertEqual(self.material.stock, 15000)
        self.client.post(url_pago, {"metodo": "contraentrega"})
        self.stock.refresh_from_db()
        self.assertEqual(self.stock.cantidad_actual, 15000)

        # 3. Cliente ve el pedido en su panel como "Pendiente"
        response_cliente = self.client.get(reverse("clientes:mis_pedidos"))
        self.assertEqual(response_cliente.status_code, 200)
        self.assertContains(response_cliente, f"#{pedido.codigo_pedido}")

        # 4. Administrador ve el pedido en su lista de órdenes
        self.client.force_login(self.admin_user)
        response_admin = self.client.get(reverse("pedidos:lista_pedidos_admin"))
        self.assertEqual(response_admin.status_code, 200)
        self.assertContains(response_admin, str(pedido.codigo_pedido))
