"""Pruebas de las invariantes y servicios del módulo de inventario.

Verifican que las reglas de AGENTS.md se cumplan en la capa de servicios y,
sobre todo, en la propia base de datos.
"""

from datetime import timedelta
from decimal import Decimal
from io import StringIO
import queue
import threading

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, close_old_connections, connections, transaction
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.utils import timezone

from core.exceptions import RegistroInmutable
from usuarios.models import Usuario

from .exceptions import (
    MovimientoInvalido,
    ProductoNoEncontrado,
    ProductoSerializado,
    ReservaInvalida,
    ReservaNoEncontrada,
    ReservaVencida,
    ReservaVigente,
    SeriesInvalidas,
    StockInsuficienteError,
)
from .models import (
    Almacen,
    Categoria,
    EstadoItem,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
    Reserva,
)
from .services import (
    ajustar_existencias,
    confirmar_reserva,
    crear_reserva_temporal,
    liberar_reserva_expirada,
    registrar_entrada,
    registrar_ingreso_compra,
    registrar_salida,
)


class InventarioBaseTestCase(TestCase):
    """Datos mínimos compartidos por las pruebas."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.categoria = Categoria.objects.create(nombre="Laptops")
        cls.marca = Marca.objects.create(nombre="Lenovo")
        cls.almacen = Almacen.objects.create(
            codigo="ALM-01",
            nombre="Almacén central",
            es_principal=True,
        )
        cls.producto = Producto.objects.create(
            sku="LAP-001",
            nombre="Lenovo ThinkPad E14",
            categoria=cls.categoria,
            marca=cls.marca,
            existencias=10,
            stock_minimo=2,
            precio_costo=Decimal("3500.00"),
            precio_venta=Decimal("4200.00"),
        )

    def crear_producto_serializado(self, sku: str = "LAP-SER") -> Producto:
        return Producto.objects.create(
            sku=sku,
            nombre="Laptop serializada",
            categoria=self.categoria,
            es_serializado=True,
        )


class RestriccionesBaseDatosTests(InventarioBaseTestCase):
    """Las restricciones deben actuar incluso sin pasar por los servicios."""

    def test_existencias_no_pueden_ser_negativas(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Producto.objects.filter(pk=self.producto.pk).update(existencias=-1)

    def test_reservas_no_pueden_superar_existencias(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            Producto.objects.filter(pk=self.producto.pk).update(existencias_reservadas=11)

    def test_numero_serie_es_unico(self) -> None:
        producto = self.crear_producto_serializado()
        ItemSerializado.objects.create(numero_serie="SN-0001", producto=producto)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ItemSerializado.objects.create(numero_serie="SN-0001", producto=producto)

    def test_ecuacion_del_kardex_se_valida_en_bd(self) -> None:
        with self.assertRaises(IntegrityError), transaction.atomic():
            MovimientoInventario.objects.create(
                producto=self.producto,
                tipo=MovimientoInventario.Tipo.ENTRADA_COMPRA,
                delta=5,
                stock_anterior=10,
                stock_resultante=99,  # inconsistente a propósito
            )

    def test_cantidad_de_reserva_debe_ser_positiva(self) -> None:
        cliente = Usuario.objects.create_user(username="cliente-db", password="secreta123")
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reserva.objects.create(
                producto=self.producto,
                cliente=cliente,
                cantidad=0,
                expira_en=timezone.now() + timedelta(minutes=30),
            )


class ServicioExistenciasTests(InventarioBaseTestCase):
    """La capa de servicios es la única vía de mutación del stock."""

    def test_entrada_actualiza_stock_y_registra_kardex(self) -> None:
        movimiento = registrar_entrada(
            producto_id=self.producto.pk,
            cantidad=5,
            referencia="COMPRA-001",
        )

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 15)
        self.assertEqual(movimiento.stock_anterior, 10)
        self.assertEqual(movimiento.stock_resultante, 15)
        self.assertEqual(movimiento.delta, 5)
        self.assertEqual(MovimientoInventario.objects.count(), 1)

    def test_salida_insuficiente_no_modifica_nada(self) -> None:
        with self.assertRaises(StockInsuficienteError):
            registrar_salida(producto_id=self.producto.pk, cantidad=50)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 10)
        self.assertEqual(MovimientoInventario.objects.count(), 0)

    def test_delta_cero_es_rechazado(self) -> None:
        with self.assertRaises(MovimientoInvalido):
            ajustar_existencias(
                producto_id=self.producto.pk,
                delta=0,
                tipo=MovimientoInventario.Tipo.ENTRADA_AJUSTE,
            )

    def test_producto_serializado_usa_servicio_de_unidades(self) -> None:
        serializado = self.crear_producto_serializado()
        with self.assertRaises(ProductoSerializado):
            registrar_entrada(producto_id=serializado.pk, cantidad=1)

    def test_producto_inexistente(self) -> None:
        with self.assertRaises(ProductoNoEncontrado):
            registrar_entrada(producto_id=999_999, cantidad=1)


class InmutabilidadKardexTests(InventarioBaseTestCase):
    """El kardex no admite edición ni borrado físico."""

    def setUp(self) -> None:
        self.movimiento = registrar_entrada(producto_id=self.producto.pk, cantidad=2)

    def test_no_se_puede_actualizar_el_movimiento(self) -> None:
        with self.assertRaises(RegistroInmutable):
            self.movimiento.observacion = "editado"
            self.movimiento.save()

    def test_no_se_puede_eliminar_el_movimiento(self) -> None:
        with self.assertRaises(RegistroInmutable):
            self.movimiento.delete()

    def test_queryset_update_rechaza_edicion_masiva(self) -> None:
        with self.assertRaises(RegistroInmutable):
            MovimientoInventario.objects.filter(pk=self.movimiento.pk).update(
                observacion="edición directa"
            )

        self.movimiento.refresh_from_db()
        self.assertNotEqual(self.movimiento.observacion, "edición directa")

    def test_queryset_delete_rechaza_borrado_masivo(self) -> None:
        with self.assertRaises(RegistroInmutable):
            MovimientoInventario.objects.filter(pk=self.movimiento.pk).delete()

        self.assertTrue(
            MovimientoInventario.objects.filter(pk=self.movimiento.pk).exists()
        )

    def test_no_se_puede_borrar_por_queryset(self) -> None:
        with self.assertRaises(RegistroInmutable):
            MovimientoInventario.objects.all().delete()


@skipUnlessDBFeature("has_select_for_update")
class ConcurrenciaUltimaUnidadTests(TransactionTestCase):
    """Dos transacciones compiten por la última unidad del mismo producto."""

    reset_sequences = True

    def setUp(self) -> None:
        categoria = Categoria.objects.create(nombre="Última unidad")
        self.producto = Producto.objects.create(
            sku="ULTIMA-UNIDAD-001",
            nombre="Producto de última unidad",
            categoria=categoria,
            existencias=1,
            precio_venta=Decimal("100.00"),
        )

    def test_solo_una_salida_confirma_y_la_segunda_espera_el_bloqueo(self) -> None:
        primera_transaccion_lista = threading.Event()
        permitir_commit_primera = threading.Event()
        segunda_llego_a_select_for_update = threading.Event()
        segunda_termino = threading.Event()
        resultados: queue.Queue[tuple[str, object]] = queue.Queue()
        producto_id = self.producto.pk

        def primera_compra() -> None:
            close_old_connections()
            try:
                # La transacción exterior conserva el lock después de que el
                # servicio interno termina de descontar la unidad.
                with transaction.atomic():
                    registrar_salida(
                        producto_id=producto_id,
                        cantidad=1,
                        tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
                        referencia="CONCURRENCIA-CLIENTE-1",
                    )
                    primera_transaccion_lista.set()
                    if not permitir_commit_primera.wait(timeout=10):
                        raise TimeoutError("No se liberó la primera transacción.")
                resultados.put(("primera", "confirmada"))
            except BaseException as exc:  # se devuelve al hilo principal para asertar
                resultados.put(("primera_error", exc))
            finally:
                connections.close_all()

        def observar_lock(execute, sql, params, many, context):
            if "FOR UPDATE" in sql.upper():
                segunda_llego_a_select_for_update.set()
            return execute(sql, params, many, context)

        def segunda_compra() -> None:
            close_old_connections()
            try:
                with connections["default"].execute_wrapper(observar_lock):
                    registrar_salida(
                        producto_id=producto_id,
                        cantidad=1,
                        tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
                        referencia="CONCURRENCIA-CLIENTE-2",
                    )
                resultados.put(("segunda", "confirmada"))
            except BaseException as exc:
                resultados.put(("segunda_error", exc))
            finally:
                segunda_termino.set()
                connections.close_all()

        hilo_primero = threading.Thread(
            target=primera_compra, name="compra-primera-unidad"
        )
        hilo_segundo = threading.Thread(
            target=segunda_compra, name="compra-segunda-unidad"
        )
        hilo_primero.start()
        try:
            self.assertTrue(
                primera_transaccion_lista.wait(timeout=10),
                "La primera transacción no alcanzó a retener la unidad.",
            )
            hilo_segundo.start()
            self.assertTrue(
                segunda_llego_a_select_for_update.wait(timeout=10),
                "La segunda transacción no ejecutó la lectura bloqueante.",
            )
            # El wrapper notifica justo antes de ejecutar el SELECT FOR UPDATE.
            # Mientras el primer commit no ocurra, la segunda no debe terminar.
            self.assertFalse(
                segunda_termino.wait(timeout=0.25),
                "La segunda operación no esperó el bloqueo de la primera.",
            )
        finally:
            permitir_commit_primera.set()
            hilo_primero.join(timeout=10)
            if hilo_segundo.ident is not None:
                hilo_segundo.join(timeout=10)

        self.assertFalse(hilo_primero.is_alive(), "El primer hilo quedó bloqueado.")
        self.assertFalse(hilo_segundo.is_alive(), "El segundo hilo quedó bloqueado.")

        resultados_por_hilo = {}
        while not resultados.empty():
            nombre, resultado = resultados.get_nowait()
            resultados_por_hilo[nombre] = resultado

        self.assertEqual(resultados_por_hilo.get("primera"), "confirmada")
        self.assertIsInstance(
            resultados_por_hilo.get("segunda_error"), StockInsuficienteError
        )
        self.assertNotIn("segunda", resultados_por_hilo)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 0)
        self.assertGreaterEqual(self.producto.existencias, 0)
        self.assertEqual(
            MovimientoInventario.objects.filter(
                producto=self.producto,
                tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
            ).count(),
            1,
        )

class ReservaTemporalTests(InventarioBaseTestCase):
    """Reservas web con TTL: retienen stock sin descontarlo."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.cliente = Usuario.objects.create_user(
            username="cliente-web",
            password="secreta123",
            rol=Usuario.Rol.VENTAS,
        )

    def test_reserva_incrementa_reservadas_sin_tocar_stock_fisico(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 3, self.cliente.pk)

        self.producto.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.ACTIVA)
        self.assertEqual(reserva.cantidad, 3)
        self.assertEqual(self.producto.existencias_reservadas, 3)
        self.assertEqual(self.producto.existencias, 10)
        self.assertEqual(self.producto.disponibles, 7)
        self.assertGreater(reserva.expira_en, timezone.now())
        # Las reservas no alteran el kardex: no hay movimiento físico.
        self.assertEqual(MovimientoInventario.objects.count(), 0)

    def test_no_puede_reservar_mas_que_el_stock_libre(self) -> None:
        crear_reserva_temporal(self.producto.pk, 8, self.cliente.pk)

        with self.assertRaises(StockInsuficienteError) as contexto:
            crear_reserva_temporal(self.producto.pk, 3, self.cliente.pk)

        self.assertEqual(contexto.exception.disponible, 2)
        self.assertEqual(Reserva.objects.count(), 1)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias_reservadas, 8)

    def test_cantidad_invalida(self) -> None:
        with self.assertRaises(ReservaInvalida):
            crear_reserva_temporal(self.producto.pk, 0, self.cliente.pk)

    def test_cliente_inexistente(self) -> None:
        with self.assertRaises(ReservaInvalida):
            crear_reserva_temporal(self.producto.pk, 1, 999_999)

    def test_reserva_serializada_marca_items_como_reservados(self) -> None:
        serializado = self.crear_producto_serializado()
        registrar_ingreso_compra(
            serializado.pk,
            self.almacen.pk,
            2,
            self.cliente,
            "FAC-SER-01",
            ["SN-100", "SN-101"],
        )

        reserva = crear_reserva_temporal(serializado.pk, 2, self.cliente.pk)

        self.assertEqual(reserva.items_serializados.count(), 2)
        estados = set(
            reserva.items_serializados.values_list("estado", flat=True)
        )
        self.assertEqual(estados, {ItemSerializado.Estado.RESERVADO})

    def test_liberar_reserva_vencida_devuelve_stock(self) -> None:
        reserva = crear_reserva_temporal(
            self.producto.pk, 4, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )

        liberada = liberar_reserva_expirada(reserva.pk)

        self.producto.refresh_from_db()
        self.assertEqual(liberada.estado, Reserva.Estado.EXPIRADA)
        self.assertEqual(self.producto.existencias_reservadas, 0)
        self.assertEqual(self.producto.existencias, 10)
        self.assertIsNotNone(liberada.resuelta_en)

    def test_liberar_reserva_vencida_libera_items_serializados(self) -> None:
        serializado = self.crear_producto_serializado("LAP-SER-2")
        registrar_ingreso_compra(
            serializado.pk,
            self.almacen.pk,
            1,
            self.cliente,
            "FAC-SER-02",
            ["SN-200"],
        )
        reserva = crear_reserva_temporal(serializado.pk, 1, self.cliente.pk)
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )

        liberar_reserva_expirada(reserva.pk)

        item = ItemSerializado.objects.get(numero_serie="SN-200")
        self.assertEqual(item.estado, ItemSerializado.Estado.DISPONIBLE)
        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias_reservadas, 0)

    def test_no_libera_reserva_vigente_sin_autorizacion(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 2, self.cliente.pk)

        with self.assertRaises(ReservaVigente):
            liberar_reserva_expirada(reserva.pk)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias_reservadas, 2)

    def test_forzar_liberacion_anticipada(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 2, self.cliente.pk)

        liberada = liberar_reserva_expirada(reserva.pk, forzar=True)

        self.assertEqual(liberada.estado, Reserva.Estado.LIBERADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias_reservadas, 0)

    def test_liberacion_es_idempotente(self) -> None:
        reserva = crear_reserva_temporal(
            self.producto.pk, 2, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )

        primera = liberar_reserva_expirada(reserva.pk)
        segunda = liberar_reserva_expirada(reserva.pk)

        self.assertEqual(primera.estado, Reserva.Estado.EXPIRADA)
        self.assertEqual(segunda.estado, Reserva.Estado.EXPIRADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias_reservadas, 0)

    def test_reserva_inexistente(self) -> None:
        with self.assertRaises(ReservaNoEncontrada):
            liberar_reserva_expirada(999_999)

    @override_settings(RESERVA_TTL_MINUTOS=15)
    def test_ttl_se_toma_de_settings(self) -> None:
        antes = timezone.now()
        reserva = crear_reserva_temporal(self.producto.pk, 1, self.cliente.pk)
        delta = reserva.expira_en - antes
        self.assertGreaterEqual(delta, timedelta(minutes=14, seconds=55))
        self.assertLessEqual(delta, timedelta(minutes=15, seconds=5))


class IngresoCompraTests(InventarioBaseTestCase):
    """Ingreso de mercadería: stock, kardex y series en una sola transacción."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.usuario = Usuario.objects.create_user(
            username="almacenero",
            password="secreta123",
            rol=Usuario.Rol.ALMACEN,
        )

    def test_ingreso_no_serializado(self) -> None:
        resultado = registrar_ingreso_compra(
            self.producto.pk,
            self.almacen.pk,
            5,
            self.usuario,
            "FAC-1000",
        )

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 15)
        self.assertEqual(resultado.items, [])

        movimiento = resultado.movimiento
        self.assertEqual(movimiento.tipo, MovimientoInventario.Tipo.ENTRADA_COMPRA)
        self.assertEqual(movimiento.stock_anterior, 10)
        self.assertEqual(movimiento.stock_resultante, 15)
        self.assertEqual(movimiento.delta, 5)
        self.assertEqual(movimiento.referencia, "FAC-1000")
        self.assertEqual(movimiento.usuario_id, self.usuario.pk)

    def test_ingreso_serializado_crea_items(self) -> None:
        serializado = self.crear_producto_serializado()

        resultado = registrar_ingreso_compra(
            serializado.pk,
            self.almacen.pk,
            3,
            self.usuario,
            "FAC-2000",
            ["SN-300", "SN-301", "SN-302"],
        )

        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias, 3)
        self.assertEqual(len(resultado.items), 3)
        for item in resultado.items:
            self.assertEqual(item.estado, ItemSerializado.Estado.DISPONIBLE)
            self.assertEqual(item.almacen_id, self.almacen.pk)
            self.assertEqual(item.producto_id, serializado.pk)

    def test_series_son_obligatorias_para_serializados(self) -> None:
        serializado = self.crear_producto_serializado()
        with self.assertRaises(SeriesInvalidas):
            registrar_ingreso_compra(
                serializado.pk, self.almacen.pk, 2, self.usuario, "FAC-3000"
            )

    def test_cantidad_de_series_debe_coincidir(self) -> None:
        serializado = self.crear_producto_serializado()
        with self.assertRaises(SeriesInvalidas):
            registrar_ingreso_compra(
                serializado.pk,
                self.almacen.pk,
                3,
                self.usuario,
                "FAC-3001",
                ["SN-400", "SN-401"],
            )

        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias, 0)
        self.assertEqual(MovimientoInventario.objects.count(), 0)

    def test_series_duplicadas_en_base_de_datos(self) -> None:
        serializado = self.crear_producto_serializado()
        registrar_ingreso_compra(
            serializado.pk, self.almacen.pk, 1, self.usuario, "FAC-4000", ["SN-500"]
        )

        with self.assertRaises(SeriesInvalidas):
            registrar_ingreso_compra(
                serializado.pk,
                self.almacen.pk,
                1,
                self.usuario,
                "FAC-4001",
                ["SN-500"],
            )

        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias, 1)
        self.assertEqual(MovimientoInventario.objects.count(), 1)

    def test_series_repetidas_en_la_misma_operacion(self) -> None:
        serializado = self.crear_producto_serializado()
        with self.assertRaises(SeriesInvalidas):
            registrar_ingreso_compra(
                serializado.pk,
                self.almacen.pk,
                2,
                self.usuario,
                "FAC-4002",
                ["SN-600", "sn-600"],
            )

    def test_no_serializado_no_acepta_series(self) -> None:
        with self.assertRaises(SeriesInvalidas):
            registrar_ingreso_compra(
                self.producto.pk,
                self.almacen.pk,
                1,
                self.usuario,
                "FAC-5000",
                ["SN-700"],
            )

    def test_referencia_es_obligatoria(self) -> None:
        with self.assertRaises(MovimientoInvalido):
            registrar_ingreso_compra(
                self.producto.pk, self.almacen.pk, 1, self.usuario, "   "
            )

    def test_almacen_inexistente(self) -> None:
        with self.assertRaises(MovimientoInvalido):
            registrar_ingreso_compra(
                self.producto.pk, 999_999, 1, self.usuario, "FAC-6000"
            )


class ConfirmarReservaTests(InventarioBaseTestCase):
    """Confirmación de pago: la retención se convierte en salida definitiva."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.cliente = Usuario.objects.create_user(
            username="cliente-pago",
            password="secreta123",
        )
        cls.vendedor = Usuario.objects.create_user(
            username="vendedor",
            password="secreta123",
            rol=Usuario.Rol.VENTAS,
        )

    def test_confirma_y_descuenta_stock(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 3, self.cliente.pk)

        confirmada = confirmar_reserva(
            reserva.pk,
            usuario=self.vendedor,
            referencia="PAGO-001",
        )

        self.producto.refresh_from_db()
        self.assertEqual(confirmada.estado, Reserva.Estado.CONFIRMADA)
        self.assertIsNotNone(confirmada.resuelta_en)
        self.assertEqual(self.producto.existencias, 7)
        self.assertEqual(self.producto.existencias_reservadas, 0)

        movimiento = MovimientoInventario.objects.get()
        self.assertEqual(movimiento.tipo, MovimientoInventario.Tipo.SALIDA_VENTA)
        self.assertEqual(movimiento.delta, -3)
        self.assertEqual(movimiento.stock_anterior, 10)
        self.assertEqual(movimiento.stock_resultante, 7)
        self.assertEqual(movimiento.referencia, "PAGO-001")
        self.assertEqual(movimiento.usuario_id, self.vendedor.pk)

    def test_confirma_serializada_y_marca_vendido(self) -> None:
        serializado = self.crear_producto_serializado("LAP-SER-CONF")
        registrar_ingreso_compra(
            serializado.pk,
            self.almacen.pk,
            2,
            self.vendedor,
            "FAC-CONF-01",
            ["SN-900", "SN-901"],
        )
        reserva = crear_reserva_temporal(serializado.pk, 2, self.cliente.pk)

        confirmar_reserva(reserva.pk, usuario=self.vendedor)

        serializado.refresh_from_db()
        self.assertEqual(serializado.existencias, 0)
        self.assertEqual(serializado.existencias_reservadas, 0)
        estados = set(
            ItemSerializado.objects.filter(producto=serializado).values_list(
                "estado", flat=True
            )
        )
        self.assertEqual(estados, {ItemSerializado.Estado.VENDIDO})

    def test_confirmacion_es_idempotente(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 2, self.cliente.pk)

        primera = confirmar_reserva(reserva.pk, usuario=self.vendedor)
        segunda = confirmar_reserva(reserva.pk, usuario=self.vendedor)

        self.assertEqual(primera.estado, Reserva.Estado.CONFIRMADA)
        self.assertEqual(segunda.estado, Reserva.Estado.CONFIRMADA)
        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 8)
        self.assertEqual(MovimientoInventario.objects.count(), 1)

    def test_no_confirma_reserva_vencida(self) -> None:
        reserva = crear_reserva_temporal(
            self.producto.pk, 2, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )

        with self.assertRaises(ReservaVencida):
            confirmar_reserva(reserva.pk, usuario=self.vendedor)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 10)
        self.assertEqual(self.producto.existencias_reservadas, 2)
        self.assertEqual(MovimientoInventario.objects.count(), 0)

    def test_no_confirma_reserva_liberada(self) -> None:
        reserva = crear_reserva_temporal(
            self.producto.pk, 2, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )
        liberar_reserva_expirada(reserva.pk)

        with self.assertRaises(ReservaInvalida):
            confirmar_reserva(reserva.pk, usuario=self.vendedor)

    def test_reserva_inexistente(self) -> None:
        with self.assertRaises(ReservaNoEncontrada):
            confirmar_reserva(999_999, usuario=self.vendedor)

    def test_stock_queda_disponible_para_nuevas_ventas(self) -> None:
        reserva = crear_reserva_temporal(self.producto.pk, 4, self.cliente.pk)

        confirmar_reserva(reserva.pk, usuario=self.vendedor)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias, 6)
        self.assertEqual(self.producto.disponibles, 6)


class LiberarReservasCommandTests(InventarioBaseTestCase):
    """Comando programado que libera reservas vencidas (cron / systemd timer)."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.cliente = Usuario.objects.create_user(
            username="cliente-cron",
            password="secreta123",
        )

    def crear_reserva_vencida(self, cantidad: int = 2) -> Reserva:
        reserva = crear_reserva_temporal(
            self.producto.pk, cantidad, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=5)
        )
        return reserva

    def test_libera_solo_las_vencidas(self) -> None:
        vencida = self.crear_reserva_vencida(2)
        vigente = crear_reserva_temporal(self.producto.pk, 3, self.cliente.pk)
        salida = StringIO()

        call_command("liberar_reservas", stdout=salida)

        vencida.refresh_from_db()
        vigente.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(vencida.estado, Reserva.Estado.EXPIRADA)
        self.assertEqual(vigente.estado, Reserva.Estado.ACTIVA)
        self.assertEqual(self.producto.existencias_reservadas, 3)
        self.assertIn("Reservas liberadas: 1", salida.getvalue())

    def test_dry_run_no_modifica_datos(self) -> None:
        reserva = self.crear_reserva_vencida()
        salida = StringIO()

        call_command("liberar_reservas", dry_run=True, stdout=salida)

        reserva.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.ACTIVA)
        self.assertEqual(self.producto.existencias_reservadas, 2)
        self.assertIn("dry-run", salida.getvalue())

    def test_sin_reservas_vencidas(self) -> None:
        salida = StringIO()

        call_command("liberar_reservas", stdout=salida)

        self.assertIn("No hay reservas vencidas", salida.getvalue())

    def test_segunda_ejecucion_es_inocua(self) -> None:
        self.crear_reserva_vencida(4)
        call_command("liberar_reservas", stdout=StringIO())
        salida = StringIO()

        call_command("liberar_reservas", stdout=salida)

        self.producto.refresh_from_db()
        self.assertEqual(self.producto.existencias_reservadas, 0)
        self.assertIn("No hay reservas vencidas", salida.getvalue())

    def test_limite_invalido(self) -> None:
        with self.assertRaises(CommandError):
            call_command("liberar_reservas", limite=0, stdout=StringIO())


class LiberarExpiradosCommandTests(InventarioBaseTestCase):
    """Comando canónico del Sprint 5 y su alias retrocompatible."""

    @classmethod
    def setUpTestData(cls) -> None:
        super().setUpTestData()
        cls.cliente = Usuario.objects.create_user(
            username="cliente-expirados",
            password="secreta123",
        )

    def crear_vencida(self, cantidad: int = 2) -> Reserva:
        reserva = crear_reserva_temporal(
            self.producto.pk, cantidad, self.cliente.pk, ttl_minutos=1
        )
        Reserva.objects.filter(pk=reserva.pk).update(
            expira_en=timezone.now() - timedelta(minutes=1)
        )
        return reserva

    def test_liberar_expirados_libera_solo_vencidas(self) -> None:
        vencida = self.crear_vencida(2)
        vigente = crear_reserva_temporal(self.producto.pk, 3, self.cliente.pk)
        salida = StringIO()

        call_command("liberar_expirados", stdout=salida)

        vencida.refresh_from_db()
        vigente.refresh_from_db()
        self.producto.refresh_from_db()
        self.assertEqual(vencida.estado, Reserva.Estado.EXPIRADA)
        self.assertEqual(vigente.estado, Reserva.Estado.ACTIVA)
        self.assertEqual(self.producto.existencias_reservadas, 3)
        self.assertIn("Reservas liberadas: 1", salida.getvalue())

    def test_alias_liberar_reservas_delega_en_el_canonico(self) -> None:
        reserva = self.crear_vencida(1)

        call_command("liberar_reservas", stdout=StringIO())

        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, Reserva.Estado.EXPIRADA)
