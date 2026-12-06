"""Errores de dominio del módulo de compras.

Las vistas (cuando existan) solo traducen estas excepciones a mensajes. La
lógica de estados, aprobación y recepción vive en `compras.services`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError

if TYPE_CHECKING:  # evita import circular: models.py no importa este módulo
    from .models import DetalleOrdenCompra, OrdenCompra


class ComprasError(ValidationError):
    """Error de negocio controlado del dominio de compras."""


class ProveedorNoEncontrado(ComprasError):
    """No existe el proveedor solicitado."""

    def __init__(self, proveedor_id: int) -> None:
        self.proveedor_id = proveedor_id
        super().__init__(
            f"No existe el proveedor con identificador {proveedor_id}.",
            code="proveedor_no_encontrado",
        )


class OrdenCompraNoEncontrada(ComprasError):
    """No existe la orden de compra solicitada."""

    def __init__(self, orden_id: int) -> None:
        self.orden_id = orden_id
        super().__init__(
            f"No existe la orden de compra #{orden_id}.",
            code="orden_no_encontrada",
        )


class OrdenNoSolicitable(ComprasError):
    """La orden no está en condiciones de aprobarse formalmente."""

    def __init__(self, orden: "OrdenCompra", motivo: str) -> None:
        self.orden = orden
        super().__init__(
            f"La orden de compra #{orden.pk} no puede solicitarse: {motivo}. "
            f"Estado actual: «{orden.get_estado_display()}».",
            code="orden_no_solicitable",
        )


class OrdenNoRecepcionable(ComprasError):
    """La orden no se encuentra en un estado que permita recibir mercadería."""

    def __init__(self, orden: "OrdenCompra", motivo: str) -> None:
        self.orden = orden
        super().__init__(
            f"La orden de compra #{orden.pk} no puede recibirse: {motivo}. "
            f"Estado actual: «{orden.get_estado_display()}».",
            code="orden_no_recepcionable",
        )


class OrdenSinDetalles(ComprasError):
    """La orden no tiene líneas de detalle para la operación solicitada."""

    def __init__(self, orden: "OrdenCompra", operacion: str = "recibir") -> None:
        self.orden = orden
        self.operacion = operacion
        super().__init__(
            f"La orden de compra #{orden.pk} no tiene detalles. "
            f"Agregue al menos un producto antes de {operacion}.",
            code="orden_sin_detalles",
        )


class DetalleOrdenInvalido(ComprasError):
    """Una línea de la orden no es válida para la solicitud formal."""

    def __init__(
        self,
        orden: "OrdenCompra",
        detalle: "DetalleOrdenCompra",
        motivo: str,
    ) -> None:
        self.orden = orden
        self.detalle = detalle
        producto = getattr(detalle, "producto", None)
        sku = getattr(producto, "sku", detalle.producto_id)
        super().__init__(
            f"El detalle #{detalle.pk} de la orden OC-{orden.pk} "
            f"(producto {sku}) no es válido: {motivo}.",
            code="detalle_orden_invalido",
        )


class SolicitudInvalida(ComprasError):
    """Los datos de entrada de la solicitud no son utilizables."""


class UsuarioNoAutorizado(ComprasError):
    """El usuario no tiene permisos para aprobar órdenes de compra."""


class RecepcionInvalida(ComprasError):
    """Los datos de la recepción no son utilizables."""


class SeriesPorProductoInvalidas(RecepcionInvalida):
    """El mapa `series_por_producto` no tiene la forma esperada."""
