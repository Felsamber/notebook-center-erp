"""Capa de servicios del canal de comercio electrónico.

La tienda pública no implementa lógica de negocio propia: consume el catálogo
único de `inventario` y delega toda mutación de stock en
`inventario.services`. Este módulo solo orquesta el carrito de sesión y el
checkout, de modo que las vistas queden reducidas a validar entrada, invocar
servicios y renderizar plantillas (AGENTS.md, «Capa de Servicios Explícita»).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.db.models import QuerySet

from inventario.models import Categoria, Producto
from inventario.services import crear_reserva_temporal

from .exceptions import CarritoVacio, PedidoInvalido, ProductoNoDisponible
from .models import EstadoPedido, Pedido, SecuenciaPedido

# Clave de sesión donde vive el carrito. Estructura: {"<producto_id>": cantidad}.
CLAVE_CARRITO = "tienda_carrito"

#: Tipo de documento del correlativo de pedidos web.
_TIPO_DOCUMENTO_PEDIDO = "PEDIDO"


# ---------------------------------------------------------------------------
# Catálogo público
# ---------------------------------------------------------------------------
def productos_publicados(
    *,
    busqueda: str = "",
    categoria_id: int | None = None,
) -> QuerySet[Producto]:
    """Devuelve el catálogo visible en la tienda.

    Solo expone productos con `publicado_web=True` y `activo=True`, tal como
    exige el canal de e-commerce único. El stock libre se calcula en la
    propiedad `Producto.disponibles` (físico menos reservado).
    """
    consulta = Producto.objects.filter(
        publicado_web=True,
        activo=True,
    ).select_related("categoria", "marca")

    busqueda = busqueda.strip()
    if busqueda:
        consulta = consulta.filter(nombre__icontains=busqueda)

    if categoria_id is not None:
        consulta = consulta.filter(categoria_id=categoria_id)

    return consulta.order_by("nombre")


def categorias_publicadas() -> QuerySet[Categoria]:
    """Categorías que tienen al menos un producto visible en la tienda."""
    return (
        Categoria.objects.filter(
            activo=True,
            productos__publicado_web=True,
            productos__activo=True,
        )
        .distinct()
        .order_by("nombre")
    )


# ---------------------------------------------------------------------------
# Carrito de sesión
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LineaCarrito:
    """Línea del carrito con el producto y su subtotal calculado."""

    producto: Producto
    cantidad: int

    @property
    def subtotal(self) -> Decimal:
        return self.producto.precio_venta * self.cantidad

    @property
    def disponible(self) -> int:
        return self.producto.disponibles


def normalizar_carrito(crudo: Mapping | None) -> dict[int, int]:
    """Convierte el carrito de la sesión a `{producto_id: cantidad}` válido.

    Descarta claves no numéricas, cantidades no enteras o no positivas. La
    cantidad se limita a un entero positivo; la disponibilidad real se valida
    recién al confirmar el checkout, para no retener stock mientras el cliente
    sigue navegando.
    """
    limpio: dict[int, int] = {}
    if not isinstance(crudo, Mapping):
        return limpio

    for clave, valor in crudo.items():
        try:
            producto_id = int(clave)
        except (TypeError, ValueError):
            continue
        if producto_id <= 0:
            continue
        try:
            cantidad = int(valor)
        except (TypeError, ValueError):
            continue
        if cantidad <= 0:
            continue
        limpio[producto_id] = min(cantidad, 99)
    return limpio


def guardar_carrito(session, carrito: Mapping[int, int]) -> None:
    """Persiste el carrito normalizado en la sesión del cliente."""
    session[CLAVE_CARRITO] = {str(pid): int(cant) for pid, cant in carrito.items() if cant > 0}
    session.modified = True


def agregar_producto(session, producto_id: int, cantidad: int = 1) -> None:
    """Suma unidades de un producto publicado al carrito de la sesión."""
    if cantidad <= 0:
        raise ProductoNoDisponible(producto_id)

    if not Producto.objects.filter(
        pk=producto_id,
        publicado_web=True,
        activo=True,
    ).exists():
        raise ProductoNoDisponible(producto_id)

    carrito = normalizar_carrito(session.get(CLAVE_CARRITO))
    carrito[producto_id] = min(carrito.get(producto_id, 0) + cantidad, 99)
    guardar_carrito(session, carrito)


def actualizar_cantidad(session, producto_id: int, cantidad: int) -> None:
    """Fija la cantidad de una línea. Cero o menos la elimina del carrito."""
    carrito = normalizar_carrito(session.get(CLAVE_CARRITO))
    if cantidad <= 0:
        carrito.pop(int(producto_id), None)
    else:
        if int(producto_id) not in carrito:
            raise ProductoNoDisponible(producto_id)
        carrito[int(producto_id)] = min(cantidad, 99)
    guardar_carrito(session, carrito)


def eliminar_producto(session, producto_id: int) -> None:
    """Quita una línea del carrito."""
    carrito = normalizar_carrito(session.get(CLAVE_CARRITO))
    carrito.pop(int(producto_id), None)
    guardar_carrito(session, carrito)


def construir_lineas(crudo: Mapping | None) -> tuple[list[LineaCarrito], Decimal]:
    """Resuelve el carrito contra la base y devuelve líneas y total.

    Los productos que dejaron de estar publicados se descartan en silencio para
    que el resumen del carrito no muestre artículos que ya no se venden.
    """
    carrito = normalizar_carrito(crudo)
    if not carrito:
        return [], Decimal("0.00")

    productos = {
        p.pk: p
        for p in Producto.objects.filter(
            pk__in=carrito.keys(),
            publicado_web=True,
            activo=True,
        ).select_related("categoria", "marca")
    }

    lineas = [
        LineaCarrito(producto=productos[pid], cantidad=cantidad)
        for pid, cantidad in carrito.items()
        if pid in productos
    ]
    total = sum((linea.subtotal for linea in lineas), Decimal("0.00"))
    return lineas, total


# ---------------------------------------------------------------------------
# Checkout: cabecera del pedido y reservas temporales
# ---------------------------------------------------------------------------
def _validar_direccion_envio(direccion_envio: str | None) -> str:
    """Normaliza y valida la dirección declarada por el cliente."""
    direccion = (direccion_envio or "").strip()
    if not direccion:
        raise PedidoInvalido(
            "La dirección de envío es obligatoria para confirmar el pedido.",
            code="direccion_requerida",
        )
    return direccion


def _siguiente_numero_pedido() -> str:
    """Genera el siguiente correlativo de pedido bajo bloqueo de fila.

    Debe invocarse dentro de la transacción del checkout. El `get_or_create`
    asegura la fila de secuencia y la segunda consulta con `select_for_update()`
    serializa a los clientes que confirman al mismo tiempo.
    """
    secuencia, _ = SecuenciaPedido.objects.get_or_create(
        tipo_documento=_TIPO_DOCUMENTO_PEDIDO
    )
    secuencia = SecuenciaPedido.objects.select_for_update().get(pk=secuencia.pk)
    secuencia.ultimo_numero += 1
    secuencia.save(update_fields=["ultimo_numero"])
    return f"PED-{secuencia.ultimo_numero:06d}"


def confirmar_compra(
    crudo: Mapping | None,
    *,
    cliente_id: int,
    direccion_envio: str,
    ttl_minutos: int | None = None,
) -> Pedido:
    """Crea la cabecera del pedido y sus reservas temporales de stock.

    Se ejecuta dentro de una única transacción: si un producto se agota en el
    instante concurrente en que se confirma el pedido, la excepción
    `StockInsuficienteError` revierte **también la cabecera** y todas las
    reservas creadas. No queda un pedido vacío ni stock retenido a medias.

    Args:
        crudo: Carrito tal como está en la sesión.
        cliente_id: Usuario autenticado que genera el pedido.
        direccion_envio: Dirección declarada para la entrega.
        ttl_minutos: Vigencia de cada reserva; por defecto `RESERVA_TTL_MINUTOS`.

    Returns:
        El `Pedido` creado, en estado `PENDIENTE`, con sus reservas vinculadas.

    Raises:
        CarritoVacio: No hay líneas válidas que reservar.
        PedidoInvalido: La dirección de envío está vacía.
        ProductoNoDisponible: Algún producto dejó de estar publicado o activo.
        StockInsuficienteError: Algún producto se quedó sin unidades libres.
        ReservaInvalida: El cliente no existe o los datos son inválidos.
    """
    with transaction.atomic():
        # Se bloquea el producto dentro de cada llamada al servicio de
        # inventario; el bloqueo anidado conserva el orden Producto → Reserva.
        carrito = normalizar_carrito(crudo)
        if not carrito:
            raise CarritoVacio()

        direccion = _validar_direccion_envio(direccion_envio)

        # La tienda solo puede vender productos publicados y activos, aunque la
        # sesión conserve una línea de un producto retirado del catálogo.
        publicados = set(
            Producto.objects.filter(
                pk__in=carrito.keys(),
                publicado_web=True,
                activo=True,
            ).values_list("pk", flat=True)
        )
        faltantes = set(carrito) - publicados
        if faltantes:
            raise ProductoNoDisponible(min(faltantes))

        pedido = Pedido.objects.create(
            numero=_siguiente_numero_pedido(),
            cliente_id=cliente_id,
            direccion_envio=direccion,
            estado=EstadoPedido.PENDIENTE,
        )

        # Orden ascendente de producto para que dos checkouts concurrentes
        # adquieran los bloqueos en el mismo orden y no se produzcan deadlocks.
        for producto_id in sorted(carrito):
            reserva = crear_reserva_temporal(
                producto_id,
                carrito[producto_id],
                cliente_id,
                ttl_minutos=ttl_minutos,
            )
            reserva.pedido = pedido
            reserva.save(update_fields=["pedido", "actualizado_en"])

    return pedido
