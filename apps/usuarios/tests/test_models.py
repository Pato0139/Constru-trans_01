from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.logistica.models import ConductorVehiculo, Vehiculo
from apps.usuarios.models import EPS, Conductor, Usuario


class UsuarioModelTests(TestCase):
    def test_crear_usuario_normal(self):
        """Prueba que se puede crear un usuario correctamente"""
        usuario = Usuario.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="password123",
            nombres="Test",
            apellidos="User",
            documento="12345678",
            tipo_documento="CC",
            rol="cliente",
        )
        self.assertEqual(usuario.username, "testuser")
        self.assertEqual(usuario.email, "test@example.com")
        self.assertTrue(usuario.check_password("password123"))

    def test_documento_normalizado_bloquea_variantes_y_respeta_tipo(self):
        base = Usuario.objects.create_user(
            username="doc-base", password="password123", nombres="Ana", apellidos="Uno",
            documento="12345678", tipo_documento="CC", rol="cliente",
        )
        with self.assertRaises(ValidationError):
            Usuario.objects.create_user(
                username="doc-duplicado", password="password123", nombres="Ana", apellidos="Dos",
                documento="12.345.678", tipo_documento="CC", rol="cliente",
            )
        otro_tipo = Usuario.objects.create_user(
            username="doc-otro-tipo", password="password123", nombres="Ana", apellidos="Tres",
            documento=base.documento, tipo_documento="CE", rol="cliente",
        )
        self.assertEqual(otro_tipo.tipo_documento, "CE")

    def test_usuario_tiene_iniciales(self):
        """Prueba la propiedad iniciales"""
        usuario = Usuario.objects.create_user(
            username="testuser",
            email="test@example.com",
            password="password123",
            nombres="Juan Carlos",
            apellidos="Perez",
            documento="12345678",
            tipo_documento="CC",
            rol="cliente",
        )
        self.assertEqual(usuario.iniciales, "JC")


class ConductorModelTests(TestCase):
    def test_crear_conductor(self):
        """Prueba crear un conductor con su perfil"""
        EPS.objects.create(
            codigo_eps="EPS001",
            numero_seguro="123456",
            ciudad="Tunja",
            direccion="Calle 1",
            telefono="123456",
            correo="eps@test.com",
        )
        usuario = Usuario.objects.create_user(
            username="conductor1",
            email="conductor@test.com",
            password="password123",
            nombres="Conductor",
            apellidos="Test",
            documento="987654",
            tipo_documento="CC",
            rol="conductor",
        )
        conductor = usuario.perfil_conductor
        self.assertEqual(conductor.usuario, usuario)
        self.assertEqual(conductor.numero_licencia, f"PEND-{usuario.id}")

    def test_ensure_for_user_crea_perfil_para_usuario_persistido(self):
        usuario = Usuario.objects.create_user(
            username="conductor_test",
            email="conductor.test@example.com",
            password="password123",
            nombres="Conductor",
            apellidos="Prueba",
            documento="123456789",
            tipo_documento="CC",
            rol="conductor",
        )

        Conductor.objects.filter(usuario=usuario).delete()
        conductor, created = Conductor.ensure_for_user(usuario)

        self.assertTrue(created)
        self.assertEqual(conductor.usuario_id, usuario.id)
        self.assertTrue(Conductor.objects.filter(usuario=usuario).exists())

    def test_ensure_for_user_rechaza_usuario_no_persistido(self):
        usuario = Usuario.objects.create_user(
            username="conductor_eliminado",
            email="conductor.eliminado@example.com",
            password="password123",
            nombres="Conductor",
            apellidos="Eliminado",
            documento="987654321",
            tipo_documento="CC",
            rol="conductor",
        )
        usuario.delete()

        with self.assertRaises(ValueError):
            Conductor.ensure_for_user(usuario)


class VehiculoModelTests(TestCase):
    def test_crear_vehiculo(self):
        """Prueba crear un vehículo"""
        vehiculo = Vehiculo.objects.create(
            placa="ABC123",
            marca="Toyota",
            modelo="Hiace",
            tipo_vehiculo="Bolqueta",
            capacidad_carga=10.00,
            estado="disponible",
        )
        self.assertEqual(vehiculo.placa, "ABC123")
        self.assertEqual(vehiculo.id, vehiculo.id_vehiculo)

    def test_placa_normalizada_no_acepta_separadores_equivalentes(self):
        Vehiculo.objects.create(
            placa="ABC123", marca="Toyota", modelo="Hiace", tipo_vehiculo="Bolqueta",
            capacidad_carga=10.00, estado="disponible",
        )
        with self.assertRaises(ValidationError):
            Vehiculo.objects.create(
                placa="ABC-123", marca="Ford", modelo="F150", tipo_vehiculo="Camion",
                capacidad_carga=10.00, estado="disponible",
            )


class ConductorVehiculoModelTests(TestCase):
    def test_asignar_vehiculo(self):
        """Prueba la asignación de vehículo a conductor"""
        usuario = Usuario.objects.create_user(
            username="conductor2",
            email="conductor2@test.com",
            password="password123",
            nombres="Conductor",
            apellidos="Dos",
            documento="111222333",
            tipo_documento="CC",
            rol="conductor",
        )
        conductor, created = Conductor.ensure_for_user(usuario)
        self.assertFalse(created)
        vehiculo = Vehiculo.objects.create(
            placa="DEF456",
            marca="Nissan",
            modelo="D21",
            tipo_vehiculo="Camion",
            capacidad_carga=8.00,
            estado="disponible",
        )
        asignacion = ConductorVehiculo.objects.create(conductor=conductor, vehiculo=vehiculo)
        self.assertEqual(asignacion.conductor, conductor)
        self.assertEqual(asignacion.vehiculo, vehiculo)
        self.assertIsNone(asignacion.fecha_fin)
