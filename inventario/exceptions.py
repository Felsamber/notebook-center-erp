"""Errores de dominio del módulo de inventario.

La capa de servicios los lanza; las vistas (cuando existan) solo los traducen
a mensajes para el usuario. Heredan de `ValidationError` para integrarse con
formularios y con el panel de administración.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError

if TYPE_CHECKING:  # evita import circular: models.py no importa este módulo
    from .models import Producto, Reserva


class InventarioError(ValidationError):
    """Error de negocio controlado del dominio de inventario."""


class StockInsuficienteError(InventarioError):
    """No hay unidades libres suficientes para completar la operación.

    Se usa tanto en ajustes de stock como en reservas temporales. En reservas,
    `disponible` representa el stock libre (`existencias - existencias_reservadas`).
    """

    def __init__(self, producto: "Producto", solicitado: int, disponible: int) -> None:
        self.producto = producto
        self.solicitado = solicitado
        self.disponible = disponible
        super().__init__(
            f"Existencias insuficientes para «{producto.nombre}» (SKU {producto.sku}): "
            f"se solicitan {solicitado} unidad(es) y solo hay {disponible} disponibles.",
            code="stock_insuficiente",
        )


# Alias retrocompatible con el Sprint 1.
StockInsuficiente = StockInsuficienteError


class ProductoSerializado(InventarioError):
    """El producto se controla por número de serie y no admite stock agregado."""

    def __init__(self, producto: "Producto") -> None:
        self.producto = producto
        super().__init__(
            f"«{producto.nombre}» (SKU {producto.sku}) se controla por número de serie. "
            "Registre el movimiento sobre el ítem serializado correspondiente.",
            code="producto_serializado",
        )


class MovimientoInvalido(InventarioError):
    """El movimiento solicitado no cumple las reglas del kardex."""


class ProductoNoEncontrado(InventarioError):
    """No existe el producto solicitado."""

    def __init__(self, producto_id: int) -> None:
        self.producto_id = producto_id
        super().__init__(
            f"No existe el producto con identificador {producto_id}.",
            code="producto_no_encontrado",
        )


class ReservaInvalida(InventarioError):
    """La reserva no puede crearse o modificarse con los datos recibidos."""


class ReservaVigente(ReservaInvalida):
    """Se intentó liberar una reserva que todavía está dentro de su TTL."""

    def __init__(self, reserva: "Reserva") -> None:
        self.reserva = reserva
        super().__init__(
            f"La reserva #{reserva.pk} sigue vigente hasta {reserva.expira_en:%Y-%m-%d %H:%M}. "
            "Use `forzar=True` solo si Gerencia autorizó la liberación anticipada.",
            code="reserva_vigente",
        )


class ReservaVencida(ReservaInvalida):
    """Se intentó confirmar una reserva cuyo TTL ya expiró."""

    def __init__(self, reserva: "Reserva") -> None:
        self.reserva = reserva
        super().__init__(
            f"La reserva #{reserva.pk} venció el {reserva.expira_en:%Y-%m-%d %H:%M} y ya no "
            "retiene stock. Registre una nueva reserva o venda desde el stock disponible.",
            code="reserva_vencida",
        )


class SeriesInvalidas(InventarioError):
    """Los números de serie no coinciden con la operación de compra."""


class ReservaNoEncontrada(InventarioError):
    """No existe la reserva solicitada."""

    def __init__(self, reserva_id: int) -> None:
        self.reserva_id = reserva_id
        super().__init__(
            f"No existe la reserva #{reserva_id}.",
            code="reserva_no_encontrada",
        )
