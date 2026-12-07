import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import openpyxl
from django.test import Client, TestCase
from django.urls import reverse

from apps.catalogo.models import Catalogo, MaterialConstruccion, UnidadMedida
from apps.clientes.models import Cliente
from apps.pedidos.models import DetallePedido, Pedido
from apps.usuarios.models import Usuario


class SmokeViewsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = Usuario.objects.create_user(
            username="adminsmoke",
            email="adminsmoke@test.com",
            password="password123",
            nombres="Admin",
            apellidos="Smoke",
            documento="555444333",
            tipo_documento="CC",
            rol="admin",
        )

    def test_ruta_carga(self):
        self.client.login(username="adminsmoke", password="password123")
        response = self.client.get(reverse("reportes:reportes_admin"))
        self.assertEqual(response.status_code, 200)


class ReportExportTests(TestCase):
    def setUp(self):
        self.client = Client()
        admin = Usuario.objects.create_user(
            username="adminreports",
            email="adminreports@test.com",
            password="password123",
            nombres="Admin",
            apellidos="Reportes",
            documento="555444334",
            tipo_documento="CC",
            rol="admin",
        )
        self.client.login(username=admin.username, password="password123")

        customer_user = Usuario.objects.create_user(
            username="clientereports",
            email="cliente@test.com",
            password="password123",
            nombres="Maria",
            apellidos="Pruebas",
            documento="111222333",
            tipo_documento="CC",
            rol="cliente",
            telefono="3001234567",
        )
        customer_user.date_joined = datetime(2026, 3, 31, 21, 14, 36, tzinfo=timezone.utc)
        customer_user.save(update_fields=["date_joined"])
        customer, _ = Cliente.ensure_for_user(customer_user)
        catalog = Catalogo.objects.create(codigo_catalogo="CEM", nombre_empresa="Cementos")
        unit = UnidadMedida.objects.create(
            codigo="UND",
            nombre="Unidad",
            abreviatura="u",
        )
        self.material_name = "Material de Construccion de Prueba Extra Larga para validar descargas"
        material = MaterialConstruccion.objects.create(
            catalogo=catalog,
            nombre=self.material_name,
            unidad_medida=unit,
            descripcion="Material para probar los reportes.",
            precio_referencia=Decimal("1234.56"),
            stock=12,
        )
        self.order = Pedido.objects.create(
            usuario=customer_user,
            cliente=customer,
            estado="pendiente",
        )
        DetallePedido.objects.create(
            pedido=self.order,
            material=material,
            cantidad=3,
            precio_unitario=Decimal("1234.56"),
        )
        self.order.refresh_from_db()

    def test_campos_de_reportes_excel_y_xml_coinciden(self):
        report_fields = {
            "clientes": (
                ["id", "nombre", "email", "telefono", "estado", "fecha_registro"],
                ["ID", "Nombre", "Correo", "Teléfono", "Estado", "Fecha y hora de registro"],
            ),
            "materiales": (
                ["id", "nombre", "tipo", "precio", "stock"],
                ["ID", "Nombre", "Tipo", "Precio", "Stock"],
            ),
            "ventas": (
                ["id", "cliente", "fecha", "total", "estado"],
                ["ID", "Cliente", "Fecha", "Total", "Estado"],
            ),
            "pedidos": (
                ["id", "cliente", "fecha", "materiales", "total", "estado"],
                ["ID", "Cliente", "Fecha", "Materiales", "Total", "Estado"],
            ),
        }

        for tipo, (fields, labels) in report_fields.items():
            with self.subTest(tipo=tipo):
                excel_response = self.client.get(
                    reverse("reportes:exportar_reporte_excel", args=[tipo])
                )
                self.assertEqual(excel_response.status_code, 200)
                workbook = openpyxl.load_workbook(BytesIO(excel_response.content))
                worksheet = workbook.active
                headers = [cell.value for cell in worksheet[8]]
                self.assertEqual(headers, labels)
                self.assertEqual(worksheet["B2"].value, f"Reporte de {tipo.capitalize()}")
                self.assertEqual(worksheet.freeze_panes, "A9")
                tabla = worksheet.tables[f"Reporte{tipo.capitalize()}"]
                self.assertEqual(tabla.ref, f"A8:{worksheet.cell(8, len(labels)).column_letter}{worksheet.max_row}")
                self.assertEqual(tabla.autoFilter.ref, tabla.ref)
                self.assertFalse(worksheet.protection.sheet)
                self.assertFalse(worksheet.sheet_view.showGridLines)
                self.assertEqual(len(worksheet._images), 1)
                if tipo == "clientes":
                    self.assertEqual(worksheet["F9"].value, "2026-03-31 16:14:36-05:00")

                xml_response = self.client.get(
                    reverse("reportes:exportar_reporte_xml", args=[tipo])
                )
                self.assertEqual(xml_response.status_code, 200)
                root = ET.fromstring(xml_response.content)
                item = root[0]
                self.assertEqual([child.tag for child in item if child.tag != "detalles"], fields)
                if tipo == "clientes":
                    self.assertEqual(item.findtext("fecha_registro"), "2026-03-31 16:14:36-05:00")

        order_sheet = openpyxl.load_workbook(
            BytesIO(
                self.client.get(
                    reverse("reportes:exportar_reporte_excel", args=["pedidos"])
                ).content
            )
        ).active
        order_row = [cell.value for cell in order_sheet[9]]
        self.assertIn(self.material_name, order_row[3])

        orders_xml = ET.fromstring(
            self.client.get(reverse("reportes:exportar_reporte_xml", args=["pedidos"])).content
        )
        self.assertIn(self.material_name, orders_xml[0].findtext("materiales"))
        self.assertTrue(orders_xml[0].findtext("fecha"))
        self.assertEqual(orders_xml[0].findtext("detalles/detalle/cantidad"), "3")

    def test_pdf_incluye_logo(self):
        response = self.client.get(reverse("reportes:exportar_reporte_pdf", args=["pedidos"]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /Image", response.content)

    def test_mes_y_rango_filtran_resumen_y_exportaciones(self):
        dentro = datetime(2026, 4, 1, 4, 59, tzinfo=timezone.utc)
        fuera = datetime(2026, 4, 1, 5, 0, tzinfo=timezone.utc)
        Pedido.objects.filter(pk=self.order.pk).update(fecha=None, fecha_solicitud=dentro)
        otro = Pedido.objects.create(usuario=self.order.usuario, cliente=self.order.cliente)
        Pedido.objects.filter(pk=otro.pk).update(fecha=fuera)

        response = self.client.get(reverse("reportes:reportes_admin"), {"mes": "2026-03"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total_ordenes"], 1)
        self.assertContains(response, "?mes=2026-03")

        rango = {"desde": "2026-03-31", "hasta": "2026-03-31"}
        for tipo in ("pedidos", "ventas"):
            xml = self.client.get(reverse("reportes:exportar_reporte_xml", args=[tipo]), rango)
            self.assertEqual(xml.status_code, 200)
            rows = list(ET.fromstring(xml.content))
            self.assertEqual([row.findtext("id") for row in rows], [str(self.order.pk)])
            self.assertEqual(rows[0].findtext("fecha"), "2026-03-31")

        excel = self.client.get(reverse("reportes:exportar_reporte_excel", args=["pedidos"]), rango)
        worksheet = openpyxl.load_workbook(BytesIO(excel.content)).active
        self.assertEqual(worksheet.max_row, 9)
        self.assertEqual(worksheet["A9"].value, self.order.pk)
        self.assertEqual(worksheet["D5"].value, "Registros: 1")

        pdf = self.client.get(reverse("reportes:exportar_reporte_pdf", args=["ventas"]), rango)
        self.assertTrue(pdf.content.startswith(b"%PDF-"))
        invalid = self.client.get(
            reverse("reportes:exportar_reporte_xml", args=["pedidos"]),
            {"desde": "2026-04-01", "hasta": "2026-03-01"},
        )
        self.assertEqual(invalid.status_code, 400)

    def test_flujo_oculta_exportaciones_hasta_generar_consulta(self):
        dashboard = reverse("reportes:reportes_admin")
        for filtros in ({}, {"consulta": "fechas"}, {"consulta": "fechas", "editar": "1", "mes": "2026-03"}):
            response = self.client.get(dashboard, filtros)
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "Exportar reportes detallados")
        invalid = self.client.get(dashboard, {"consulta": "fechas", "generar": "1"})
        self.assertContains(invalid, "indica al menos una fecha", status_code=400)
        self.assertNotContains(invalid, "Exportar reportes detallados", status_code=400)

        result = self.client.get(dashboard, {"consulta": "fechas", "generar": "1", "mes": "2026-03"})
        self.assertContains(result, "01/03/2026 al 31/03/2026")
        self.assertContains(result, "consulta=fechas&amp;editar=1&amp;mes=2026-03")
        for formato in ("pdf", "excel", "xml"):
            url = reverse(f"reportes:exportar_reporte_{formato}", args=["pedidos"])
            self.assertContains(result, f'{url}?mes=2026-03&amp;consulta=fechas')

    def test_descarga_pdf_del_mes_y_de_un_mes_sin_registros(self):
        octubre = datetime(2026, 10, 12, 15, tzinfo=timezone.utc)
        noviembre = datetime(2026, 11, 12, 15, tzinfo=timezone.utc)
        Pedido.objects.filter(pk=self.order.pk).update(fecha=octubre)
        otro = Pedido.objects.create(usuario=self.order.usuario, cliente=self.order.cliente)
        Pedido.objects.filter(pk=otro.pk).update(fecha=noviembre)

        dashboard = reverse("reportes:reportes_admin")
        pdf_url = reverse("reportes:exportar_reporte_pdf", args=["pedidos"])
        materiales_url = reverse("reportes:exportar_reporte_pdf", args=["materiales"])
        for mes in ("2026-10", "2026-06"):
            with self.subTest(mes=mes):
                pagina = self.client.get(dashboard, {"consulta": "fechas", "generar": "1", "mes": mes})
                self.assertNotContains(pagina, materiales_url)
                query = pagina.context["query_exportacion"]
                self.assertEqual(parse_qs(urlsplit(f"{pdf_url}?{query}").query), {
                    "consulta": ["fechas"], "mes": [mes],
                })
                with patch("reportlab.rl_config.pageCompression", 0):
                    pdf = self.client.get(f"{pdf_url}?{query}")
                self.assertEqual(pdf.status_code, 200)
                self.assertTrue(pdf.content.startswith(b"%PDF-"))
                self.assertNotIn(b"2026-11-12", pdf.content)
                if mes == "2026-10":
                    self.assertIn(b"01/10/2026 al 31/10/2026", pdf.content)
                    self.assertIn(b"2026-10-12", pdf.content)
                    self.assertIn(b"Registros: 1", pdf.content)
                else:
                    self.assertIn(b"01/06/2026 al 30/06/2026", pdf.content)
                    self.assertIn(b"Registros: 0", pdf.content)
                    self.assertNotIn(b"2026-10-12", pdf.content)

        self.assertEqual(self.client.get(materiales_url, {"consulta": "fechas", "mes": "2026-06"}).status_code, 400)
        self.assertContains(self.client.get(dashboard, {"consulta": "general"}), materiales_url)

    def test_reporte_general_incluye_primer_y_ultimo_pedido(self):
        primera_fecha = datetime(2023, 5, 1, 15, tzinfo=timezone.utc)
        ultima_fecha = datetime(2026, 11, 20, 15, tzinfo=timezone.utc)
        Pedido.objects.filter(pk=self.order.pk).update(fecha=None, fecha_solicitud=primera_fecha)
        otro = Pedido.objects.create(usuario=self.order.usuario, cliente=self.order.cliente)
        Pedido.objects.filter(pk=otro.pk).update(fecha=ultima_fecha)

        response = self.client.get(reverse("reportes:reportes_admin"), {"consulta": "general"})
        self.assertContains(response, "Historial completo")
        self.assertContains(response, "01/05/2023 al 20/11/2026")
        self.assertEqual(response.context["total_ordenes"], 2)

        xml = self.client.get(reverse("reportes:exportar_reporte_xml", args=["pedidos"]), {"consulta": "general"})
        self.assertEqual(xml.status_code, 200)
        self.assertEqual({fila.findtext("id") for fila in ET.fromstring(xml.content)}, {str(self.order.pk), str(otro.pk)})
