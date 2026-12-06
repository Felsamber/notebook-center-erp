"""Pruebas del módulo de servicio técnico y garantías.

Cubren la apertura atómica de una orden sobre un equipo vendido, el cálculo de
cobertura de garantía, el bloqueo de equipos no vendidos o ya en taller, la
generación del correlativo y el consumo de repuestos con su asiento de kardex.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core.exceptions import RegistroInmutable
from core.models import BitacoraAuditoria
from facturacion.services import orquestar_venta_facturada
from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
)
from inventario.services import crear_reserva_temporal, registrar_ingreso_compra
from usuarios.models import Usuario

from .exceptions import (
    ClienteInvalido,
    ClienteNoEncontrado,
    ConsumoInvalido,
    DatosOrdenInvalidos,
    EquipoNoPerteneceAlCliente,
    EquipoNoVendido,
    EquipoYaEnServicio,
    OrdenNoListaParaEntrega,
    OrdenServicioCerrada,
    TecnicoNoAutorizado,
)
from .models import (
    ConsumoRepuesto,
    EstadoGarantia,
    EstadoOrdenServicio,
    Garantia,
    OrdenServicio,
)
from .services import (
    abrir_orden_servicio,
    entregar_equipo_reparado,
    registrar_consumo_repuesto,
)


class ServicioTecnicoBaseTestCase(TestCase):
    """Datos mínimos compartidos por las pruebas de taller."""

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
        cls.otro_cliente = Usuario.objects.create_user(
            username="otro_cliente",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        cls.tecnico = Usuario.objects.create_user(
            username="tecnico",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.LABORATORIO,
        )
        cls.gerente = Usuario.objects.create_user(
            username="gerente",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.GERENTE,
        )

        cls.categoria = Categoria.objects.create(nombre="Laptops")
        cls.marca = Marca.objects.create(nombre="Lenovo")
        cls.almacen = Almacen.objects.create(codigo="ALM-01", nombre="Almacén central")

        cls.producto_equipo = Producto.objects.create(
            sku="LAP-SER-001",
            nombre="Laptop Lenovo ThinkPad",
            categoria=cls.categoria,
            marca=cls.marca,
            es_serializado=True,
            precio_costo=Decimal("800.00"),
            precio_venta=Decimal("1130.00"),
        )
        cls.producto_repuesto = Producto.objects.create(
            sku="REP-001",
            nombre="Cargador Lenovo 65W",
            categoria=cls.categoria,
            marca=cls.marca,
            es_serializado=False,
            precio_costo=Decimal("25.00"),
            precio_venta=Decimal("40.00"),
        )

        registrar_ingreso_compra(
            cls.producto_equipo.pk,
            cls.almacen.pk,
            1,
            cls.vendedor,
            "FAC-COMPRA-EQ",
            ["SN-EQ-001"],
        )
        registrar_ingreso_compra(
            cls.producto_repuesto.pk,
            cls.almacen.pk,
            20,
            cls.vendedor,
            "FAC-COMPRA-REP",
        )

        cls.item = ItemSerializado.objects.get(numero_serie="SN-EQ-001")
        cls.datos_cliente = {
            "nit": "123456789",
            "razon_social": "Cliente de Prueba S.R.L.",
            "codigo_tipo_documento": "NIT",
            "email": "cliente@example.com",
        }
        reserva = crear_reserva_temporal(
            cls.producto_equipo.pk,
            1,
            cls.cliente.pk,
        )
        cls.factura = orquestar_venta_facturada(
            reserva.pk,
            cls.vendedor,
            cls.datos_cliente,
        )
        cls.item.refresh_from_db()

    def abrir(self, **kwargs) -> OrdenServicio:
        """Abre una orden con los valores por defecto del caso de prueba."""
        parametros = {
            "item_serializado_id": self.item.pk,
            "cliente_id": self.cliente.pk,
            "usuario_tecnico": self.tecnico,
            "falla_reportada": "El equipo no enciende.",
        }
        parametros.update(kwargs)
        return abrir_orden_servicio(**parametros)

    def preparar_entrega(self, **kwargs) -> OrdenServicio:
        """Abre una orden y la avanza hasta «Listo para entrega»."""
        orden = self.abrir(**kwargs)
        for estado in (
            EstadoOrdenServicio.DIAGNOSTICO,
            EstadoOrdenServicio.EN_REPARACION,
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
        ):
            orden.estado = estado
            orden.save()
        return orden

    def crear_garantia(self, **kwargs) -> Garantia:
        """Registra una garantía con fechas por defecto de un año."""
        hoy = timezone.localdate()
        return Garantia.objects.create(
            item_serializado=kwargs.pop("item_serializado", self.item),
            factura=kwargs.pop("factura", self.factura),
            fecha_inicio=kwargs.pop("fecha_inicio", hoy),
            fecha_fin=kwargs.pop("fecha_fin", hoy + timedelta(days=365)),
            estado=kwargs.pop("estado", EstadoGarantia.ACTIVA),
            **kwargs,
        )

    def crear_equipo_vendido(self, numero_serie: str) -> ItemSerializado:
        """Ingresa y vende una segunda unidad serializada al mismo cliente."""
        registrar_ingreso_compra(
            self.producto_equipo.pk,
            self.almacen.pk,
            1,
            self.vendedor,
            f"FAC-COMPRA-{numero_serie}",
            [numero_serie],
        )
        item = ItemSerializado.objects.get(numero_serie=numero_serie)
        reserva = crear_reserva_temporal(
            self.producto_equipo.pk,
            1,
            self.cliente.pk,
        )
        orquestar_venta_facturada(
            reserva.pk,
            self.vendedor,
            self.datos_cliente,
        )
        item.refresh_from_db()
        return item


class AperturaOrdenServicioTests(ServicioTecnicoBaseTestCase):
    """Apertura de la orden, estado del equipo y bitácora."""

    def test_abre_orden_y_marca_equipo_en_servicio(self) -> None:
        orden = self.abrir(ip_address="127.0.0.1")

        self.assertIsInstance(orden, OrdenServicio)
        self.assertTrue(orden.numero.startswith("OS-"))
        self.assertEqual(orden.estado, EstadoOrdenServicio.RECEPCION)
        self.assertIsNone(orden.garantia_id)
        self.assertTrue(orden.abierta)

        self.item.refresh_from_db()
        self.assertEqual(self.item.estado, ItemSerializado.Estado.EN_SERVICIO)

        asiento = BitacoraAuditoria.objects.get(
            entidad=OrdenServicio.__name__,
            entidad_id=str(orden.pk),
        )
        self.assertEqual(asiento.modulo, "servicio_tecnico")
        self.assertEqual(asiento.usuario, self.tecnico)
        self.assertEqual(str(asiento.ip_address), "127.0.0.1")
        self.assertEqual(asiento.estado_nuevo, EstadoOrdenServicio.RECEPCION)

    def test_asocia_garantia_activa_vigente(self) -> None:
        garantia = self.crear_garantia()

        orden = self.abrir()

        self.assertEqual(orden.garantia_id, garantia.pk)
        self.assertTrue(orden.cubierta_por_garantia)

    def test_garantia_vencida_se_marca_y_no_se_asocia(self) -> None:
        hoy = timezone.localdate()
        garantia = self.crear_garantia(
            fecha_inicio=hoy - timedelta(days=100),
            fecha_fin=hoy - timedelta(days=1),
        )

        orden = self.abrir()

        self.assertIsNone(orden.garantia_id)
        garantia.refresh_from_db()
        self.assertEqual(garantia.estado, EstadoGarantia.VENCIDA)

    def test_garantia_futura_no_se_asocia_ni_se_modifica(self) -> None:
        hoy = timezone.localdate()
        garantia = self.crear_garantia(
            fecha_inicio=hoy + timedelta(days=1),
            fecha_fin=hoy + timedelta(days=365),
        )

        orden = self.abrir()

        self.assertIsNone(orden.garantia_id)
        garantia.refresh_from_db()
        self.assertEqual(garantia.estado, EstadoGarantia.ACTIVA)

    def test_rechaza_equipo_no_vendido(self) -> None:
        registrar_ingreso_compra(
            self.producto_equipo.pk,
            self.almacen.pk,
            1,
            self.vendedor,
            "FAC-COMPRA-NUEVO",
            ["SN-EQ-NUEVO"],
        )
        item_nuevo = ItemSerializado.objects.get(numero_serie="SN-EQ-NUEVO")

        with self.assertRaises(EquipoNoVendido):
            self.abrir(item_serializado_id=item_nuevo.pk)

    def test_rechaza_equipo_de_otro_cliente(self) -> None:
        with self.assertRaises(EquipoNoPerteneceAlCliente):
            self.abrir(cliente_id=self.otro_cliente.pk)

    def test_rechaza_segunda_orden_sobre_el_mismo_equipo(self) -> None:
        self.abrir()

        with self.assertRaises(EquipoYaEnServicio):
            self.abrir()

    def test_rechaza_tecnico_sin_rol_de_taller(self) -> None:
        with self.assertRaises(TecnicoNoAutorizado):
            self.abrir(usuario_tecnico=self.vendedor)

    def test_rechaza_falla_vacia(self) -> None:
        with self.assertRaises(DatosOrdenInvalidos):
            self.abrir(falla_reportada="   ")

    def test_rechaza_ip_invalida(self) -> None:
        with self.assertRaises(DatosOrdenInvalidos):
            self.abrir(ip_address="999.999.999.999")

    def test_rechaza_cliente_inexistente(self) -> None:
        with self.assertRaises(ClienteNoEncontrado):
            self.abrir(cliente_id=999_999)

    def test_rechaza_cliente_inactivo(self) -> None:
        cliente = Usuario.objects.get(pk=self.cliente.pk)
        cliente.is_active = False
        cliente.save(update_fields=["is_active"])

        with self.assertRaises(ClienteInvalido):
            self.abrir()

    def test_numero_correlativo_es_unico_y_secuencial(self) -> None:
        otro_item = self.crear_equipo_vendido("SN-EQ-002")

        primera = self.abrir()
        segunda = self.abrir(item_serializado_id=otro_item.pk)

        self.assertEqual(primera.numero, "OS-000001")
        self.assertEqual(segunda.numero, "OS-000002")
        self.assertNotEqual(primera.numero, segunda.numero)


class InmutabilidadOrdenServicioTests(ServicioTecnicoBaseTestCase):
    """Guardas de inmutabilidad y flujo de estados de la orden."""

    def test_no_permite_eliminar_la_orden(self) -> None:
        orden = self.abrir()

        with self.assertRaises(RegistroInmutable):
            orden.delete()

    def test_no_permite_editar_la_falla_reportada(self) -> None:
        orden = self.abrir()
        orden.falla_reportada = "Otra falla distinta."

        with self.assertRaises(RegistroInmutable):
            orden.save()

    def test_no_permite_saltar_estados(self) -> None:
        orden = self.abrir()
        orden.estado = EstadoOrdenServicio.ENTREGADO
        orden.fecha_entrega = timezone.now()

        with self.assertRaises(RegistroInmutable):
            orden.save()

    def test_permite_avanzar_por_el_flujo_hasta_entregar(self) -> None:
        orden = self.abrir()

        for estado in (
            EstadoOrdenServicio.DIAGNOSTICO,
            EstadoOrdenServicio.EN_REPARACION,
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
            EstadoOrdenServicio.ENTREGADO,
        ):
            orden.estado = estado
            orden.save()

        orden.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrdenServicio.ENTREGADO)
        self.assertIsNotNone(orden.fecha_entrega)
        self.assertFalse(orden.abierta)


class ConsumoRepuestoTests(ServicioTecnicoBaseTestCase):
    """Consumo de repuestos: kardex, stock y guardas de dominio."""

    def test_descuenta_stock_y_registra_kardex(self) -> None:
        orden = self.abrir()

        consumo = registrar_consumo_repuesto(
            orden.pk,
            self.producto_repuesto.pk,
            3,
            self.tecnico,
            ip_address="127.0.0.1",
        )

        self.producto_repuesto.refresh_from_db()
        self.assertEqual(self.producto_repuesto.existencias, 17)
        self.assertEqual(consumo.cantidad, 3)
        self.assertIsNotNone(consumo.movimiento_inventario)
        self.assertEqual(
            consumo.movimiento_inventario.tipo,
            MovimientoInventario.Tipo.SALIDA_SERVICIO,
        )
        self.assertEqual(
            consumo.movimiento_inventario.stock_resultante,
            17,
        )

        asiento = BitacoraAuditoria.objects.get(
            entidad=ConsumoRepuesto.__name__,
            entidad_id=str(consumo.pk),
        )
        self.assertEqual(asiento.modulo, "servicio_tecnico")
        self.assertEqual(asiento.usuario, self.tecnico)

    def test_rechaza_repuesto_serializado(self) -> None:
        orden = self.abrir()

        with self.assertRaises(ConsumoInvalido):
            registrar_consumo_repuesto(
                orden.pk,
                self.producto_equipo.pk,
                1,
                self.tecnico,
            )

    def test_rechaza_cantidad_invalida(self) -> None:
        orden = self.abrir()

        with self.assertRaises(ConsumoInvalido):
            registrar_consumo_repuesto(
                orden.pk,
                self.producto_repuesto.pk,
                0,
                self.tecnico,
            )

    def test_rechaza_consumo_duplicado_en_la_misma_orden(self) -> None:
        orden = self.abrir()
        registrar_consumo_repuesto(
            orden.pk,
            self.producto_repuesto.pk,
            1,
            self.tecnico,
        )

        with self.assertRaises(ConsumoInvalido):
            registrar_consumo_repuesto(
                orden.pk,
                self.producto_repuesto.pk,
                1,
                self.tecnico,
            )

    def test_rechaza_tecnico_no_asignado(self) -> None:
        orden = self.abrir()
        otro_tecnico = Usuario.objects.create_user(
            username="tecnico_2",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.LABORATORIO,
        )

        with self.assertRaises(TecnicoNoAutorizado):
            registrar_consumo_repuesto(
                orden.pk,
                self.producto_repuesto.pk,
                1,
                otro_tecnico,
            )

    def test_permite_consumo_a_gerencia(self) -> None:
        orden = self.abrir()

        consumo = registrar_consumo_repuesto(
            orden.pk,
            self.producto_repuesto.pk,
            2,
            self.gerente,
        )

        self.assertEqual(consumo.cantidad, 2)

    def test_rechaza_consumo_en_orden_entregada(self) -> None:
        orden = self.abrir()
        for estado in (
            EstadoOrdenServicio.DIAGNOSTICO,
            EstadoOrdenServicio.EN_REPARACION,
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
            EstadoOrdenServicio.ENTREGADO,
        ):
            orden.estado = estado
            orden.save()

        with self.assertRaises(OrdenServicioCerrada):
            registrar_consumo_repuesto(
                orden.pk,
                self.producto_repuesto.pk,
                1,
                self.tecnico,
            )

    def test_consumo_es_inmutable(self) -> None:
        orden = self.abrir()
        consumo = registrar_consumo_repuesto(
            orden.pk,
            self.producto_repuesto.pk,
            1,
            self.tecnico,
        )

        consumo.cantidad = 5
        with self.assertRaises(RegistroInmutable):
            consumo.save()

        with self.assertRaises(RegistroInmutable):
            consumo.delete()


class EntregaEquipoTests(ServicioTecnicoBaseTestCase):
    """Cierre de la orden y retorno del equipo al estado comercial VENDIDO."""

    def test_entrega_cierra_orden_y_devuelve_equipo_a_vendido(self) -> None:
        orden = self.preparar_entrega()

        resultado = entregar_equipo_reparado(
            orden.pk,
            self.tecnico,
            ip_address="127.0.0.1",
        )

        self.assertEqual(resultado.pk, orden.pk)
        self.assertEqual(resultado.estado, EstadoOrdenServicio.ENTREGADO)
        self.assertIsNotNone(resultado.fecha_entrega)
        self.assertFalse(resultado.abierta)

        self.item.refresh_from_db()
        self.assertEqual(self.item.estado, ItemSerializado.Estado.VENDIDO)

        asiento = BitacoraAuditoria.objects.get(
            entidad=OrdenServicio.__name__,
            entidad_id=str(orden.pk),
            accion="ACTUALIZAR",
        )
        self.assertEqual(asiento.usuario, self.tecnico)
        self.assertEqual(str(asiento.ip_address), "127.0.0.1")
        self.assertEqual(
            asiento.estado_anterior,
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
        )
        self.assertEqual(asiento.estado_nuevo, EstadoOrdenServicio.ENTREGADO)
        self.assertEqual(asiento.detalle["equipo"]["numero_serie"], self.item.numero_serie)

    def test_rechaza_entrega_si_la_orden_no_esta_lista(self) -> None:
        orden = self.abrir()

        with self.assertRaises(OrdenNoListaParaEntrega):
            entregar_equipo_reparado(orden.pk, self.tecnico)

        orden.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrdenServicio.RECEPCION)
        self.assertEqual(self.item.estado, ItemSerializado.Estado.EN_SERVICIO)

    def test_rechaza_entrega_duplicada(self) -> None:
        orden = self.preparar_entrega()
        entregar_equipo_reparado(orden.pk, self.tecnico)

        with self.assertRaises(OrdenServicioCerrada):
            entregar_equipo_reparado(orden.pk, self.tecnico)

    def test_rechaza_tecnico_no_asignado(self) -> None:
        orden = self.preparar_entrega()
        otro_tecnico = Usuario.objects.create_user(
            username="tecnico_entrega",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.LABORATORIO,
        )

        with self.assertRaises(TecnicoNoAutorizado):
            entregar_equipo_reparado(orden.pk, otro_tecnico)

    def test_permite_entrega_por_gerencia(self) -> None:
        orden = self.preparar_entrega()

        entregado = entregar_equipo_reparado(orden.pk, self.gerente)

        self.assertEqual(entregado.estado, EstadoOrdenServicio.ENTREGADO)

    def test_rechaza_ip_invalida(self) -> None:
        orden = self.preparar_entrega()

        with self.assertRaises(DatosOrdenInvalidos):
            entregar_equipo_reparado(orden.pk, self.tecnico, ip_address="999.0.0.1")

    def test_entrega_es_atomica_si_falla_la_bitacora(self) -> None:
        orden = self.preparar_entrega()

        with patch(
            "servicio_tecnico.services.BitacoraAuditoria.objects.create",
            side_effect=RuntimeError("fallo simulado de auditoría"),
        ):
            with self.assertRaises(RuntimeError):
                entregar_equipo_reparado(orden.pk, self.tecnico)

        orden.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(orden.estado, EstadoOrdenServicio.LISTO_PARA_ENTREGA)
        self.assertIsNone(orden.fecha_entrega)
        self.assertEqual(self.item.estado, ItemSerializado.Estado.EN_SERVICIO)
