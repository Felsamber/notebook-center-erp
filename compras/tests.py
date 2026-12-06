"""Pruebas del módulo de compras, aprobación formal y recepción unificada.

Verifican que la aprobación exija rol autorizador, validaciones comerciales y
deje bitácora con usuario/IP; que la recepción pase por el servicio de
inventario, sea atómica e idempotente; y que las invariantes de cantidades,
estados e inmutabilidad se cumplan en PostgreSQL.
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import patch

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from core.exceptions import RegistroInmutable
from core.models import AccionAuditoria, BitacoraAuditoria
from inventario.exceptions import SeriesInvalidas
from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
)
from usuarios.models import Usuario

from .exceptions import (
    DetalleOrdenInvalido,
    OrdenCompraNoEncontrada,
    OrdenNoRecepcionable,
    OrdenNoSolicitable,
    OrdenSinDetalles,
    RecepcionInvalida,
    SeriesPorProductoInvalidas,
    SolicitudInvalida,
    UsuarioNoAutorizado,
)
from .models import (
    DetalleOrdenCompra,
    EstadoOrden,
    OrdenCompra,
    Proveedor,
)
from .services import registrar_recepcion_orden, solicitar_orden_compra


class ComprasBaseTestCase(TestCase):
    """Datos mínimos compartidos por las pruebas de compras."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.usuario = Usuario.objects.create_user(
            username="almacen",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.ALMACEN,
        )
        cls.gerente = Usuario.objects.create_user(
            username="gerente",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.GERENTE,
        )
        cls.superusuario = Usuario.objects.create_superuser(
            username="root",
            email="root@example.com",
            password="ClaveSegura2026.",
        )
        cls.categoria = Categoria.objects.create(nombre="Laptops")
        cls.marca = Marca.objects.create(nombre="Lenovo")
        cls.almacen = Almacen.objects.create(codigo="ALM-01", nombre="Almacén central")
        cls.proveedor = Proveedor.objects.create(
            nombre="Proveedor Uno S.R.L.",
            nit="123456789",
            contacto="Ana Pérez",
            telefono="70000000",
            email="proveedor@example.com",
        )
        cls.producto = Producto.objects.create(
            sku="LAP-001",
            nombre="Laptop Lenovo ThinkPad",
            categoria=cls.categoria,
            marca=cls.marca,
            precio_costo=Decimal("800.00"),
            precio_venta=Decimal("1130.00"),
        )

    def crear_orden(
        self,
        *,
        estado: str = EstadoOrden.SOLICITADA,
        cantidad: int = 5,
        producto: Producto | None = None,
    ) -> OrdenCompra:
        # Las líneas se crean siempre en BORRADOR (es el único estado que las
        # admite) y luego se simula la aprobación, salvo en las pruebas de
        # solicitud, que necesitan el borrador real.
        orden = OrdenCompra.objects.create(
            proveedor=self.proveedor,
            estado=EstadoOrden.BORRADOR,
            usuario=self.usuario,
        )
        DetalleOrdenCompra.objects.create(
            orden_compra=orden,
            producto=producto or self.producto,
            cantidad_pedida=cantidad,
            precio_compra=Decimal("800.00"),
        )
        if estado != EstadoOrden.BORRADOR:
            orden.estado = estado
            orden.save(update_fields=["estado", "actualizado_en"])
        return orden


class RecepcionOrdenTests(ComprasBaseTestCase):
    """Camino feliz y reglas básicas de la recepción."""

    def test_recepcion_actualiza_stock_detalle_y_estado(self) -> None:
        orden = self.crear_orden(cantidad=5)

        resultado = registrar_recepcion_orden(
            orden.pk,
            self.almacen.pk,
            self.usuario,
        )

        self.assertEqual(resultado.estado, EstadoOrden.RECIBIDA)
        self.assertIsNotNone(resultado.recibida_en)

        detalle = resultado.detalles.get()
        self.assertEqual(detalle.cantidad_recibida, 5)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)

        movimiento = MovimientoInventario.objects.get(
            producto=self.producto,
            tipo=MovimientoInventario.Tipo.ENTRADA_COMPRA,
        )
        self.assertEqual(movimiento.delta, 5)
        self.assertEqual(movimiento.stock_anterior, 0)
        self.assertEqual(movimiento.stock_resultante, 5)
        self.assertEqual(movimiento.referencia, f"OC-{orden.pk}")
        self.assertEqual(movimiento.usuario_id, self.usuario.pk)
        self.assertEqual(movimiento.costo_unitario, Decimal("800.00"))

    def test_recepcion_es_idempotente(self) -> None:
        orden = self.crear_orden(cantidad=5)

        registrar_recepcion_orden(orden.pk, self.almacen.pk, self.usuario)
        registrar_recepcion_orden(orden.pk, self.almacen.pk, self.usuario)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 5)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                producto=self.producto,
                tipo=MovimientoInventario.Tipo.ENTRADA_COMPRA,
            ).count(),
            1,
        )

    def test_recepcion_parcial_previa_ingresa_solo_lo_pendiente(self) -> None:
        orden = self.crear_orden(cantidad=5)
        detalle = orden.detalles.get()
        detalle.cantidad_recibida = 2
        detalle.save(update_fields=["cantidad_recibida", "actualizado_en"])

        resultado = registrar_recepcion_orden(
            orden.pk,
            self.almacen.pk,
            self.usuario,
        )

        self.assertEqual(resultado.estado, EstadoOrden.RECIBIDA)
        detalle.refresh_from_db()
        self.assertEqual(detalle.cantidad_recibida, 5)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 3)

    def test_orden_en_borrador_no_se_recibe_sin_aprobacion(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=2)

        with self.assertRaises(OrdenNoRecepcionable):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
            )

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 0)

    def test_orden_cancelada_no_se_recibe(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.CANCELADA)

        with self.assertRaises(OrdenNoRecepcionable):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
            )

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.CANCELADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 0)

    def test_orden_sin_detalles_no_se_recibe(self) -> None:
        orden = OrdenCompra.objects.create(
            proveedor=self.proveedor,
            estado=EstadoOrden.SOLICITADA,
            usuario=self.usuario,
        )

        with self.assertRaises(OrdenSinDetalles):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
            )

    def test_orden_inexistente(self) -> None:
        with self.assertRaises(OrdenCompraNoEncontrada):
            registrar_recepcion_orden(
                999_999,
                self.almacen.pk,
                self.usuario,
            )

    def test_recepcion_sin_usuario(self) -> None:
        orden = self.crear_orden(cantidad=1)

        with self.assertRaises(RecepcionInvalida):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                None,
            )

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 0)

    def test_orden_recibida_con_pendientes_es_inconsistente(self) -> None:
        orden = self.crear_orden(cantidad=5)
        registrar_recepcion_orden(orden.pk, self.almacen.pk, self.usuario)

        # Se fuerza una inconsistencia saltando el modelo para probar la defensa
        # del servicio ante datos corruptos.
        DetalleOrdenCompra.objects.filter(orden_compra=orden).update(
            cantidad_recibida=4
        )

        with self.assertRaises(RecepcionInvalida):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
            )


class RecepcionSerializadaTests(ComprasBaseTestCase):
    """Los equipos serializados se crean a través del servicio de inventario."""

    def test_recepcion_crea_items_serializados(self) -> None:
        serializado = Producto.objects.create(
            sku="LAP-SER-001",
            nombre="Laptop serializada",
            categoria=self.categoria,
            marca=self.marca,
            es_serializado=True,
            precio_costo=Decimal("1600.00"),
            precio_venta=Decimal("2260.00"),
        )
        orden = self.crear_orden(
            cantidad=2,
            producto=serializado,
        )

        resultado = registrar_recepcion_orden(
            orden.pk,
            self.almacen.pk,
            self.usuario,
            series_por_producto={
                serializado.pk: ["SN-COMPRA-001", "SN-COMPRA-002"]
            },
        )

        self.assertEqual(resultado.estado, EstadoOrden.RECIBIDA)
        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias, 2)
        self.assertEqual(
            ItemSerializado.objects.filter(
                producto=serializado,
                estado=ItemSerializado.Estado.DISPONIBLE,
            ).count(),
            2,
        )
        self.assertEqual(
            set(
                ItemSerializado.objects.filter(producto=serializado).values_list(
                    "numero_serie", flat=True
                )
            ),
            {"SN-COMPRA-001", "SN-COMPRA-002"},
        )

    def test_claves_de_series_en_texto_tambien_se_aceptan(self) -> None:
        serializado = Producto.objects.create(
            sku="LAP-SER-002",
            nombre="Laptop serializada 2",
            categoria=self.categoria,
            marca=self.marca,
            es_serializado=True,
            precio_costo=Decimal("1600.00"),
            precio_venta=Decimal("2260.00"),
        )
        orden = self.crear_orden(cantidad=1, producto=serializado)

        registrar_recepcion_orden(
            orden.pk,
            self.almacen.pk,
            self.usuario,
            series_por_producto={str(serializado.pk): ["SN-COMPRA-003"]},
        )

        self.assertTrue(
            ItemSerializado.objects.filter(numero_serie="SN-COMPRA-003").exists()
        )

    def test_series_faltantes_revierten_toda_la_recepcion(self) -> None:
        no_serializado = Producto.objects.create(
            sku="ACC-001",
            nombre="Mouse",
            categoria=self.categoria,
            marca=self.marca,
            precio_costo=Decimal("100.00"),
            precio_venta=Decimal("150.00"),
        )
        serializado = Producto.objects.create(
            sku="LAP-SER-003",
            nombre="Laptop serializada 3",
            categoria=self.categoria,
            marca=self.marca,
            es_serializado=True,
            precio_costo=Decimal("1600.00"),
            precio_venta=Decimal("2260.00"),
        )
        orden = OrdenCompra.objects.create(
            proveedor=self.proveedor,
            estado=EstadoOrden.BORRADOR,
            usuario=self.usuario,
        )
        detalle_no_serializado = DetalleOrdenCompra.objects.create(
            orden_compra=orden,
            producto=no_serializado,
            cantidad_pedida=3,
            precio_compra=Decimal("100.00"),
        )
        DetalleOrdenCompra.objects.create(
            orden_compra=orden,
            producto=serializado,
            cantidad_pedida=1,
            precio_compra=Decimal("1600.00"),
        )
        orden.estado = EstadoOrden.SOLICITADA
        orden.save(update_fields=["estado", "actualizado_en"])

        with self.assertRaises(SeriesInvalidas):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
            )

        # La primera línea ya había ingresado stock, pero el atomic() la revierte.
        no_serializado.refresh_from_db()
        serializado.refresh_from_db()
        self.assertEqual(no_serializado.existencias, 0)
        self.assertEqual(serializado.existencias, 0)
        self.assertEqual(ItemSerializado.objects.filter(producto=serializado).count(), 0)
        self.assertEqual(
            MovimientoInventario.objects.filter(producto=no_serializado).count(),
            0,
        )
        detalle_no_serializado.refresh_from_db()
        self.assertEqual(detalle_no_serializado.cantidad_recibida, 0)
        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.SOLICITADA)

    def test_series_de_producto_ajeno_a_la_orden(self) -> None:
        orden = self.crear_orden(cantidad=1)

        with self.assertRaises(SeriesPorProductoInvalidas):
            registrar_recepcion_orden(
                orden.pk,
                self.almacen.pk,
                self.usuario,
                series_por_producto={999_999: ["SN-X"]},
            )

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 0)


class InvariantesComprasTests(ComprasBaseTestCase):
    """Restricciones de base de datos e inmutabilidad documental."""

    def test_no_permite_producto_duplicado_en_la_orden(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DetalleOrdenCompra.objects.create(
                    orden_compra=orden,
                    producto=self.producto,
                    cantidad_pedida=1,
                    precio_compra=Decimal("800.00"),
                )

    def test_no_permite_recibir_mas_de_lo_pedido(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DetalleOrdenCompra.objects.create(
                    orden_compra=orden,
                    producto=Producto.objects.create(
                        sku="OTRO-001",
                        nombre="Otro producto",
                        categoria=self.categoria,
                        marca=self.marca,
                    ),
                    cantidad_pedida=1,
                    cantidad_recibida=2,
                    precio_compra=Decimal("10.00"),
                )

    def test_estado_invalido_rechazado_por_la_base(self) -> None:
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrdenCompra.objects.create(
                    proveedor=self.proveedor,
                    estado="NO_EXISTE",
                    usuario=self.usuario,
                )

    def test_orden_recibida_exige_fecha_de_recepcion(self) -> None:
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrdenCompra.objects.create(
                    proveedor=self.proveedor,
                    estado=EstadoOrden.RECIBIDA,
                    usuario=self.usuario,
                    recibida_en=None,
                )

    def test_orden_no_recibida_no_admite_fecha_de_recepcion(self) -> None:
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                OrdenCompra.objects.create(
                    proveedor=self.proveedor,
                    estado=EstadoOrden.SOLICITADA,
                    usuario=self.usuario,
                    recibida_en=timezone.now(),
                )

    def test_orden_y_detalles_recibidos_son_inmutables(self) -> None:
        orden = self.crear_orden(cantidad=2)
        resultado = registrar_recepcion_orden(
            orden.pk,
            self.almacen.pk,
            self.usuario,
        )
        detalle = resultado.detalles.get()

        resultado.observacion = "intento de cambio"
        with self.assertRaises(RegistroInmutable):
            resultado.save()

        detalle.cantidad_recibida = 1
        with self.assertRaises(RegistroInmutable):
            detalle.save(update_fields=["cantidad_recibida"])

        with self.assertRaises(RegistroInmutable):
            resultado.delete()

        with self.assertRaises(RegistroInmutable):
            detalle.delete()


class SolicitudOrdenTests(ComprasBaseTestCase):
    """Aprobación formal de la orden y bitácora de auditoría."""

    def test_solicitud_actualiza_estado_y_registra_bitacora(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=3)
        antes = timezone.now()

        resultado = solicitar_orden_compra(
            orden.pk,
            self.gerente,
            ip_address="192.168.10.25",
        )

        self.assertEqual(resultado.estado, EstadoOrden.SOLICITADA)
        self.assertIsNotNone(resultado.actualizado_en)

        entrada = BitacoraAuditoria.objects.get(
            modulo="compras",
            entidad="OrdenCompra",
            entidad_id=str(orden.pk),
            accion=AccionAuditoria.SOLICITAR,
        )
        self.assertEqual(entrada.usuario_id, self.gerente.pk)
        self.assertEqual(str(entrada.ip_address), "192.168.10.25")
        self.assertEqual(entrada.estado_anterior, EstadoOrden.BORRADOR)
        self.assertEqual(entrada.estado_nuevo, EstadoOrden.SOLICITADA)
        self.assertGreaterEqual(entrada.creado_en, antes)
        self.assertEqual(entrada.detalle["proveedor"]["nit"], self.proveedor.nit)
        self.assertEqual(entrada.detalle["usuario_autorizador"]["rol"], "GERENTE")
        self.assertEqual(entrada.detalle["total_estimado"], "2400.00")
        self.assertEqual(entrada.detalle["lineas"][0]["precio_compra"], "800.00")
        self.assertEqual(entrada.detalle["lineas"][0]["cantidad_pedida"], 3)
        self.assertEqual(entrada.detalle["lineas"][0]["subtotal"], "2400.00")

    def test_solicitud_permite_superusuario_aunque_su_rol_sea_ventas(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        resultado = solicitar_orden_compra(orden.pk, self.superusuario)

        self.assertEqual(resultado.estado, EstadoOrden.SOLICITADA)
        self.assertEqual(self.superusuario.rol, Usuario.Rol.VENTAS)

    def test_solicitud_rechaza_orden_ya_solicitada(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.SOLICITADA, cantidad=1)

        with self.assertRaises(OrdenNoSolicitable):
            solicitar_orden_compra(orden.pk, self.gerente)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.SOLICITADA)
        self.assertFalse(
            BitacoraAuditoria.objects.filter(entidad_id=str(orden.pk)).exists()
        )

    def test_solicitud_rechaza_orden_recibida(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)
        solicitar_orden_compra(orden.pk, self.gerente)
        registrar_recepcion_orden(orden.pk, self.almacen.pk, self.usuario)

        with self.assertRaises(OrdenNoSolicitable):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_orden_cancelada(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.CANCELADA, cantidad=1)

        with self.assertRaises(OrdenNoSolicitable):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_orden_inexistente(self) -> None:
        with self.assertRaises(OrdenCompraNoEncontrada):
            solicitar_orden_compra(999_999, self.gerente)

    def test_solicitud_rechaza_orden_sin_detalles(self) -> None:
        orden = OrdenCompra.objects.create(
            proveedor=self.proveedor,
            estado=EstadoOrden.BORRADOR,
            usuario=self.usuario,
        )

        with self.assertRaises(OrdenSinDetalles):
            solicitar_orden_compra(orden.pk, self.gerente)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)

    def test_solicitud_rechaza_precio_cero(self) -> None:
        orden = OrdenCompra.objects.create(
            proveedor=self.proveedor,
            estado=EstadoOrden.BORRADOR,
            usuario=self.usuario,
        )
        DetalleOrdenCompra.objects.create(
            orden_compra=orden,
            producto=self.producto,
            cantidad_pedida=2,
            precio_compra=Decimal("0.00"),
        )

        with self.assertRaises(DetalleOrdenInvalido):
            solicitar_orden_compra(orden.pk, self.gerente)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)

    def test_solicitud_rechaza_borrador_con_unidades_recibidas(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=3)
        detalle = orden.detalles.get()
        detalle.cantidad_recibida = 1
        detalle.save(update_fields=["cantidad_recibida", "actualizado_en"])

        with self.assertRaises(DetalleOrdenInvalido):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_producto_inactivo(self) -> None:
        Producto.objects.filter(pk=self.producto.pk).update(activo=False)
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(DetalleOrdenInvalido):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_proveedor_inactivo(self) -> None:
        Proveedor.objects.filter(pk=self.proveedor.pk).update(activo=False)
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(OrdenNoSolicitable):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_rol_no_autorizado(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(UsuarioNoAutorizado):
            solicitar_orden_compra(orden.pk, self.usuario)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)

    def test_solicitud_rechaza_usuario_inactivo(self) -> None:
        self.gerente.is_active = False
        self.gerente.save(update_fields=["is_active"])
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(UsuarioNoAutorizado):
            solicitar_orden_compra(orden.pk, self.gerente)

    def test_solicitud_rechaza_usuario_nulo(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(SolicitudInvalida):
            solicitar_orden_compra(orden.pk, None)

    def test_solicitud_rechaza_ip_invalida(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with self.assertRaises(SolicitudInvalida):
            solicitar_orden_compra(
                orden.pk,
                self.gerente,
                ip_address="999.999.999.999",
            )

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)

    def test_solicitud_es_atomica_si_falla_la_bitacora(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        with patch(
            "compras.services.BitacoraAuditoria.objects.create",
            side_effect=RuntimeError("fallo simulado de bitácora"),
        ):
            with self.assertRaises(RuntimeError):
                solicitar_orden_compra(orden.pk, self.gerente)

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrden.BORRADOR)
        self.assertFalse(
            BitacoraAuditoria.objects.filter(entidad_id=str(orden.pk)).exists()
        )

    def test_orden_solicitada_no_se_elimina_ni_edita(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)
        resultado = solicitar_orden_compra(orden.pk, self.gerente)

        with self.assertRaises(RegistroInmutable):
            resultado.delete()

        resultado.observacion = "intento de cambio"
        with self.assertRaises(RegistroInmutable):
            resultado.save()

    def test_detalle_solicitado_no_cambia_precio_ni_cantidad(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=2)
        solicitar_orden_compra(orden.pk, self.gerente)
        detalle = orden.detalles.get()

        detalle.precio_compra = Decimal("900.00")
        with self.assertRaises(RegistroInmutable):
            detalle.save(update_fields=["precio_compra", "actualizado_en"])

        detalle.refresh_from_db()
        detalle.cantidad_pedida = 5
        with self.assertRaises(RegistroInmutable):
            detalle.save(update_fields=["cantidad_pedida", "actualizado_en"])

    def test_borrador_sigue_editable_y_eliminable(self) -> None:
        orden = self.crear_orden(estado=EstadoOrden.BORRADOR, cantidad=1)

        orden.observacion = "nota del borrador"
        orden.save(update_fields=["observacion", "actualizado_en"])

        detalle = orden.detalles.get()
        detalle.precio_compra = Decimal("850.00")
        detalle.save(update_fields=["precio_compra", "actualizado_en"])

        orden.delete()
        self.assertFalse(OrdenCompra.objects.filter(pk=orden.pk).exists())

    def test_bitacora_es_de_solo_anexado(self) -> None:
        entrada = BitacoraAuditoria.objects.create(
            usuario=self.gerente,
            modulo="compras",
            accion=AccionAuditoria.SOLICITAR,
            entidad="OrdenCompra",
            entidad_id="999",
            descripcion="registro de prueba",
        )

        entrada.descripcion = "alterado"
        with self.assertRaises(RegistroInmutable):
            entrada.save()

        with self.assertRaises(RegistroInmutable):
            entrada.delete()

        with self.assertRaises(RegistroInmutable):
            BitacoraAuditoria.objects.filter(pk=entrada.pk).update(
                descripcion="alterado en bloque"
            )

        with self.assertRaises(RegistroInmutable):
            BitacoraAuditoria.objects.all().delete()
