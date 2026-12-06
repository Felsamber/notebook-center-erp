"""Errores de dominio del canal de comercio electrónico.

La tienda no redefine las reglas de inventario: reutiliza
`inventario.exceptions.StockInsuficienteError` para los conflictos de stock y
solo añade los errores propios del carrito y del checkout. Las vistas traducen
estas excepciones a mensajes para el cliente.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError


class TiendaError(ValidationError):
    """Error de negocio controlado de la tienda pública."""


class CarritoVacio(TiendaError):
    """Se intentó confirmar un checkout sin unidades en el carrito."""

    def __init__(self) -> None:
        super().__init__(
            "El carrito está vacío. Agregue al menos un producto antes de confirmar.",
            code="carrito_vacio",
        )


class ProductoNoDisponible(TiendaError):
    """El producto solicitado no está publicado o fue desactivado."""

    def __init__(self, producto_id: int) -> None:
        self.producto_id = producto_id
        super().__init__(
            "El producto ya no está disponible en la tienda. "
            "Actualice el catálogo e intente nuevamente.",
            code="producto_no_disponible",
        )


class PedidoInvalido(TiendaError):
    """La cabecera del pedido no puede crearse con los datos recibidos."""
