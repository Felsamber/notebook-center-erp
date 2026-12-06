"""Vistas de la tienda pública (catálogo, carrito y checkout).

Las vistas no contienen reglas de negocio: validan la entrada, delegan en
`comercio_electronico.services` y renderizan. La creación de reservas de stock
ocurre exclusivamente en `inventario.services.crear_reserva_temporal`, invocado
por `services.confirmar_compra` dentro de una transacción.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST

from inventario.exceptions import (
    ProductoNoEncontrado,
    ReservaInvalida,
    StockInsuficienteError,
)

from . import services
from .exceptions import CarritoVacio, PedidoInvalido, ProductoNoDisponible
from .models import Pedido

# Clave de sesión con los identificadores de las reservas recién creadas.
CLAVE_ULTIMO_PEDIDO = "tienda_ultimo_pedido"
# Clave de sesión que conserva la dirección escrita por el cliente.
CLAVE_DIRECCION_ENVIO = "tienda_direccion_envio"


def _redireccion_segura(request: HttpRequest, destino: str | None, por_defecto: str) -> HttpResponse:
    """Redirige solo a destinos locales, evitando redirecciones abiertas."""
    if destino and url_has_allowed_host_and_scheme(
        destino,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(destino)
    return redirect(por_defecto)


def _cantidad_desde_post(request: HttpRequest, por_defecto: int = 1) -> int:
    """Lee y valida una cantidad entera positiva del formulario."""
    try:
        cantidad = int(request.POST.get("cantidad", por_defecto))
    except (TypeError, ValueError):
        return por_defecto
    return cantidad if cantidad > 0 else por_defecto


# ---------------------------------------------------------------------------
# Catálogo público
# ---------------------------------------------------------------------------
@require_GET
def catalogo(request: HttpRequest) -> HttpResponse:
    """Muestra solo los productos publicados y activos del catálogo único."""
    busqueda = request.GET.get("q", "")
    categoria_cruda = request.GET.get("categoria", "")
    categoria_id: int | None = None
    if categoria_cruda.isdigit():
        categoria_id = int(categoria_cruda)

    productos = services.productos_publicados(
        busqueda=busqueda,
        categoria_id=categoria_id,
    )
    contexto = {
        "productos": productos,
        "categorias": services.categorias_publicadas(),
        "busqueda": busqueda,
        "categoria_id": categoria_id,
    }
    return render(request, "tienda/catalogo.html", contexto)


@require_GET
def detalle_producto(request: HttpRequest, producto_id: int) -> HttpResponse:
    """Ficha pública de un producto publicado."""
    producto = get_object_or_404(services.productos_publicados(), pk=producto_id)
    return render(request, "tienda/detalle.html", {"producto": producto})


# ---------------------------------------------------------------------------
# Carrito de sesión
# ---------------------------------------------------------------------------
@require_GET
def ver_carrito(request: HttpRequest) -> HttpResponse:
    """Resumen del carrito con totales y disponibilidad actual."""
    lineas, total = services.construir_lineas(request.session.get(services.CLAVE_CARRITO))
    return render(
        request,
        "tienda/carrito.html",
        {
            "lineas": lineas,
            "total": total,
            "ttl_minutos": _ttl_minutos(),
        },
    )


@require_POST
def agregar_al_carrito(request: HttpRequest, producto_id: int) -> HttpResponse:
    """Agrega unidades de un producto publicado al carrito de la sesión."""
    cantidad = _cantidad_desde_post(request)
    try:
        services.agregar_producto(request.session, producto_id, cantidad)
    except ProductoNoDisponible as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request,
            f"Se agregaron {cantidad} unidad(es) al carrito.",
        )
    return _redireccion_segura(
        request,
        request.POST.get("siguiente"),
        "tienda:carrito",
    )


@require_POST
def actualizar_carrito(request: HttpRequest) -> HttpResponse:
    """Actualiza o elimina una línea del carrito."""
    try:
        producto_id = int(request.POST.get("producto_id", ""))
    except (TypeError, ValueError):
        messages.error(request, "La línea del carrito no es válida.")
        return redirect("tienda:carrito")

    cantidad = _cantidad_desde_post(request, por_defecto=0)
    try:
        services.actualizar_cantidad(request.session, producto_id, cantidad)
    except ProductoNoDisponible as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("tienda:carrito")


@require_POST
def eliminar_del_carrito(request: HttpRequest, producto_id: int) -> HttpResponse:
    """Quita un producto del carrito."""
    services.eliminar_producto(request.session, producto_id)
    messages.info(request, "Producto eliminado del carrito.")
    return redirect("tienda:carrito")


# ---------------------------------------------------------------------------
# Checkout
# ---------------------------------------------------------------------------
def _ttl_minutos() -> int:
    """TTL configurado para las reservas generadas desde la tienda."""
    return int(getattr(settings, "RESERVA_TTL_MINUTOS", 30))


@login_required
@require_GET
def checkout(request: HttpRequest) -> HttpResponse:
    """Resumen previo a confirmar la intención de compra."""
    lineas, total = services.construir_lineas(request.session.get(services.CLAVE_CARRITO))
    if not lineas:
        messages.info(request, "El carrito está vacío.")
        return redirect("tienda:catalogo")
    return render(
        request,
        "tienda/checkout.html",
        {
            "lineas": lineas,
            "total": total,
            "ttl_minutos": _ttl_minutos(),
            "direccion_envio": request.session.get(CLAVE_DIRECCION_ENVIO, ""),
        },
    )


@login_required
@require_POST
def confirmar_checkout(request: HttpRequest) -> HttpResponse:
    """Crea la cabecera del pedido y sus reservas de forma atómica.

    Si un producto se agota en el instante concurrente de la confirmación, la
    excepción `StockInsuficienteError` revierte la cabecera y todas las reservas
    del carrito, y se informa al cliente sin dejar stock retenido a medias.
    """
    direccion_envio = request.POST.get("direccion_envio", "")
    try:
        pedido = services.confirmar_compra(
            request.session.get(services.CLAVE_CARRITO),
            cliente_id=request.user.pk,
            direccion_envio=direccion_envio,
            ttl_minutos=_ttl_minutos(),
        )
    except PedidoInvalido as exc:
        messages.error(request, " ".join(exc.messages))
        request.session[CLAVE_DIRECCION_ENVIO] = direccion_envio.strip()
        return redirect("tienda:checkout")
    except CarritoVacio as exc:
        messages.info(request, " ".join(exc.messages))
        return redirect("tienda:catalogo")
    except StockInsuficienteError as exc:
        # Mensaje claro para el frontend: el servicio indica producto, pedido y
        # unidades realmente disponibles en ese instante.
        messages.error(request, " ".join(exc.messages))
        return redirect("tienda:carrito")
    except (ProductoNoEncontrado, ProductoNoDisponible):
        messages.error(
            request,
            "Uno de los productos ya no está disponible en la tienda. "
            "Revise el carrito e intente nuevamente.",
        )
        return redirect("tienda:carrito")
    except ReservaInvalida as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("tienda:carrito")

    # El pedido ya retiene stock: se vacía el carrito y se conserva el detalle
    # para la pantalla de confirmación.
    request.session[CLAVE_ULTIMO_PEDIDO] = pedido.pk
    request.session[CLAVE_DIRECCION_ENVIO] = direccion_envio.strip()
    services.guardar_carrito(request.session, {})
    return redirect("tienda:pedido_confirmado")


@login_required
@require_GET
def pedido_confirmado(request: HttpRequest) -> HttpResponse:
    """Pantalla de confirmación con la cabecera y sus reservas."""
    pedido_id = request.session.pop(CLAVE_ULTIMO_PEDIDO, None)
    if not pedido_id:
        messages.info(request, "No hay un pedido reciente para mostrar.")
        return redirect("tienda:catalogo")

    pedido = (
        Pedido.objects.filter(pk=pedido_id, cliente=request.user)
        .prefetch_related("reservas__producto")
        .first()
    )
    if pedido is None:
        messages.info(request, "No hay un pedido reciente para mostrar.")
        return redirect("tienda:catalogo")

    return render(
        request,
        "tienda/pedido_confirmado.html",
        {"pedido": pedido, "ttl_minutos": _ttl_minutos()},
    )
