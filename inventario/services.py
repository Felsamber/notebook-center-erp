"""Capa de servicios del módulo de Inventario y Almacenes.

Este módulo es el **único punto autorizado** para mutar existencias, reservas
y series. Las vistas y los formularios (aún no implementados) solo validan la
entrada, invocan un servicio y renderizan el resultado. Los modelos solo
declaran estructura e invariantes.

Patrón obligatorio de concurrencia (AGENTS.md, «Caso límite de última unidad»)
-----------------------------------------------------------------------------
1. `transaction.atomic()` delimita la unidad de trabajo.
2. `select_for_update()` bloquea la fila del producto antes de leer y escribir,
   de modo que dos operaciones simultáneas (mostrador físico y tienda web) se
   serializan y no pueden vender la misma unidad.
3. `CheckConstraint` en PostgreSQL es la segunda barrera: aunque se saltara
   este módulo, la base de datos rechaza existencias o reservas negativas.

Convención de bloqueo: **siempre Producto antes que Reserva**. Mantener el
mismo orden en todos los servicios evita interbloqueos (deadlocks) cuando dos
transacciones tocan las mismas filas.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Sequence

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone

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
    ItemSerializado,
    MovimientoInventario,
    Producto,
    Reserva,
)

if TYPE_CHECKING:  # solo para anotaciones; evita importar la app en tiempo de ejecución
    from usuarios.models import Usuario

logger = logging.getLogger(__name__)

__all__ = [
    "ResultadoIngresoCompra",
    "ajustar_existencias",
    "confirmar_reserva",
    "crear_reserva_temporal",
    "liberar_reserva_expirada",
    "registrar_entrada",
    "registrar_ingreso_compra",
    "registrar_salida",
]

#: TTL usado cuando `settings.RESERVA_TTL_MINUTOS` no está definido.
_TTL_POR_DEFECTO_MINUTOS = 30


@dataclass(slots=True)
class ResultadoIngresoCompra:
    """Resultado de un ingreso por compra.

    Attributes:
        movimiento: Asiento inmutable del kardex con el stock anterior y resultante.
        items: Unidades serializadas creadas (lista vacía en productos no serializados).
    """

    movimiento: MovimientoInventario
    items: list[ItemSerializado]


# ---------------------------------------------------------------------------
# Utilidades internas (siempre se invocan dentro de un bloque atómico)
# ---------------------------------------------------------------------------
def _ttl_minutos_por_defecto() -> int:
    """Lee el TTL configurado, permitiendo sobrescribirlo con `override_settings`."""
    return int(getattr(settings, "RESERVA_TTL_MINUTOS", _TTL_POR_DEFECTO_MINUTOS))


def _bloquear_producto(producto_id: int) -> Producto:
    """Obtiene el producto con bloqueo pesimista de fila (requiere transacción)."""
    try:
        return Producto.objects.select_for_update().get(pk=producto_id)
    except Producto.DoesNotExist as exc:
        raise ProductoNoEncontrado(producto_id) from exc


def _validar_cantidad(cantidad: Any, *, campo: str = "cantidad") -> int:
    """Valida que la cantidad sea un entero positivo (excluye booleanos)."""
    if not isinstance(cantidad, int) or isinstance(cantidad, bool) or cantidad <= 0:
        raise MovimientoInvalido(
            f"El campo «{campo}» debe ser un número entero mayor que cero.",
            code="cantidad_invalida",
        )
    return cantidad


def _normalizar_costo_unitario(
    valor: Decimal | str | int | None,
) -> Decimal | None:
    """Valida un costo opcional sin sustituir faltantes por precios actuales."""
    if valor is None:
        return None
    try:
        costo = Decimal(str(valor))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise MovimientoInvalido(
            "El costo unitario debe ser un importe decimal no negativo.",
            code="costo_invalido",
        ) from exc
    if (
        not costo.is_finite()
        or costo < 0
        or costo >= Decimal("10000000000")
    ):
        raise MovimientoInvalido(
            "El costo unitario debe ser un importe decimal no negativo.",
            code="costo_invalido",
        )
    try:
        return costo.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise MovimientoInvalido(
            "El costo unitario excede la precisión monetaria admitida.",
            code="costo_invalido",
        ) from exc


def _normalizar_series(lista_series: Sequence[str] | None) -> list[str]:
    """Limpia y valida los números de serie recibidos.

    Rechaza cadenas vacías y duplicados dentro de la misma operación. La
    comparación de duplicados es insensible a mayúsculas para evitar registrar
    dos veces la misma unidad escrita de forma distinta.
    """
    if not lista_series:
        return []

    limpias = [str(serie).strip() for serie in lista_series]
    if any(not serie for serie in limpias):
        raise SeriesInvalidas(
            "La lista de series contiene un valor vacío.",
            code="serie_vacia",
        )

    vistas: set[str] = set()
    duplicadas: list[str] = []
    for serie in limpias:
        clave = serie.casefold()
        if clave in vistas:
            duplicadas.append(serie)
        vistas.add(clave)

    if duplicadas:
        raise SeriesInvalidas(
            "La lista de series contiene duplicados: " + ", ".join(sorted(set(duplicadas))),
            code="series_repetidas",
        )
    return limpias


def _aplicar_variacion(
    *,
    producto: Producto,
    delta: int,
    tipo: str,
    usuario: "Usuario | None" = None,
    ip_address: str | None = None,
    referencia: str = "",
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> MovimientoInventario:
    """Aplica la variación sobre un producto **ya bloqueado** y registra el kardex.

    No abre transacción propia: el llamador es responsable de `atomic()` y de
    haber bloqueado la fila con `select_for_update()`.
    """
    if delta == 0:
        raise MovimientoInvalido(
            "La variación de existencias no puede ser cero.",
            code="delta_invalido",
        )
    if tipo not in MovimientoInventario.Tipo.values:
        raise MovimientoInvalido(
            f"El tipo de movimiento «{tipo}» no es válido.",
            code="tipo_invalido",
        )
    costo_normalizado = _normalizar_costo_unitario(costo_unitario)

    stock_anterior = producto.existencias
    stock_resultante = stock_anterior + delta

    if stock_resultante < 0:
        raise StockInsuficienteError(
            producto,
            solicitado=abs(delta),
            disponible=stock_anterior,
        )

    producto.existencias = stock_resultante
    producto.save(update_fields=["existencias", "actualizado_en"])

    return MovimientoInventario.objects.create(
        producto=producto,
        tipo=tipo,
        delta=delta,
        stock_anterior=stock_anterior,
        stock_resultante=stock_resultante,
        costo_unitario=costo_normalizado,
        referencia=referencia,
        observacion=observacion,
        usuario=usuario if getattr(usuario, "pk", None) else None,
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# 1. Reservas temporales (pedidos web, TTL)
# ---------------------------------------------------------------------------
def crear_reserva_temporal(
    producto_id: int,
    cantidad: int,
    cliente_id: int,
    *,
    ttl_minutos: int | None = None,
) -> Reserva:
    """Retiene stock para un pedido web sin descontarlo del inventario físico.

    El pedido nace en estado «Pendiente de pago»: la reserva compromete
    `existencias_reservadas` y, si el producto es serializado, marca unidades
    concretas como `RESERVADO`. La factura y la venta se consolidan recién
    cuando ventas verifica el pago (AGENTS.md, flujo financiero).

    Args:
        producto_id: Producto a reservar.
        cantidad: Unidades a retener (entero > 0).
        cliente_id: Usuario/cliente que genera el pedido.
        ttl_minutos: Vigencia de la reserva; por defecto `RESERVA_TTL_MINUTOS`.

    Returns:
        La `Reserva` activa creada, con sus ítems serializados asociados.

    Raises:
        ProductoNoEncontrado: El producto no existe.
        ReservaInvalida: Cantidad o TTL inválidos, o cliente inexistente.
        StockInsuficienteError: No hay unidades libres suficientes.
    """
    if not isinstance(cantidad, int) or isinstance(cantidad, bool) or cantidad <= 0:
        raise ReservaInvalida(
            "La cantidad a reservar debe ser un número entero mayor que cero.",
            code="cantidad_invalida",
        )
    ttl = _ttl_minutos_por_defecto() if ttl_minutos is None else ttl_minutos
    if not isinstance(ttl, int) or isinstance(ttl, bool) or ttl <= 0:
        raise ReservaInvalida(
            "El TTL de la reserva debe ser un número entero de minutos mayor que cero.",
            code="ttl_invalido",
        )

    usuario_modelo = get_user_model()
    if not usuario_modelo.objects.filter(pk=cliente_id).exists():
        raise ReservaInvalida(
            f"No existe el cliente con identificador {cliente_id}.",
            code="cliente_no_encontrado",
        )

    with transaction.atomic():
        producto = _bloquear_producto(producto_id)

        # Stock libre = físico - retenido por otras reservas vigentes.
        unidades_libres = producto.existencias - producto.existencias_reservadas
        if unidades_libres < cantidad:
            raise StockInsuficienteError(
                producto,
                solicitado=cantidad,
                disponible=unidades_libres,
            )

        items: list[ItemSerializado] = []
        if producto.es_serializado:
            # Bloquea las unidades concretas para que dos pedidos no tomen la misma.
            items = list(
                ItemSerializado.objects.select_for_update()
                .filter(producto=producto, estado=ItemSerializado.Estado.DISPONIBLE)
                .order_by("fecha_ingreso", "pk")[:cantidad]
            )
            if len(items) < cantidad:
                raise StockInsuficienteError(
                    producto,
                    solicitado=cantidad,
                    disponible=len(items),
                )

        reserva = Reserva.objects.create(
            producto=producto,
            cliente_id=cliente_id,
            cantidad=cantidad,
            estado=Reserva.Estado.ACTIVA,
            expira_en=timezone.now() + timedelta(minutes=ttl),
        )

        if items:
            reserva.items_serializados.set(items)
            ItemSerializado.objects.filter(pk__in=[item.pk for item in items]).update(
                estado=ItemSerializado.Estado.RESERVADO
            )

        # La fila está bloqueada: el incremento no puede perderse por concurrencia.
        producto.existencias_reservadas += cantidad
        producto.save(update_fields=["existencias_reservadas", "actualizado_en"])

    logger.info(
        "Reserva #%s creada: producto=%s cantidad=%d cliente=%s expira=%s",
        reserva.pk,
        producto.sku,
        cantidad,
        cliente_id,
        reserva.expira_en.isoformat(),
    )
    return reserva


def liberar_reserva_expirada(reserva_id: int, *, forzar: bool = False) -> Reserva:
    """Libera una reserva vencida y devuelve las unidades al stock disponible.

    Proceso idempotente: si la reserva ya fue confirmada, cancelada o liberada,
    no hace nada y devuelve el registro tal como está. Está pensado para ser
    invocado por la tarea programada que revisa reservas con TTL vencido.

    Args:
        reserva_id: Reserva a liberar.
        forzar: Permite liberar una reserva aún vigente (requiere autorización
            de Gerencia). Registra el estado como `LIBERADA` en ese caso.

    Returns:
        La reserva actualizada (`EXPIRADA` o `LIBERADA`).

    Raises:
        ReservaNoEncontrada: La reserva no existe.
        ReservaVigente: La reserva sigue dentro de su TTL y no se forzó.
        ReservaInvalida: El stock reservado del producto es inconsistente.
    """
    with transaction.atomic():
        # Lectura sin bloqueo solo para conocer el producto y respetar el orden
        # de bloqueo Producto → Reserva.
        producto_id = (
            Reserva.objects.filter(pk=reserva_id)
            .values_list("producto_id", flat=True)
            .first()
        )
        if producto_id is None:
            raise ReservaNoEncontrada(reserva_id)

        producto = _bloquear_producto(producto_id)
        reserva = Reserva.objects.select_for_update().get(pk=reserva_id)

        if reserva.estado != Reserva.Estado.ACTIVA:
            logger.info(
                "Reserva #%s ya estaba resuelta (%s); no se modifica.",
                reserva.pk,
                reserva.estado,
            )
            return reserva

        ahora = timezone.now()
        vencida = reserva.expira_en <= ahora

        if not vencida and not forzar:
            raise ReservaVigente(reserva)

        if producto.existencias_reservadas < reserva.cantidad:
            raise ReservaInvalida(
                f"La reserva #{reserva.pk} retiene {reserva.cantidad} unidad(es), pero "
                f"«{producto.sku}» solo tiene {producto.existencias_reservadas} reservadas. "
                "Revise la consistencia del inventario antes de liberar.",
                code="reserva_inconsistente",
            )

        producto.existencias_reservadas -= reserva.cantidad
        producto.save(update_fields=["existencias_reservadas", "actualizado_en"])

        # Solo se liberan las unidades que siguen retenidas por esta reserva.
        items_liberados = reserva.items_serializados.filter(
            estado=ItemSerializado.Estado.RESERVADO
        ).update(estado=ItemSerializado.Estado.DISPONIBLE)

        reserva.estado = Reserva.Estado.EXPIRADA if vencida else Reserva.Estado.LIBERADA
        reserva.resuelta_en = ahora
        reserva.save(update_fields=["estado", "resuelta_en", "actualizado_en"])

    logger.info(
        "Reserva #%s liberada (%s): producto=%s cantidad=%d items=%d",
        reserva.pk,
        reserva.estado,
        producto.sku,
        reserva.cantidad,
        items_liberados,
    )
    return reserva


# ---------------------------------------------------------------------------
# 2. Confirmación de pago: descuento definitivo del stock
# ---------------------------------------------------------------------------
def confirmar_reserva(
    reserva_id: int,
    *,
    usuario: "Usuario | None" = None,
    referencia: str = "",
    ip_address: str | None = None,
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> Reserva:
    """Consolida el pago de una reserva y descuenta el stock físico.

    Es el paso «Pendiente de pago → Pagado» del flujo descrito en AGENTS.md:
    la retención temporal se convierte en salida definitiva, se registra el
    asiento inmutable `SALIDA_VENTA` en el kardex y, si el producto es
    serializado, las unidades pasan de `RESERVADO` a `VENDIDO`.

    Es idempotente: confirmar dos veces la misma reserva no descuenta stock dos
    veces; la segunda llamada devuelve la reserva ya confirmada.

    Args:
        reserva_id: Reserva a consolidar.
        usuario: Usuario de ventas que verificó el pago (auditoría).
        referencia: Comprobante de pago o número de factura.
        ip_address: IP del operador (auditoría).
        observacion: Detalle libre del movimiento.

    Returns:
        La reserva en estado `CONFIRMADA`.

    Raises:
        ReservaNoEncontrada: La reserva no existe.
        ReservaVencida: El TTL expiró antes de confirmar el pago.
        ReservaInvalida: La reserva ya fue liberada/cancelada o el stock es
            inconsistente con la retención registrada.

    Nota de integración fiscal:
        AGENTS.md exige emitir la Factura Electrónica en Línea al confirmarse
        el pago. Esa emisión pertenece a `facturacion.services` y la orquestará
        el servicio de ventas; aquí solo se consolida el inventario para no
        acoplar el módulo de almacenes al SIN.
    """
    with transaction.atomic():
        # Lectura sin bloqueo solo para respetar el orden Producto → Reserva.
        producto_id = (
            Reserva.objects.filter(pk=reserva_id)
            .values_list("producto_id", flat=True)
            .first()
        )
        if producto_id is None:
            raise ReservaNoEncontrada(reserva_id)

        producto = _bloquear_producto(producto_id)
        reserva = Reserva.objects.select_for_update().get(pk=reserva_id)

        if reserva.estado == Reserva.Estado.CONFIRMADA:
            logger.info(
                "Reserva #%s ya estaba confirmada; no se descuenta stock nuevamente.",
                reserva.pk,
            )
            return reserva

        if reserva.estado != Reserva.Estado.ACTIVA:
            raise ReservaInvalida(
                f"La reserva #{reserva.pk} está en estado "
                f"«{reserva.get_estado_display()}» y no puede confirmarse.",
                code="reserva_no_activa",
            )

        ahora = timezone.now()
        if reserva.expira_en <= ahora:
            # El barrido automático pudo no haber pasado todavía; no se permite
            # vender unidades que ya no están retenidas.
            raise ReservaVencida(reserva)

        if (
            producto.existencias_reservadas < reserva.cantidad
            or producto.existencias < reserva.cantidad
        ):
            raise ReservaInvalida(
                f"«{producto.sku}» no tiene stock suficiente para consolidar la reserva "
                f"#{reserva.pk} ({reserva.cantidad} u.). Revise la consistencia del inventario.",
                code="reserva_inconsistente",
            )

        items_reservados = reserva.items_serializados.filter(
            estado=ItemSerializado.Estado.RESERVADO
        )
        total_items = items_reservados.count()
        if producto.es_serializado and total_items != reserva.cantidad:
            raise ReservaInvalida(
                f"La reserva #{reserva.pk} debería retener {reserva.cantidad} unidad(es) "
                f"serializada(s) y retiene {total_items}. Revise el inventario.",
                code="reserva_inconsistente",
            )

        # La retención se consume antes de la salida física: el CheckConstraint
        # `existencias_reservadas <= existencias` se evalúa fila por fila, así que
        # el orden de las dos escrituras importa.
        producto.existencias_reservadas -= reserva.cantidad
        producto.save(update_fields=["existencias_reservadas", "actualizado_en"])

        movimiento = _aplicar_variacion(
            producto=producto,
            delta=-reserva.cantidad,
            tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
            usuario=usuario,
            ip_address=ip_address,
            referencia=referencia,
            observacion=observacion,
            costo_unitario=costo_unitario,
        )

        items_vendidos = 0
        if producto.es_serializado:
            items_vendidos = items_reservados.update(
                estado=ItemSerializado.Estado.VENDIDO
            )

        reserva.estado = Reserva.Estado.CONFIRMADA
        reserva.resuelta_en = ahora
        reserva.save(update_fields=["estado", "resuelta_en", "actualizado_en"])

    logger.info(
        "Reserva #%s confirmada: producto=%s cantidad=%d stock=%d→%d items_vendidos=%d "
        "usuario=%s ref=%s",
        reserva.pk,
        producto.sku,
        reserva.cantidad,
        movimiento.stock_anterior,
        movimiento.stock_resultante,
        items_vendidos,
        getattr(usuario, "pk", None),
        referencia,
    )
    return reserva


# ---------------------------------------------------------------------------
# 3. Ingresos por compra
# ---------------------------------------------------------------------------
def registrar_ingreso_compra(
    producto_id: int,
    almacen_id: int,
    cantidad: int,
    usuario: "Usuario | None",
    referencia: str,
    lista_series: Sequence[str] | None = None,
    *,
    ip_address: str | None = None,
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> ResultadoIngresoCompra:
    """Registra el ingreso de mercadería al almacén.

    Incrementa las existencias físicas, crea el asiento inmutable del kardex y,
    si el producto se controla por número de serie, inserta una unidad
    `ItemSerializado` por cada serie recibida.

    Args:
        producto_id: Producto que ingresa.
        almacen_id: Almacén de destino (obligatorio para ubicar las unidades).
        cantidad: Unidades recibidas (entero > 0).
        usuario: Usuario de almacén que registra la operación (auditoría).
        referencia: Factura, recibo o acta de recepción. Obligatoria.
        lista_series: Series del fabricante; obligatoria si el producto es
            serializado y debe tener exactamente `cantidad` elementos.
        ip_address: IP del operador (auditoría).
        observacion: Detalle libre.

    Returns:
        `ResultadoIngresoCompra` con el movimiento creado y los ítems insertados.

    Raises:
        MovimientoInvalido: Cantidad, referencia o almacén inválidos.
        ProductoNoEncontrado: El producto no existe.
        SeriesInvalidas: Series faltantes, sobrantes, vacías o ya registradas.
    """
    _validar_cantidad(cantidad)

    referencia = (referencia or "").strip()
    if not referencia:
        raise MovimientoInvalido(
            "Todo ingreso por compra requiere una referencia documental "
            "(factura, recibo o acta de recepción).",
            code="referencia_requerida",
        )

    series = _normalizar_series(lista_series)

    with transaction.atomic():
        producto = _bloquear_producto(producto_id)

        try:
            almacen = Almacen.objects.get(pk=almacen_id)
        except Almacen.DoesNotExist as exc:
            raise MovimientoInvalido(
                f"No existe el almacén con identificador {almacen_id}.",
                code="almacen_no_encontrado",
            ) from exc

        if producto.es_serializado:
            if not series:
                raise SeriesInvalidas(
                    "El producto se controla por número de serie: envíe una serie "
                    "por cada unidad recibida.",
                    code="series_requeridas",
                )
            if len(series) != cantidad:
                raise SeriesInvalidas(
                    f"Se recibieron {len(series)} series para {cantidad} unidad(es). "
                    "La cantidad debe coincidir exactamente.",
                    code="series_cantidad",
                )
            # Verificación explícita para devolver un error legible; la restricción
            # unique=True sigue siendo la última barrera ante condiciones de carrera.
            ya_registradas = list(
                ItemSerializado.objects.filter(numero_serie__in=series).values_list(
                    "numero_serie", flat=True
                )
            )
            if ya_registradas:
                raise SeriesInvalidas(
                    "Estas series ya existen en el sistema: "
                    + ", ".join(sorted(ya_registradas)),
                    code="series_duplicadas",
                )
        elif series:
            raise SeriesInvalidas(
                "El producto no se controla por número de serie; no envíe `lista_series`.",
                code="series_no_aplican",
            )

        movimiento = _aplicar_variacion(
            producto=producto,
            delta=cantidad,
            tipo=MovimientoInventario.Tipo.ENTRADA_COMPRA,
            usuario=usuario,
            ip_address=ip_address,
            referencia=referencia,
            observacion=observacion,
            costo_unitario=costo_unitario,
        )

        items: list[ItemSerializado] = []
        if producto.es_serializado:
            try:
                # Savepoint propio: si otra caja registra la misma serie en
                # paralelo, solo se revierte la inserción y se informa el motivo.
                with transaction.atomic():
                    items = ItemSerializado.objects.bulk_create(
                        [
                            ItemSerializado(
                                numero_serie=serie,
                                producto=producto,
                                almacen=almacen,
                                estado=ItemSerializado.Estado.DISPONIBLE,
                                fecha_ingreso=timezone.localdate(),
                                costo_adquisicion=_normalizar_costo_unitario(
                                    costo_unitario
                                ),
                            )
                            for serie in series
                        ]
                    )
            except IntegrityError as exc:
                raise SeriesInvalidas(
                    "Alguna de las series fue registrada por otra operación simultánea. "
                    "Verifique los números de serie e intente nuevamente.",
                    code="series_duplicadas",
                ) from exc

    logger.info(
        "Ingreso por compra: producto=%s almacen=%s cantidad=%d ref=%s items=%d stock=%d→%d",
        producto.sku,
        almacen.codigo,
        cantidad,
        referencia,
        len(items),
        movimiento.stock_anterior,
        movimiento.stock_resultante,
    )
    return ResultadoIngresoCompra(movimiento=movimiento, items=items)


# ---------------------------------------------------------------------------
# 4. Ajustes manuales de existencias (mostrador, mermas, devoluciones)
# ---------------------------------------------------------------------------
def ajustar_existencias(
    *,
    producto_id: int,
    delta: int,
    tipo: str,
    usuario: "Usuario | None" = None,
    ip_address: str | None = None,
    referencia: str = "",
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> MovimientoInventario:
    """Aplica una variación de existencias y registra el asiento del kardex.

    Args:
        producto_id: Clave primaria del producto a modificar.
        delta: Variación entera distinta de cero (positiva = ingreso).
        tipo: Valor de `MovimientoInventario.Tipo`.
        usuario: Usuario autenticado que origina la operación (auditoría).
        ip_address: IP del operador o cliente (auditoría).
        referencia: Documento de respaldo (factura, compra, acta).
        observacion: Detalle libre del movimiento.

    Returns:
        El `MovimientoInventario` creado.

    Raises:
        ProductoNoEncontrado: El producto no existe.
        ProductoSerializado: El producto se controla por número de serie.
        StockInsuficienteError: La operación dejaría existencias negativas.
        MovimientoInvalido: `delta` o `tipo` no son válidos.
    """
    if not isinstance(delta, int) or isinstance(delta, bool) or delta == 0:
        raise MovimientoInvalido(
            "La variación de existencias debe ser un número entero distinto de cero.",
            code="delta_invalido",
        )
    if tipo not in MovimientoInventario.Tipo.values:
        raise MovimientoInvalido(
            f"El tipo de movimiento «{tipo}» no es válido.",
            code="tipo_invalido",
        )

    with transaction.atomic():
        producto = _bloquear_producto(producto_id)
        if producto.es_serializado:
            raise ProductoSerializado(producto)

        movimiento = _aplicar_variacion(
            producto=producto,
            delta=delta,
            tipo=tipo,
            usuario=usuario,
            ip_address=ip_address,
            referencia=referencia,
            observacion=observacion,
            costo_unitario=costo_unitario,
        )

    logger.info(
        "Inventario: producto=%s tipo=%s delta=%+d stock=%d→%d usuario=%s ip=%s",
        producto.sku,
        tipo,
        delta,
        movimiento.stock_anterior,
        movimiento.stock_resultante,
        getattr(usuario, "pk", None),
        ip_address,
    )
    return movimiento


def registrar_entrada(
    *,
    producto_id: int,
    cantidad: int,
    tipo: str = MovimientoInventario.Tipo.ENTRADA_COMPRA,
    usuario: "Usuario | None" = None,
    ip_address: str | None = None,
    referencia: str = "",
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> MovimientoInventario:
    """Registra un ingreso de `cantidad` unidades al almacén."""
    _validar_cantidad(cantidad)
    return ajustar_existencias(
        producto_id=producto_id,
        delta=cantidad,
        tipo=tipo,
        usuario=usuario,
        ip_address=ip_address,
        referencia=referencia,
        observacion=observacion,
        costo_unitario=costo_unitario,
    )


def registrar_salida(
    *,
    producto_id: int,
    cantidad: int,
    tipo: str = MovimientoInventario.Tipo.SALIDA_VENTA,
    usuario: "Usuario | None" = None,
    ip_address: str | None = None,
    referencia: str = "",
    observacion: str = "",
    costo_unitario: Decimal | str | int | None = None,
) -> MovimientoInventario:
    """Registra un egreso de `cantidad` unidades del almacén."""
    _validar_cantidad(cantidad)
    return ajustar_existencias(
        producto_id=producto_id,
        delta=-cantidad,
        tipo=tipo,
        usuario=usuario,
        ip_address=ip_address,
        referencia=referencia,
        observacion=observacion,
        costo_unitario=costo_unitario,
    )
