from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.test import TestCase

from apps.catalogo.forms import CatalogoForm, MaterialForm
from apps.catalogo.models import Catalogo, Marca, MaterialConstruccion, Stock, UnidadMedida


class CatalogoModelsTests(TestCase):
    def test_categoria_exige_separar_las_palabras_de_los_numeros(self):
        for nombre in ("Nit40g3No", "nitrogen0", "ni5trogeno"):
            with self.subTest(nombre=nombre):
                formulario = CatalogoForm({"codigo_catalogo": "ERT-CEM", "nombre_empresa": nombre})
                self.assertIn("nombre_empresa", formulario.errors)

        formulario = CatalogoForm({"codigo_catalogo": "ACER60", "nombre_empresa": "Acero grado 60"})
        self.assertTrue(formulario.is_valid(), formulario.errors)

    def test_categoria_rechaza_nombres_duplicados_al_crear_y_editar(self):
        original = Catalogo.objects.create(codigo_catalogo="CAT1", nombre_empresa="Nitrógeno líquido")
        otra = Catalogo.objects.create(codigo_catalogo="CAT2", nombre_empresa="Cementos")
        datos = {"codigo_catalogo": "CAT3", "nombre_empresa": "  NITROGENO   LIQUIDO  "}

        self.assertIn("nombre_empresa", CatalogoForm(datos).errors)
        self.assertIn("nombre_empresa", CatalogoForm(datos, instance=otra).errors)

        formulario = CatalogoForm(datos, instance=original)
        self.assertTrue(formulario.is_valid(), formulario.errors)
        self.assertEqual(formulario.save().pk, "CAT1")
        self.assertFalse(Catalogo.objects.filter(pk="CAT3").exists())

    def test_categoria_revalida_el_nombre_al_guardar(self):
        formulario = CatalogoForm({"codigo_catalogo": "CAT2", "nombre_empresa": "Nitrogeno"})
        self.assertTrue(formulario.is_valid(), formulario.errors)
        Catalogo.objects.create(codigo_catalogo="CAT1", nombre_empresa="Nitrógeno")

        with self.assertRaises(ValidationError):
            formulario.save()
        self.assertFalse(Catalogo.objects.filter(pk="CAT2").exists())

    def test_categoria_bloquea_duplicados_por_tildes_espacios_y_mayusculas(self):
        Catalogo.objects.create(codigo_catalogo="HIDRO", nombre_empresa="Hidrógel")
        for nombre in ("HIDROGEL", " hidrogel ", "Hidrogel"):
            with self.subTest(nombre=nombre):
                formulario = CatalogoForm({"codigo_catalogo": "NUEVO1", "nombre_empresa": nombre})
                self.assertFalse(formulario.is_valid())
                self.assertIn("nombre_empresa", formulario.errors)

    def test_categoria_similar_advierte_pero_permita_continuar(self):
        Catalogo.objects.create(codigo_catalogo="HIDRO", nombre_empresa="Hidrogel")
        formulario = CatalogoForm({"codigo_catalogo": "HIDRO2", "nombre_empresa": "HidrogelX"})
        self.assertTrue(formulario.is_valid(), formulario.errors)
        self.assertEqual(formulario.similitudes[0]["codigo"], "HIDRO")
        self.assertEqual(formulario.save().nombre_empresa, "HidrogelX")

    def test_codigo_categoria_se_normaliza_antes_de_persistir(self):
        categoria = Catalogo.objects.create(codigo_catalogo="  nuevo1  ", nombre_empresa="Prueba")
        self.assertEqual(categoria.codigo_catalogo, "NUEVO1")
        with self.assertRaises(ValidationError):
            Catalogo.objects.create(codigo_catalogo="Nuevo1", nombre_empresa="Otra prueba")

    def test_restriccion_de_base_de_datos_bloquea_alta_directa_equivalente(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Catalogo.objects.bulk_create([
                    Catalogo(
                        codigo_catalogo="DIRECT1", nombre_empresa="Hidrogel",
                        codigo_catalogo_normalizado="DIRECT1", nombre_empresa_normalizado="hidrogel",
                    ),
                    Catalogo(
                        codigo_catalogo="DIRECT2", nombre_empresa="HIDROGEL",
                        codigo_catalogo_normalizado="DIRECT2", nombre_empresa_normalizado="hidrogel",
                    ),
                ])

    def test_crear_unidad_medida(self):
        unidad = UnidadMedida.objects.create(
            codigo="M3", nombre="Metros cúbicos", abreviatura="m3", activa=True
        )
        self.assertEqual(unidad.codigo, "M3")
        self.assertEqual(unidad.abreviatura, "m3")

    def test_crear_material(self):
        unidad = UnidadMedida.objects.create(codigo="M3", nombre="Metros cúbicos", abreviatura="m3")
        material = MaterialConstruccion.objects.create(
            nombre="Arena",
            unidad_medida=unidad,
            descripcion="Arena gruesa",
            precio_referencia=50000,
        )
        self.assertEqual(material.nombre, "Arena")
        self.assertEqual(material.unidad_medida, unidad)

    def test_crear_stock(self):
        unidad = UnidadMedida.objects.create(codigo="M3", nombre="Metros cúbicos", abreviatura="m3")
        material = MaterialConstruccion.objects.create(
            nombre="Arena",
            unidad_medida=unidad,
            descripcion="Arena gruesa",
            precio_referencia=50000,
        )
        stock = Stock.objects.create(
            material=material, cantidad_actual=100, stock_minimo=10, ubicacion="Almacén 1"
        )
        self.assertEqual(stock.material, material)
        self.assertEqual(stock.cantidad_actual, 100)
        self.assertEqual(stock.id, material.cod_material)

    def test_stock_con_actualizacion_atomica_sincroniza_material(self):
        unidad = UnidadMedida.objects.create(
            codigo="UND",
            nombre="Unidad",
            abreviatura="u",
        )
        material = MaterialConstruccion.objects.create(
            nombre="Bloque",
            unidad_medida=unidad,
            descripcion="Bloque de prueba",
            precio_referencia=5000,
        )
        stock = Stock.objects.create(material=material, cantidad_actual=4)

        stock.cantidad_actual = F("cantidad_actual") + 3
        stock.save()

        material.refresh_from_db()
        stock.refresh_from_db()
        self.assertEqual(stock.cantidad_actual, 7)
        self.assertEqual(material.stock, 7)

    def test_formulario_material_crea_stock_y_ubicacion(self):
        unidad = UnidadMedida.objects.create(
            codigo="UND",
            nombre="Unidad",
            abreviatura="u",
        )

        form = MaterialForm(
            data={
                "nombre": "Piedra triturada",
                "unidad_medida": unidad.pk,
                "descripcion": "Material de prueba",
                "precio_referencia": "25000.00",
                "stock": 7,
                "stock_minimo": 12,
                "ubicacion": "Bodega QA",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        material = form.save()

        self.assertEqual(material.stock_info.cantidad_actual, 7)
        self.assertEqual(material.stock_info.stock_minimo, 12)
        self.assertEqual(material.stock_info.ubicacion, "Bodega QA")

    def test_material_duplicado_en_su_ambito_se_bloquea_y_similar_solo_advierte(self):
        unidad = UnidadMedida.objects.create(codigo="M3", nombre="Metros cúbicos", abreviatura="m3")
        MaterialConstruccion.objects.create(
            nombre="Hidrógel", unidad_medida=unidad, descripcion="Prueba", precio_referencia=1000
        )
        data = {
            "nombre": "HIDROGEL", "unidad_medida": unidad.pk, "descripcion": "Prueba",
            "precio_referencia": "1000", "stock": 0, "stock_minimo": 0, "ubicacion": "",
        }
        duplicate = MaterialForm(data=data)
        self.assertFalse(duplicate.is_valid())
        self.assertIn("nombre", duplicate.errors)

        data["nombre"] = "HidrogelX"
        similar = MaterialForm(data=data)
        self.assertTrue(similar.is_valid(), similar.errors)
        self.assertEqual(similar.similitudes[0]["nombre"], "Hidrógel")

    def test_crear_producto_regresa_al_registro_creado(self):
        from django.urls import reverse

        from apps.compras.models import Proveedor
        from apps.usuarios.models import Usuario

        admin = Usuario.objects.create_user(
            username="catalogo-admin", documento="11223344", rol="admin"
        )
        self.client.force_login(admin)
        unidad = UnidadMedida.objects.create(codigo="UND", nombre="Unidad", abreviatura="u")
        proveedor = Proveedor.objects.create(nombre_empresa="Proveedor local", nit="900123456", telefono="3001234567")
        response = self.client.post(
            reverse("catalogo:crear_material"),
            {
                "nombre": "Yogurt de prueba",
                "proveedor": proveedor.pk,
                "costo_compra": "2150.50",
                "unidad_medida": unidad.pk,
                "descripcion": "Producto de prueba",
                "precio_referencia": "3000.00",
                "stock": 40,
                "stock_minimo": 10,
            },
        )
        material = MaterialConstruccion.objects.get(nombre="Yogurt de prueba")
        self.assertEqual(str(material.proveedores_ofertantes.get(proveedor=proveedor).precio_actual), "2150.50")
        self.assertEqual(response.url, reverse("catalogo:materiales_lista") + f"?id={material.pk}")
        self.assertEqual(material.stock_info.cantidad_actual, 40)

        api = self.client.get(
            reverse("catalogo:api_materiales_listado"),
            {"id": material.pk, "draw": 3, "start": 0, "length": 10},
        ).json()
        self.assertEqual(api["recordsFiltered"], 1)
        self.assertEqual([item["id"] for item in api["data"]], [material.pk])

    def test_catalogo_conserva_origen_acordado_al_paginar(self):
        from unittest.mock import patch

        from django.conf import settings
        from django.db import OperationalError
        from django.test import RequestFactory

        from apps.catalogo.views.api_views import api_materiales_listado
        from apps.usuarios.models import Usuario

        request = RequestFactory().get("/catalogo/api/materiales/listado/", {"base": "remota", "start": 10})
        request.user = Usuario(pk=1, username="admin-paginas", rol="admin")

        with (
            patch.dict(settings.DATABASES, {"remota": {}}),
            patch("apps.catalogo.views.api_views.router", **{"db_for_read.return_value": "local"}) as router,
            patch("apps.catalogo.views.api_views._materiales_listado", side_effect=OperationalError) as listado,
        ):
            response = api_materiales_listado(request)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(listado.call_args.args[1], "remota")
            router.db_for_read.assert_not_called()

            with patch("apps.catalogo.views.api_views.get_db_preference", return_value="local"):
                response = api_materiales_listado(request)
            self.assertEqual(response.status_code, 409)
            listado.assert_called_once()

    def test_catalogo_combina_estado_precio_y_stock(self):
        from django.urls import reverse

        from apps.usuarios.models import Usuario

        admin = Usuario.objects.create_user(username="admin-filtros", documento="12345987", rol="admin")
        self.client.force_login(admin)
        unidad = UnidadMedida.objects.create(codigo="UND", nombre="Unidad", abreviatura="u")
        for nombre, precio, estado, stock, minimo in (
            ("Arena baja", 2500, "activo", 5, 5),
            ("Arena agotada", 2500, "activo", 0, 5),
            ("Arena desactivada", 2500, "inactivo", 5, 5),
            ("Arena costosa", 3500, "activo", 5, 5),
        ):
            producto = MaterialConstruccion.objects.create(
                nombre=nombre, precio_referencia=precio, unidad_medida=unidad, estado=estado
            )
            Stock.objects.create(material=producto, cantidad_actual=stock, stock_minimo=minimo)
        MaterialConstruccion.objects.create(
            nombre="Arena disponible", precio_referencia=2500, unidad_medida=unidad, stock=3
        )
        url = reverse("catalogo:api_materiales_listado")
        for stock, expected in (
            ("bajo", "Arena baja"),
            ("agotado", "Arena agotada"),
            ("disponible", "Arena disponible"),
        ):
            response = self.client.get(
                url, {"material": "Arena", "estado": "activo", "precio_min": 2500,
                      "precio_max": 2500, "stock": stock},
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["recordsFiltered"], 1)
            self.assertEqual(response.json()["data"][0]["material"], expected)
        self.assertEqual(self.client.get(url, {"precio_min": 3000, "precio_max": 1000}).status_code, 400)

    def test_catalogo_filtra_por_nombre_parcial_de_marca(self):
        from django.urls import reverse

        from apps.usuarios.models import Usuario

        admin = Usuario.objects.create_user(username="admin-marca", documento="12345789", rol="admin")
        self.client.force_login(admin)
        unidad = UnidadMedida.objects.create(codigo="UND", nombre="Unidad", abreviatura="u")
        central = Marca.objects.create(nombre="Cementos Central")
        norte = Marca.objects.create(nombre="Cementos Norte")
        for nombre, marca, estado in (
            ("Cemento", central, "activo"),
            ("Cal", central, "inactivo"),
            ("Mortero", norte, "activo"),
            ("Arena", None, "activo"),
        ):
            MaterialConstruccion.objects.create(
                nombre=nombre, marca=marca, estado=estado, unidad_medida=unidad, precio_referencia=2500,
            )

        filtros = {"marca": "CENTR", "estado": "activo"}
        pagina = self.client.get(reverse("catalogo:materiales_lista"), filtros)
        self.assertContains(pagina, 'name="marca"')
        self.assertContains(pagina, 'value="CENTR"')

        respuesta = self.client.get(reverse("catalogo:api_materiales_listado"), filtros)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["recordsFiltered"], 1)
        self.assertEqual(respuesta.json()["data"][0]["marca"], "Cementos Central")

    def test_catalogo_precio_maximo_redondo_incluye_su_millar(self):
        from django.urls import reverse

        from apps.usuarios.models import Usuario

        admin = Usuario.objects.create_user(username="admin-precios", documento="12345904", rol="admin")
        self.client.force_login(admin)
        unidad = UnidadMedida.objects.create(codigo="UND", nombre="Unidad", abreviatura="u")
        for precio in (19900, 20000, 20500, 20900, 21000):
            MaterialConstruccion.objects.create(
                nombre=f"Producto {precio}", precio_referencia=precio, unidad_medida=unidad
            )
        url = reverse("catalogo:api_materiales_listado")
        for minimo, maximo, esperados in (
            (20000, 20000, [20000, 20500, 20900]),
            (20500, 20000, [20500, 20900]),
            (20000, 20500, [20000, 20500]),
        ):
            response = self.client.get(url, {"precio_min": minimo, "precio_max": maximo})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                [fila["material"] for fila in response.json()["data"]],
                [f"Producto {precio}" for precio in esperados],
            )
