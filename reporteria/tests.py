"""Pruebas de acceso y agregaciones base del tablero de gestión."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from facturacion.models import EstadoFactura, Factura
from facturacion.services import orquestar_venta_facturada
from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
)
from inventario.services import (
    crear_reserva_temporal,
    registrar_ingreso_compra,
    registrar_salida,
)
from servicio_tecnico.models import EstadoOrdenServicio, OrdenServicio
from usuarios.models import Usuario

from .services import obtener_tablero_gestion


class ReporteriaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.propietario = Usuario.objects.create_user(
            username="propietario-reporte",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.PROPIETARIO,
        )
        cls.administrador = Usuario.objects.create_user(
            username="admin-reporte",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        cls.ventas = Usuario.objects.create_user(
            username="ventas-reporte",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )

    def test_tablero_vacio_devuelve_metricas_con_valores_neutrales(self):
        tablero = obtener_tablero_gestion(date(2026, 1, 1), date(2026, 1, 31))

        self.assertEqual(tablero["ventas_netas"], Decimal("0.00"))
        self.assertEqual(tablero["costo_mercaderia_vendida"], Decimal("0.00"))
        self.assertEqual(tablero["margen_utilidad_real"], Decimal("0.00"))
        self.assertTrue(tablero["costos_completos"])
        self.assertIsNone(tablero["tiempo_promedio_resolucion"])
        self.assertEqual(tablero["cantidad_reparaciones_resueltas"], 0)

    def test_rechaza_rango_de_fechas_invertido(self):
        with self.assertRaises(ValueError):
            obtener_tablero_gestion(date(2026, 2, 1), date(2026, 1, 1))

    def _crear_venta_para_tablero(self, costo_unitario=None):
        vendedor = Usuario.objects.create_user(
            username="vendedor-tablero",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        categoria = Categoria.objects.create(nombre="Accesorios tablero")
        marca = Marca.objects.create(nombre="Marca tablero")
        almacen = Almacen.objects.create(codigo="TAB-01", nombre="Almacén tablero")
        producto = Producto.objects.create(
            sku="TAB-001",
            nombre="Producto para reporte",
            categoria=categoria,
            marca=marca,
            precio_venta=Decimal("113.00"),
            precio_costo=Decimal("50.00"),
        )
        registrar_ingreso_compra(
            producto.pk, almacen.pk, 3, vendedor, "INGRESO-TEST"
        )
        reserva = crear_reserva_temporal(producto.pk, 1, self.ventas.pk)
        parametros_costo = (
            {"costo_unitario": costo_unitario}
            if costo_unitario is not None
            else {}
        )
        orquestar_venta_facturada(
            reserva.pk,
            vendedor,
            {
                "nit": "123456789",
                "razon_social": "Cliente de prueba",
                "codigo_tipo_documento": "NIT",
            },
            **parametros_costo,
        )
        return categoria, marca, producto

    def test_tablero_usa_costo_historico_capturado_en_salida(self):
        categoria, marca, _producto = self._crear_venta_para_tablero(
            Decimal("50.00")
        )
        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)

        self.assertEqual(tablero["ventas_netas"], Decimal("100.00"))
        self.assertEqual(tablero["costo_mercaderia_vendida"], Decimal("50.00"))
        self.assertEqual(tablero["margen_utilidad_real"], Decimal("50.00"))
        self.assertTrue(tablero["costos_completos"])
        self.assertEqual(
            tablero["rotacion_por_categoria"][0]["nombre"], categoria.nombre
        )
        self.assertEqual(
            tablero["rotacion_por_categoria"][0]["unidades_vendidas"], 1
        )
        self.assertEqual(
            tablero["rotacion_por_categoria"][0]["inventario_promedio_unidades"],
            Decimal("1.00"),
        )
        self.assertEqual(
            tablero["rotacion_por_categoria"][0]["rotacion"], Decimal("1.00")
        )
        self.assertEqual(tablero["rotacion_por_marca"][0]["nombre"], marca.nombre)

    def test_tablero_no_inventa_costo_historico_ausente(self):
        _categoria, _marca, producto = self._crear_venta_para_tablero()

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)

        self.assertIsNone(tablero["costo_mercaderia_vendida"])
        self.assertIsNone(tablero["margen_utilidad_real"])
        self.assertFalse(tablero["costos_completos"])
        self.assertEqual(tablero["costos_pendientes"][0]["sku"], producto.sku)

    def test_excluye_factura_anulada_de_ventas_netas(self):
        self._crear_venta_para_tablero(Decimal("50.00"))
        factura = Factura.objects.get()
        factura.estado = EstadoFactura.ANULADA
        factura.save(update_fields=["estado"])

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)

        self.assertEqual(tablero["ventas_netas"], Decimal("0.00"))

    @override_settings(FACTURACION_SIN_DISPONIBLE=False)
    def test_incluye_factura_en_contingencia_y_rango_inclusivo(self):
        self._crear_venta_para_tablero(Decimal("50.00"))
        factura = Factura.objects.get()
        self.assertEqual(
            factura.estado, EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA
        )

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)
        anterior = obtener_tablero_gestion(
            hoy - timedelta(days=1), hoy - timedelta(days=1)
        )

        self.assertEqual(tablero["ventas_netas"], Decimal("100.00"))
        self.assertEqual(anterior["ventas_netas"], Decimal("0.00"))

    def test_reconciliacion_detecta_salida_de_kardex_sin_factura(self):
        _categoria, _marca, producto = self._crear_venta_para_tablero(
            Decimal("50.00")
        )
        registrar_salida(
            producto_id=producto.pk,
            cantidad=1,
            tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
            usuario=self.administrador,
            referencia="SALIDA-SIN-FACTURA",
        )

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)

        self.assertIsNone(tablero["costo_mercaderia_vendida"])
        self.assertFalse(tablero["costos_completos"])
        self.assertIn("no concilian", tablero["costos_pendientes"][0]["motivo"])

    def test_costo_de_producto_serializado_se_toma_de_la_unidad(self):
        vendedor = Usuario.objects.create_user(
            username="vendedor-serial-tablero",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        categoria = Categoria.objects.create(nombre="Serial tablero")
        marca = Marca.objects.create(nombre="Marca serial tablero")
        almacen = Almacen.objects.create(codigo="TAB-SER", nombre="Almacén serial")
        producto = Producto.objects.create(
            sku="TAB-SER-001",
            nombre="Equipo serializado reporte",
            categoria=categoria,
            marca=marca,
            es_serializado=True,
            precio_venta=Decimal("113.00"),
        )
        registrar_ingreso_compra(
            producto.pk,
            almacen.pk,
            1,
            vendedor,
            "OC-TAB-SER",
            lista_series=["SERIE-TAB-001"],
            costo_unitario=Decimal("70.00"),
        )
        reserva = crear_reserva_temporal(producto.pk, 1, self.ventas.pk)
        orquestar_venta_facturada(
            reserva.pk,
            vendedor,
            {
                "nit": "123456789",
                "razon_social": "Cliente de prueba",
                "codigo_tipo_documento": "NIT",
            },
        )

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy, hoy)

        self.assertEqual(tablero["costo_mercaderia_vendida"], Decimal("70.00"))
        self.assertEqual(tablero["margen_utilidad_real"], Decimal("30.00"))

    def test_tiempo_promedio_de_reparacion_usa_fecha_entrega_menos_creacion(self):
        categoria = Categoria.objects.create(nombre="Taller tablero")
        producto = Producto.objects.create(
            sku="TALLER-TAB-001",
            nombre="Equipo para orden",
            categoria=categoria,
            es_serializado=True,
        )
        item = ItemSerializado.objects.create(
            numero_serie="SERIE-TALLER-TAB",
            producto=producto,
            estado=ItemSerializado.Estado.VENDIDO,
        )
        base = timezone.now() - timedelta(days=1)
        duraciones = (timedelta(hours=2), timedelta(hours=4))
        for indice, duracion in enumerate(duraciones, start=1):
            creado = base + timedelta(hours=indice)
            with patch("django.utils.timezone.now", return_value=creado):
                OrdenServicio.objects.create(
                    numero=f"OS-TAB-{indice}",
                    item_serializado=item,
                    cliente=self.ventas,
                    tecnico=self.administrador,
                    estado=EstadoOrdenServicio.ENTREGADO,
                    falla_reportada="No enciende.",
                    fecha_recepcion=creado,
                    fecha_entrega=creado + duracion,
                )

        hoy = timezone.localdate()
        tablero = obtener_tablero_gestion(hoy - timedelta(days=2), hoy)

        self.assertEqual(tablero["cantidad_reparaciones_resueltas"], 2)
        self.assertEqual(
            tablero["tiempo_promedio_resolucion"], timedelta(hours=3)
        )

    def test_usuario_no_autenticado_es_enviado_al_login(self):
        respuesta = self.client.get(reverse("reporteria:tablero_gestion"))

        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/admin/login/", respuesta.url)

    def test_usuario_sin_rol_autorizado_recibe_403(self):
        self.client.force_login(self.ventas)

        respuesta = self.client.get(reverse("reporteria:tablero_gestion"))

        self.assertEqual(respuesta.status_code, 403)

    def test_propietario_y_administrador_pueden_consultar(self):
        for usuario in (self.propietario, self.administrador):
            with self.subTest(rol=usuario.rol):
                self.client.force_login(usuario)
                respuesta = self.client.get(reverse("reporteria:tablero_gestion"))
                self.assertEqual(respuesta.status_code, 200)
