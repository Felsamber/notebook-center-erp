"""Procesadores de contexto de la tienda pública."""

from __future__ import annotations


def carrito(request) -> dict[str, int]:
    """Expone la cantidad total de unidades del carrito a todas las plantillas.

    El carrito vive en la sesión para no crear una tabla de carrito persistente
    antes de que el cliente confirme la intención de compra. La reserva real de
    stock se crea recién en el checkout, mediante el servicio de inventario.
    """
    crudo = request.session.get("tienda_carrito", {})
    total = 0
    if isinstance(crudo, dict):
        for valor in crudo.values():
            try:
                cantidad = int(valor)
            except (TypeError, ValueError):
                continue
            if cantidad > 0:
                total += cantidad
    return {"carrito_cantidad": total}
