"""Pruebas de la orquestación fiscal y de las invariantes de facturación.

Cubren el flujo completo de AGENTS.md: confirmar pago → descontar stock →
generar XML → firmar → enviar al SIN → emitir o entrar en contingencia, y la
reversión total cuando el SIN rechaza el documento o falla la firma.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone

from core.exceptions import RegistroInmutable
from inventario.exceptions import ReservaNoEncontrada, ReservaVencida
from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
    Reserva,
)
from inventario.services import crear_reserva_temporal, registrar_ingreso_compra
from usuarios.models import Usuario

from .exceptions import (
    DatosClienteInvalidos,
    ErrorFirmaDigital,
    FacturaRechazadaError,
    FacturacionError,
    FacturaYaEmitida,
)
from .models import EstadoFactura, EventoContingencia, Factura
from .services import finalizar_evento_contingencia, orquestar_venta_facturada


class FacturacionBaseTestCase(TestCase):
    """Datos mínimos compartidos por las pruebas fiscales."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.vendedor = Usuario.objects.create_user(
            username="vendedor",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        cls.cliente = Usuario.objects.create_user(
            username="cliente",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        cls.categoria = Categoria.objects.create(nombre="Laptops")
        cls.marca = Marca.objects.create(nombre="Lenovo")
        cls.almacen = Almacen.objects.create(codigo="ALM-01", nombre="Almacén central")
        cls.producto = Producto.objects.create(
            sku="LAP-001",
            nombre="Laptop Lenovo ThinkPad",
            categoria=cls.categoria,
            marca=cls.marca,
            precio_costo=Decimal("800.00"),
            precio_venta=Decimal("1130.00"),
        )
        registrar_ingreso_compra(
            cls.producto.pk,
            cls.almacen.pk,
            5,
            cls.vendedor,
            "FAC-COMPRA-001",
        )
        cls.datos_cliente = {
            "nit": "123456789",
            "razon_social": "Cliente de Prueba S.R.L.",
            "codigo_tipo_documento": "NIT",
            "email": "cliente@example.com",
        }

    def crear_reserva(self, cantidad: int = 2) -> Reserva:
        return crear_reserva_temporal(
            self.producto.pk,
            cantidad,
            self.cliente.pk,
        )


class EmisionEnLineaTests(FacturacionBaseTestCase):
    """Camino feliz: el SIN responde y la factura queda emitida."""

    def test_emision_consolida_stock_y_calcula_iva(self) -> None:
        reserva = self.crear_reserva(2)

        factura = orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )

        self.assertEqual(factura.estado, EstadoFactura.EMITIDA)
        self.assertEqual(factura.reserva_id, reserva.pk)
        self.assertEqual(factura.numero, 1)
        self.assertEqual(len(factura.cuf), 49)
        self.assertTrue(factura.cuf.isdigit())
        self.assertTrue(factura.codigo_recepcion.startswith("SIM-"))
        self.assertIsNone(factura.evento_contingencia_id)

        # Precio con IVA incluido: 2 × 1130 = 2260 → base 2000 + IVA 260.
        self.assertEqual(factura.importe_total, Decimal("2260.00"))
        self.assertEqual(factura.importe_base_credito_fiscal, Decimal("2000.00"))
        self.assertEqual(factura.importe_iva, Decimal("260.00"))

        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.CONFIRMADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 3)
        self.assertEqual(self.producto.existencias_reservadas, 0)

        movimiento = MovimientoInventario.objects.get(
            producto=self.producto,
            tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
        )
        self.assertEqual(movimiento.delta, -2)
        self.assertEqual(movimiento.stock_resultante, 3)

    def test_xml_respeta_la_estructura_de_la_rnd(self) -> None:
        reserva = self.crear_reserva(2)

        factura = orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )
        xml = factura.xml_generado

        self.assertTrue(xml.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertIn("<facturaComputarizadaEnLinea", xml)
        self.assertIn("<nitEmisor>0</nitEmisor>", xml)
        self.assertIn("<numeroFactura>1</numeroFactura>", xml)
        self.assertIn(f"<cuf>{factura.cuf}</cuf>", xml)
        self.assertIn("<montoTotal>2260.00</montoTotal>", xml)
        self.assertIn("<montoTotalSujetoIva>2000.00</montoTotalSujetoIva>", xml)
        self.assertIn("<codigoProducto>LAP-001</codigoProducto>", xml)
        self.assertIn("<cantidad>2</cantidad>", xml)
        self.assertIn("<leyenda>", xml)
        self.assertIn("FIRMA_PROVISIONAL", xml)
        self.assertEqual(
            factura.hash_xml,
            hashlib.sha256(xml.encode("utf-8")).hexdigest(),
        )

    def test_correlativo_es_secuencial(self) -> None:
        primera = self.crear_reserva(1)
        segunda = self.crear_reserva(1)

        factura_1 = orquestar_venta_facturada(
            primera.pk, self.vendedor, self.datos_cliente
        )
        factura_2 = orquestar_venta_facturada(
            segunda.pk, self.vendedor, self.datos_cliente
        )

        self.assertEqual((factura_1.numero, factura_2.numero), (1, 2))

    def test_consumidor_final_con_nit_cero(self) -> None:
        reserva = self.crear_reserva(1)

        factura = orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            {"nit": "0"},
        )

        self.assertEqual(factura.razon_social_cliente, "CONSUMIDOR FINAL")
        self.assertEqual(factura.nit_cliente, "0")

    def test_no_permite_facturar_dos_veces_la_misma_reserva(self) -> None:
        reserva = self.crear_reserva(2)
        orquestar_venta_facturada(reserva.pk, self.vendedor, self.datos_cliente)

        with self.assertRaises(FacturaYaEmitida):
            orquestar_venta_facturada(
                reserva.pk, self.vendedor, self.datos_cliente
            )

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 3)


class ContingenciaTests(FacturacionBaseTestCase):
    """El punto de venta sigue operando cuando el SIN no responde."""

    @override_settings(FACTURACION_SIN_DISPONIBLE=False)
    def test_contingencia_persiste_factura_evento_y_stock(self) -> None:
        reserva = self.crear_reserva(2)

        factura = orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )

        self.assertEqual(
            factura.estado, EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA
        )
        self.assertTrue(factura.en_contingencia)
        self.assertEqual(factura.codigo_recepcion, "")
        self.assertIsNotNone(factura.evento_contingencia_id)
        self.assertIsNotNone(factura.contingencia_iniciada_en)
        self.assertGreaterEqual(
            factura.contingencia_iniciada_en,
            factura.fecha_emision,
        )

        evento = factura.evento_contingencia
        self.assertTrue(evento.abierto)
        self.assertIsNone(evento.finalizado_en)
        self.assertEqual(evento.usuario_id, self.vendedor.pk)

        # La venta se consolidó: el stock sí se descontó y la reserva se confirmó.
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.CONFIRMADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 3)
        self.assertEqual(self.producto.existencias_reservadas, 0)

    @override_settings(FACTURACION_SIN_DISPONIBLE=False)
    def test_varias_facturas_comparten_el_evento_abierto(self) -> None:
        primera = self.crear_reserva(1)
        segunda = self.crear_reserva(1)

        factura_1 = orquestar_venta_facturada(
            primera.pk, self.vendedor, self.datos_cliente
        )
        factura_2 = orquestar_venta_facturada(
            segunda.pk, self.vendedor, self.datos_cliente
        )

        self.assertEqual(
            factura_1.evento_contingencia_id,
            factura_2.evento_contingencia_id,
        )
        self.assertEqual(EventoContingencia.objects.count(), 1)

    @override_settings(FACTURACION_SIN_DISPONIBLE=False)
    def test_cerrar_evento_permite_abrir_uno_nuevo(self) -> None:
        primera = self.crear_reserva(1)
        factura_1 = orquestar_venta_facturada(
            primera.pk, self.vendedor, self.datos_cliente
        )
        evento = factura_1.evento_contingencia

        cerrado = finalizar_evento_contingencia(evento.pk, usuario=self.vendedor)
        self.assertFalse(cerrado.abierto)
        self.assertIsNotNone(cerrado.finalizado_en)

        # Idempotente: cerrar de nuevo no cambia la marca de fin.
        otra_vez = finalizar_evento_contingencia(evento.pk)
        self.assertEqual(otra_vez.finalizado_en, cerrado.finalizado_en)

        segunda = self.crear_reserva(1)
        factura_2 = orquestar_venta_facturada(
            segunda.pk, self.vendedor, self.datos_cliente
        )
        self.assertNotEqual(factura_2.evento_contingencia_id, evento.pk)
        self.assertEqual(EventoContingencia.objects.count(), 2)


class ReversionTests(FacturacionBaseTestCase):
    """Si el documento fiscal no puede emitirse, no se consolida la venta."""

    @override_settings(FACTURACION_SIN_RECHAZAR=True)
    def test_rechazo_del_sin_revierte_stock_y_reserva(self) -> None:
        reserva = self.crear_reserva(2)

        with self.assertRaises(FacturaRechazadaError):
            orquestar_venta_facturada(
                reserva.pk, self.vendedor, self.datos_cliente
            )

        self.assertEqual(Factura.objects.count(), 0)
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.ACTIVA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)
        self.assertEqual(self.producto.existencias_reservadas, 2)

    @override_settings(FACTURACION_CERTIFICADO_DISPONIBLE=False)
    def test_fallo_de_firma_revierte_stock_y_reserva(self) -> None:
        reserva = self.crear_reserva(2)

        with self.assertRaises(ErrorFirmaDigital):
            orquestar_venta_facturada(
                reserva.pk, self.vendedor, self.datos_cliente
            )

        self.assertEqual(Factura.objects.count(), 0)
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.ACTIVA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)
        self.assertEqual(self.producto.existencias_reservadas, 2)

    def test_reserva_vencida_no_se_factura(self) -> None:
        reserva = self.crear_reserva(2)
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )

        with self.assertRaises(ReservaVencida):
            orquestar_venta_facturada(
                reserva.pk, self.vendedor, self.datos_cliente
            )

        self.assertEqual(Factura.objects.count(), 0)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)

    def test_reserva_inexistente(self) -> None:
        with self.assertRaises(ReservaNoEncontrada):
            orquestar_venta_facturada(
                999_999, self.vendedor, self.datos_cliente
            )

    def test_usuario_emisor_obligatorio(self) -> None:
        reserva = self.crear_reserva(1)

        with self.assertRaises(FacturacionError):
            orquestar_venta_facturada(
                reserva.pk, None, self.datos_cliente
            )

        self.assertEqual(Factura.objects.count(), 0)

    def test_datos_del_cliente_invalidos(self) -> None:
        reserva = self.crear_reserva(1)

        with self.assertRaises(DatosClienteInvalidos):
            orquestar_venta_facturada(
                reserva.pk,
                self.vendedor,
                {"razon_social": "Sin NIT"},
            )

        self.assertEqual(Factura.objects.count(), 0)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)


class InmutabilidadTests(FacturacionBaseTestCase):
    """La factura es un documento histórico: no se edita ni se borra."""

    def setUp(self) -> None:
        self.reserva = self.crear_reserva(2)
        self.factura = orquestar_venta_facturada(
            self.reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )

    def test_no_se_puede_eliminar(self) -> None:
        with self.assertRaises(RegistroInmutable):
            self.factura.delete()

        with self.assertRaises(RegistroInmutable):
            Factura.objects.filter(pk=self.factura.pk).delete()

    def test_no_se_puede_editar_el_numero(self) -> None:
        self.factura.numero = 999

        with self.assertRaises(RegistroInmutable):
            self.factura.save()

    def test_no_se_puede_actualizar_en_masa(self) -> None:
        with self.assertRaises(RegistroInmutable):
            Factura.objects.filter(pk=self.factura.pk).update(
                estado=EstadoFactura.ANULADA
            )

    def test_el_estado_si_puede_cambiar_por_servicio(self) -> None:
        self.factura.estado = EstadoFactura.ANULADA
        self.factura.save(update_fields=["estado", "actualizado_en"])

        self.factura.refresh_from_db()
        self.assertEqual(self.factura.estado, EstadoFactura.ANULADA)


class ProductoSerializadoTests(FacturacionBaseTestCase):
    """El XML incluye los números de serie de los equipos vendidos."""

    def test_xml_incluye_numero_de_serie(self) -> None:
        serializado = Producto.objects.create(
            sku="LAP-SER-001",
            nombre="Laptop serializada",
            categoria=self.categoria,
            marca=self.marca,
            es_serializado=True,
            precio_costo=Decimal("1600.00"),
            precio_venta=Decimal("2260.00"),
        )
        registrar_ingreso_compra(
            serializado.pk,
            self.almacen.pk,
            1,
            self.vendedor,
            "FAC-SER-001",
            ["SN-TEST-001"],
        )
        reserva = crear_reserva_temporal(
            serializado.pk,
            1,
            self.cliente.pk,
        )

        factura = orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )

        self.assertIn(
            "<numeroSerie>SN-TEST-001</numeroSerie>",
            factura.xml_generado,
        )
        item = ItemSerializado.objects.get(numero_serie="SN-TEST-001")
        self.assertEqual(item.estado, ItemSerializado.Estado.VENDIDO)
