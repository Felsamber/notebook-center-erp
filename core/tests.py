"""Pruebas del comando idempotente de datos iniciales del sistema."""

from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from core.management.commands.seed_sistema import Command as SeedSistemaCommand
from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
)
from usuarios.models import Usuario


class SeedSistemaTests(TestCase):
    def test_seed_adopta_el_almacen_principal_existente_sin_crear_duplicado(self):
        anterior = Almacen.objects.create(
            codigo="ALM-01",
            nombre="Almacén anterior",
            direccion="Dirección anterior",
            es_principal=True,
        )

        principal = SeedSistemaCommand()._obtener_almacen({})

        self.assertEqual(principal.pk, anterior.pk)
        self.assertEqual(principal.codigo, "ALM-DEMO")
        self.assertEqual(principal.nombre, "Almacén Central de Demostración")
        self.assertTrue(principal.es_principal)
        self.assertEqual(Almacen.objects.count(), 1)

    def test_seed_crea_datos_iniciales_y_es_idempotente(self):
        primera_salida = StringIO()
        call_command("seed_sistema", stdout=primera_salida)

        self.assertEqual(
            Almacen.objects.get(codigo="ALM-DEMO").nombre,
            "Almacén Central de Demostración",
        )
        self.assertTrue(Almacen.objects.get(codigo="ALM-DEMO").es_principal)
        self.assertEqual(Marca.objects.count(), 8)
        self.assertEqual(Categoria.objects.count(), 3)
        self.assertEqual(Usuario.objects.count(), 7)
        self.assertEqual(Producto.objects.count(), 9)
        self.assertEqual(ItemSerializado.objects.count(), 30)
        self.assertEqual(MovimientoInventario.objects.count(), 3)

        propietario = Usuario.objects.get(username="propietario.demo")
        self.assertEqual(propietario.rol, Usuario.Rol.PROPIETARIO)
        self.assertTrue(propietario.is_staff)
        self.assertTrue(propietario.has_usable_password())

        for producto in Producto.objects.all():
            self.assertTrue(producto.es_serializado)
            self.assertTrue(producto.publicado_web)
            unidades = ItemSerializado.objects.filter(
                producto=producto,
                estado=ItemSerializado.Estado.DISPONIBLE,
                    almacen__codigo="ALM-DEMO",
            ).count()
            if producto.sku.startswith("GAM-"):
                self.assertEqual(producto.existencias, 0)
                self.assertEqual(unidades, 0)
                self.assertGreater(producto.precio_venta, 0)
                self.assertIn("Precio referencial", producto.descripcion)
                self.assertIn("Fuente:", producto.descripcion)
            else:
                self.assertEqual(producto.existencias, 10)
                self.assertEqual(unidades, 10)

        segunda_salida = StringIO()
        call_command("seed_sistema", stdout=segunda_salida)

        self.assertEqual(Usuario.objects.count(), 7)
        self.assertEqual(Producto.objects.count(), 9)
        self.assertEqual(ItemSerializado.objects.count(), 30)
        self.assertEqual(MovimientoInventario.objects.count(), 3)
        self.assertNotIn("Contraseñas temporales", segunda_salida.getvalue())
