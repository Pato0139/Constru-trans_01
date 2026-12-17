from io import BytesIO

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from apps.logistica.models import Entrega
from apps.pedidos.models import Pedido
from apps.usuarios.models import Usuario


class ReporteUsuarioTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = Usuario.objects.create_user(
            username="adminreportecliente", email="adminreporte@ejemplo.com",
            documento="100000001", rol="admin",
        )
        cls.cliente = Usuario.objects.create_user(
            username="clienteconpedidos", email="clienteconpedidos@ejemplo.com",
            documento="100000002", rol="cliente",
        )
        cls.otro = Usuario.objects.create_user(
            username="clientesinpedidos", email="clientesinpedidos@ejemplo.com",
            documento="100000003", rol="cliente",
        )
        cls.pendiente = Pedido.objects.create(usuario=cls.cliente)
        cls.cancelado = Pedido.objects.create(usuario=cls.cliente, estado=Pedido.CANCELADO)
        cls.entregado = Pedido.objects.create(
            usuario=cls.cliente, estado=Pedido.ENTREGADO, fecha_entrega_real=timezone.now(),
            direccion_destino="Duitama - Calle 15",
        )
        cls.conductor = Usuario.objects.create_user(
            username="conductorreporte", email="conductorreporte@ejemplo.com",
            documento="100000004", rol="conductor",
        )
        cls.otro_conductor = Usuario.objects.create_user(
            username="otroconductorreporte", email="otroconductorreporte@ejemplo.com",
            documento="100000005", rol="conductor",
        )
        cls.entrega = Entrega.objects.create(
            pedido=cls.entregado, conductor_usuario=cls.conductor,
            estado="entregado", fecha_entrega=timezone.now(),
            direccion_entrega="Duitama - Calle 15 # 8-20, portería A & B",
        )
        Entrega.objects.create(pedido=cls.pendiente, conductor_usuario=cls.otro_conductor)

    def test_admin_descarga_solo_los_pedidos_del_cliente_seleccionado(self):
        self.client.force_login(self.admin)
        descarga = reverse("usuarios:descargar_reporte_usuario", args=[self.cliente.pk, "excel"])
        descarga_pdf = reverse("usuarios:descargar_reporte_usuario", args=[self.cliente.pk, "pdf"])
        response = self.client.get(reverse("usuarios:lista_usuarios"))
        self.assertNotContains(response, f'href="{descarga}?origen=default"')
        self.assertNotContains(response, f'href="{descarga_pdf}?origen=default"')
        response = self.client.get(reverse("reportes:reportes_admin"), {"area": "clientes"})
        self.assertContains(response, f'href="{descarga}?origen=default"')
        self.assertContains(response, f'href="{descarga_pdf}?origen=default"')

        for usuario, totales in ((self.cliente, (3, 1, 1, 1)), (self.otro, (0, 0, 0, 0))):
            with self.subTest(cliente=usuario.pk):
                url = reverse("usuarios:descargar_reporte_usuario", args=[usuario.pk, "excel"])
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn(f"reporte_usuario_{usuario.pk}.xlsx", response["Content-Disposition"])
                libro = load_workbook(BytesIO(response.content))
                hoja = libro["Reporte"]
                resumen = {fila[0]: fila[2] for fila in hoja.values if fila[0] is not None}
                self.assertEqual(resumen["ID del usuario"], usuario.pk)
                self.assertEqual(
                    resumen["Fecha de registro"].date(), timezone.localdate(usuario.date_joined),
                )
                self.assertEqual(
                    tuple(resumen[indicador] for indicador in (
                        "Pedidos realizados", "Entregados con éxito", "Cancelados", "En proceso",
                    )),
                    totales,
                )
                self.assertEqual(libro.sheetnames, ["Reporte"])
                self.assertEqual(len(hoja._images), 1)
                inicio = int(hoja.print_title_rows.split(":")[0].replace("$", "")) + 1
                filas = {fila[0]: fila for fila in hoja.iter_rows(min_row=inicio, values_only=True)
                         if isinstance(fila[0], int)}
                if usuario == self.cliente:
                    self.assertEqual(set(filas), {
                        self.pendiente.pk, self.cancelado.pk, self.entregado.pk,
                    })
                    self.assertIsNotNone(filas[self.entregado.pk][3])
                else:
                    self.assertEqual(filas, {})

    def test_admin_descarga_pdf_con_o_sin_pedidos(self):
        self.client.force_login(self.admin)
        for usuario in (self.cliente, self.otro, self.conductor, self.admin):
            with self.subTest(cliente=usuario.pk):
                url = reverse("usuarios:descargar_reporte_usuario", args=[usuario.pk, "pdf"])
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "application/pdf")
                self.assertIn(f"reporte_usuario_{usuario.pk}.pdf", response["Content-Disposition"])
                self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_reporte_conductor_contiene_solo_sus_entregas(self):
        self.client.force_login(self.admin)
        url = reverse("usuarios:descargar_reporte_usuario", args=[self.conductor.pk, "excel"])
        lista = self.client.get(reverse("usuarios:lista_usuarios"), {"tab": "conductores"})
        self.assertNotContains(lista, f'href="{url}?origen=default"')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        libro = load_workbook(BytesIO(response.content))
        hoja = libro["Reporte"]
        resumen = {fila[0]: fila[2] for fila in hoja.values if fila[0] is not None}
        self.assertEqual(resumen["Entregas asignadas"], 1)
        self.assertEqual(resumen["Entregadas con éxito"], 1)
        inicio = int(hoja.print_title_rows.split(":")[0].replace("$", "")) + 1
        filas = list(hoja.iter_rows(min_row=inicio, values_only=True))
        self.assertEqual([(fila[0], fila[1]) for fila in filas], [
            (self.entrega.pk, self.entregado.pk),
        ])
        self.assertEqual(hoja.cell(inicio - 1, 5).value, "Destino")
        self.assertEqual(filas[0][4], self.entrega.direccion_entrega)
        self.assertIsNotNone(filas[0][6])

    def test_destino_alternativo_del_conductor(self):
        self.client.force_login(self.admin)
        url = reverse("usuarios:descargar_reporte_usuario", args=[self.conductor.pk, "excel"])
        Entrega.objects.filter(pk=self.entrega.pk).update(direccion_entrega="  ")
        for direccion in ("Duitama - Calle 15", ""):
            Pedido.objects.filter(pk=self.entregado.pk).update(direccion_destino=direccion)
            libro = load_workbook(BytesIO(self.client.get(url).content))
            self.assertEqual(libro["Reporte"].cell(int(libro["Reporte"].print_title_rows.split(":")[0].replace("$", "")) + 1, 5).value, direccion or "Sin registrar")

    def test_cliente_no_puede_descargar_reportes_administrativos(self):
        self.client.force_login(self.cliente)
        for formato in ("excel", "pdf"):
            url = reverse("usuarios:descargar_reporte_usuario", args=[self.otro.pk, formato])
            self.assertEqual(self.client.get(url, REMOTE_ADDR="192.0.2.15").status_code, 403)
