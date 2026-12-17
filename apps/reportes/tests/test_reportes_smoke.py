import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import openpyxl
from django.test import Client, TestCase
from django.urls import reverse

from apps.catalogo.models import Catalogo, MaterialConstruccion, Stock, UnidadMedida
from apps.clientes.models import Cliente
from apps.pagos.models import Pago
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

    def test_centro_carga_todos_los_reportes_y_formatos(self):
        from apps.reportes.centro import REPORTES

        for tipo, reporte in REPORTES.items():
            for grupo in ("", *(clave for clave, _ in reporte.grupos)):
                with self.subTest(tipo=tipo, grupo=grupo):
                    response = self.client.get(reverse("reportes:reportes_admin"), {
                        "area": reporte.area, "reporte": tipo, "agrupar": grupo,
                    })
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, response.context["titulo_vista"])
            for formato in ("excel", "pdf", "xml"):
                with self.subTest(tipo=tipo, formato=formato):
                    response = self.client.get(reverse("reportes:exportar_centro", args=[tipo, formato]))
                    self.assertEqual(response.status_code, 200)

    def test_centro_incluye_cancelados_y_exporta_el_mismo_filtro(self):
        Pedido.objects.filter(pk=self.order.pk).update(estado=Pedido.CANCELADO)
        pendiente = Pedido.objects.create(usuario=self.order.usuario, cliente=self.order.cliente)
        Pago.objects.create(pedido=pendiente, metodo=Pago.METODO_NEQUI, monto=100, estado=Pago.PENDIENTE)
        url = reverse("reportes:reportes_admin")
        respuesta = self.client.get(url, {"area": "logistica", "reporte": "ordenes"})
        cifras = respuesta.context["indicadores"]
        self.assertEqual(cifras["Total histórico"], 2)
        self.assertEqual(cifras["Pendientes de revisión"], 1)
        self.assertEqual(sum(cantidad for _, cantidad, _ in respuesta.context["grafico"]), 2)
        filtros = {"estado": Pedido.CANCELADO}
        filtrado = self.client.get(url, filtros)
        self.assertEqual(filtrado.context["pagina"].paginator.count, 1)
        export_url = reverse("reportes:exportar_centro", args=["ordenes", "xml"])
        xml = ET.fromstring(self.client.get(export_url, filtros).content)
        pedidos = xml.findall("./registros/registro/campo[@clave='pk']")
        self.assertEqual([pedido.text for pedido in pedidos], [str(self.order.pk)])
        self.client.force_login(self.order.usuario)
        self.assertEqual(self.client.get(url).status_code, self.client.get(export_url).status_code)
        self.assertNotEqual(self.client.get(export_url).status_code, 200)

    def test_centro_abre_un_reporte_general_por_modulo(self):
        from apps.reportes.centro_views import NAVEGACION

        url = reverse("reportes:reportes_admin")
        inicio = self.client.get(url)
        self.assertEqual(len(inicio.context["categorias"]), 8)
        self.assertNotContains(inicio, "Detalle del reporte")
        for area, (_, _, _, tipo) in NAVEGACION.items():
            with self.subTest(area=area):
                consulta = self.client.get(url, {"area": area})
                self.assertEqual(consulta.context["tipo"], tipo)
                self.assertContains(consulta, "Detalle del reporte")
                self.assertLessEqual(len(consulta.context["destacados"]), 3)
                self.assertContains(consulta, "Exportar reporte")
        actual = self.client.get(url, {"area": "inventario", "material": str(self.order.detalles.first().material_id)})
        self.assertContains(actual, self.material_name)
        self.assertNotContains(actual, 'name="desde"')
        cliente = self.client.get(url, {"area": "clientes", "buscar": "Maria Pruebas"})
        self.assertContains(cliente, "cliente@test.com")

        filtros = {"periodo": "rango", "desde": "2026-03-01", "hasta": "2026-03-31"}
        vista = self.client.get(url, {"area": "comercial", "reporte": "facturacion", **filtros})
        self.assertContains(vista, "01/03/2026 al 31/03/2026")
        enlace = reverse("reportes:exportar_centro", args=["facturacion", "excel"])
        self.assertContains(vista, enlace + "?" + vista.context["filtros"].replace("&", "&amp;"))
        libro = openpyxl.load_workbook(BytesIO(self.client.get(enlace, filtros).content))
        self.assertEqual(libro.sheetnames, ["Reporte"])
        hoja = libro["Reporte"]
        self.assertEqual(len(hoja._images), 1)
        resumen = {fila[0]: fila[2] for fila in hoja.values if fila[0] is not None}
        self.assertEqual(resumen["Período"], "01/03/2026 al 31/03/2026")

    def test_facturacion_no_duplica_ventas_y_solo_recibe_pagos_aprobados(self):
        from apps.pagos.models import Factura, PagoFactura
        from apps.reportes.centro import celdas, preparar

        factura = Factura.objects.create(numero="PRUEBA-FACT-01", pedido=self.order,
                                         cliente=self.order.cliente, subtotal=100, total=100)
        for estado, monto in (("aprobado", 30), ("aprobado", 40), ("pendiente", 20), ("rechazado", 10)):
            PagoFactura.objects.create(factura=factura, monto=monto, metodo="efectivo", estado=estado)
        _, _, (filas, _, cifras, _) = preparar("facturacion", {"metodo": "efectivo"})
        self.assertEqual(filas.count(), 1)
        self.assertEqual(cifras["Valor vendido (COP)"], 100)
        _, _, (agrupado, columnas, _, _) = preparar("facturacion", {"agrupar": "metodo"})
        self.assertEqual(list(celdas(agrupado, columnas, "facturacion")),
                         [["Efectivo", "Facturación", 1, Decimal("70")]])
        _, _, (_, _, cifras, _) = preparar("pagos-factura", {})
        self.assertEqual(cifras["Importe recibido (COP)"], 70)
        self.assertEqual(cifras["Pendientes de verificación"], 1)
        Pago.objects.create(pedido=self.order, metodo=Pago.METODO_NEQUI, monto=45, estado=Pago.PENDIENTE)
        _, _, (pagos, columnas, _, _) = preparar("pagos", {"estado": "pendiente"})
        self.assertEqual({(fila[0], fila[6]) for fila in celdas(pagos, columnas, "pagos")},
                         {("Cobro de pedido", "Nequi"), ("Cobro de factura", "Efectivo")})
        _, _, (pagos, _, _, _) = preparar("pagos", {"estado": "pendiente", "operacion": "factura"})
        self.assertEqual(pagos.count(), 1)


    def test_movimientos_filtra_por_tipo_material_y_fecha(self):
        from apps.catalogo.models.movimientos import MovimientoInventario
        from apps.reportes.centro import preparar

        material = self.order.detalles.first().material
        for tipo, dia, cantidad in (("entrada", 10, 8), ("salida", 12, 2), ("salida", 14, 7)):
            MovimientoInventario.objects.create(
                material=material, tipo_movimiento=tipo, cantidad=cantidad,
                fecha_movimiento=datetime(2026, 3, dia, 15, tzinfo=timezone.utc),
            )
        _, _, (filas, _, cifras, _) = preparar("movimientos", {
            "desde": "2026-03-10", "hasta": "2026-03-12", "estado": "salida", "material": "construccion",
        })
        self.assertEqual(filas.count(), 1)
        self.assertEqual(cifras["Cantidad retirada"], 2)
        self.assertEqual(cifras["Cantidad ingresada"], 0)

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
                self.assertFalse(worksheet.tables)
                self.assertIsNone(worksheet.auto_filter.ref)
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

        response = self.client.get(reverse("reportes:reportes_clasico"), {"mes": "2026-03"})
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
        dashboard = reverse("reportes:reportes_clasico")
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

        dashboard = reverse("reportes:reportes_clasico")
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

        response = self.client.get(reverse("reportes:reportes_clasico"), {"consulta": "general"})
        self.assertContains(response, "Historial completo")
        self.assertContains(response, "01/05/2023 al 20/11/2026")
        self.assertEqual(response.context["total_ordenes"], 2)

        xml = self.client.get(reverse("reportes:exportar_reporte_xml", args=["pedidos"]), {"consulta": "general"})
        self.assertEqual(xml.status_code, 200)
        self.assertEqual({fila.findtext("id") for fila in ET.fromstring(xml.content)}, {str(self.order.pk), str(otro.pk)})

    def test_filtros_por_estado_en_pedidos_ventas_clientes_y_materiales(self):
        # Pedido pendiente de revisión (pago pendiente)
        Pago.objects.create(pedido=self.order, monto=Decimal("3703.68"), estado=Pago.PENDIENTE)

        # Pedido entregado
        entregado = Pedido.objects.create(
            usuario=self.order.usuario, cliente=self.order.cliente, estado=Pedido.ENTREGADO
        )
        # Pedido cancelado
        cancelado = Pedido.objects.create(
            usuario=self.order.usuario, cliente=self.order.cliente, estado=Pedido.CANCELADO
        )
        # Pedido pendiente con pago rechazado (pendiente de corrección)
        correccion = Pedido.objects.create(
            usuario=self.order.usuario, cliente=self.order.cliente, estado=Pedido.PENDIENTE
        )
        Pago.objects.create(pedido=correccion, monto=Decimal("1000"), estado=Pago.RECHAZADO)

        # Clientes adicionales con otro estado
        Usuario.objects.create_user(
            username="cliente_suspendido",
            email="suspendido@test.com",
            password="password123",
            nombres="Carlos",
            apellidos="Suspendido",
            documento="222333444",
            tipo_documento="CC",
            rol="cliente",
            estado="suspendido",
        )

        # Materiales adicionales con distintos estados y stock
        material_base = MaterialConstruccion.objects.first()
        Stock.objects.update_or_create(
            material=material_base, defaults={"cantidad_actual": 20, "stock_minimo": 5}
        )
        mat_critico = MaterialConstruccion.objects.create(
            catalogo=material_base.catalogo,
            nombre="Arena critica",
            unidad_medida=material_base.unidad_medida,
            descripcion="Material critico",
            precio_referencia=Decimal("500"),
            stock=2,
            estado="activo",
        )
        Stock.objects.update_or_create(
            material=mat_critico, defaults={"cantidad_actual": 2, "stock_minimo": 10}
        )
        mat_inactivo = MaterialConstruccion.objects.create(
            catalogo=material_base.catalogo,
            nombre="Cemento inactivo",
            unidad_medida=material_base.unidad_medida,
            descripcion="Material inactivo",
            precio_referencia=Decimal("800"),
            stock=0,
            estado="inactivo",
        )
        Stock.objects.update_or_create(
            material=mat_inactivo, defaults={"cantidad_actual": 0, "stock_minimo": 5}
        )

        # Panel general muestra selectores de estado y conteos en las 4 tarjetas
        panel = self.client.get(reverse("reportes:reportes_clasico"), {"consulta": "general"})
        self.assertEqual(panel.status_code, 200)
        self.assertContains(panel, 'id="filtro-reporte-pedidos"')
        self.assertContains(panel, 'id="filtro-reporte-ventas"')
        self.assertContains(panel, 'id="filtro-reporte-materiales"')
        self.assertContains(panel, 'id="filtro-reporte-clientes"')
        self.assertContains(panel, "Pendientes de revisión (1)")
        self.assertContains(panel, "Entregados (1)")
        self.assertContains(panel, "Cancelados (1)")

        # Pedidos y Ventas filtrados por estado en XML, Excel y PDF
        for tipo in ("pedidos", "ventas"):
            xml_ent = self.client.get(
                reverse("reportes:exportar_reporte_xml", args=[tipo]),
                {"consulta": "general", "estado": "entregado"},
            )
            self.assertEqual(xml_ent.status_code, 200)
            root = ET.fromstring(xml_ent.content)
            self.assertEqual(root.attrib.get("filtro"), "entregado")
            self.assertEqual([item.findtext("id") for item in root], [str(entregado.pk)])

            xml_rev = self.client.get(
                reverse("reportes:exportar_reporte_xml", args=[tipo]),
                {"consulta": "general", "estado": "pendiente_revision"},
            )
            self.assertEqual(
                [item.findtext("id") for item in ET.fromstring(xml_rev.content)],
                [str(self.order.pk)],
            )

            xml_corr = self.client.get(
                reverse("reportes:exportar_reporte_xml", args=[tipo]),
                {"consulta": "general", "estado": "pendiente_correccion_pago"},
            )
            self.assertEqual(
                [item.findtext("id") for item in ET.fromstring(xml_corr.content)],
                [str(correccion.pk)],
            )

            xml_todos = self.client.get(
                reverse("reportes:exportar_reporte_xml", args=[tipo]),
                {"consulta": "general"},
            )
            self.assertEqual(
                {item.findtext("id") for item in ET.fromstring(xml_todos.content)},
                {str(self.order.pk), str(entregado.pk), str(cancelado.pk), str(correccion.pk)},
            )

        # Excel y PDF incluyen el filtro en la cabecera y el nombre del archivo
        excel_canc = self.client.get(
            reverse("reportes:exportar_reporte_excel", args=["pedidos"]),
            {"consulta": "general", "estado": "cancelado"},
        )
        self.assertEqual(excel_canc.status_code, 200)
        self.assertIn("reporte_pedidos_cancelado_", excel_canc["Content-Disposition"])
        ws = openpyxl.load_workbook(BytesIO(excel_canc.content)).active
        self.assertEqual(ws["D5"].value, "Registros: 1")
        self.assertIn("Filtro: Cancelados", ws["A5"].value)
        self.assertEqual(ws["A9"].value, cancelado.pk)

        with patch("reportlab.rl_config.pageCompression", 0):
            pdf_rev = self.client.get(
                reverse("reportes:exportar_reporte_pdf", args=["pedidos"]),
                {"consulta": "general", "estado": "pendiente_revision"},
            )
        self.assertEqual(pdf_rev.status_code, 200)
        self.assertIn("reporte_pedidos_pendiente_revision_", pdf_rev["Content-Disposition"])
        self.assertIn(b"Registros: 1", pdf_rev.content)

        # Clientes filtrados por estado
        xml_cli = self.client.get(
            reverse("reportes:exportar_reporte_xml", args=["clientes"]),
            {"consulta": "general", "estado": "suspendido"},
        )
        self.assertEqual(xml_cli.status_code, 200)
        self.assertEqual(
            [item.findtext("email") for item in ET.fromstring(xml_cli.content)],
            ["suspendido@test.com"],
        )

        # Materiales filtrados por estado y nivel de stock
        xml_mat_inact = self.client.get(
            reverse("reportes:exportar_reporte_xml", args=["materiales"]),
            {"consulta": "general", "estado": "inactivo"},
        )
        self.assertEqual(
            [item.findtext("id") for item in ET.fromstring(xml_mat_inact.content)],
            [str(mat_inactivo.pk)],
        )
        xml_mat_crit = self.client.get(
            reverse("reportes:exportar_reporte_xml", args=["materiales"]),
            {"consulta": "general", "estado": "critico"},
        )
        self.assertEqual(
            {item.findtext("id") for item in ET.fromstring(xml_mat_crit.content)},
            {str(mat_critico.pk), str(mat_inactivo.pk)},
        )
        xml_mat_disp = self.client.get(
            reverse("reportes:exportar_reporte_xml", args=["materiales"]),
            {"consulta": "general", "estado": "disponible"},
        )
        self.assertEqual(
            [item.findtext("id") for item in ET.fromstring(xml_mat_disp.content)],
            [str(material_base.pk)],
        )

        # Estado inválido devuelve 400
        bad = self.client.get(
            reverse("reportes:exportar_reporte_pdf", args=["pedidos"]),
            {"consulta": "general", "estado": "no_existe"},
        )
        self.assertEqual(bad.status_code, 400)
