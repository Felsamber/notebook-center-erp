"""Capa de servicios del módulo de Compras y Proveedores.

Este módulo es el **único punto autorizado** para mover una orden de compra a
``SOLICITADA`` (aprobación formal) y a ``RECIBIDA`` (ingreso al almacén). Las
vistas y formularios (aún no implementados) solo validan la entrada, invocan el
servicio correspondiente y muestran el resultado.

Regla arquitectónica (AGENTS.md)
--------------------------------
Compras **no** escribe existencias ni crea ítems serializados por su cuenta.
Por cada línea de la orden invoca a
`inventario.services.registrar_ingreso_compra()`, que es el único servicio
autorizado para mutar el stock físico, registrar el kardex y crear las
unidades serializadas. Así se mantiene una sola fuente de verdad.

Aprobación formal y bitácora
----------------------------
`solicitar_orden_compra()` valida el borrador, bloquea la orden con
`select_for_update()`, congela sus datos comerciales y registra un asiento en
`core.BitacoraAuditoria` con la marca de tiempo exacta del servidor, el usuario
responsable y la IP del operador. A partir de ese momento la orden solo admite
las transiciones controladas del flujo y ya no puede editarse ni eliminarse.

Atomicidad y concurrencia
-------------------------
1. `transaction.atomic()` envuelve la aprobación y la recepción: si una línea
   falla, se revierten el estado, el stock, el kardex, las series y la bitácora.
2. La orden se bloquea con `select_for_update()` para que dos operaciones
   simultáneas sobre la misma orden no dupliquen el ingreso ni la aprobación.
3. Los detalles se bloquean y procesan ordenados por `producto_id`, de modo
   que todas las transacciones adquieren los bloqueos de producto en el mismo
   orden y no se producen interbloqueos.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import AccionAuditoria, BitacoraAuditoria
from inventario.models import Almacen
from inventario.services import registrar_ingreso_compra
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
from .models import DetalleOrdenCompra, EstadoOrden, OrdenCompra

logger = logging.getLogger(__name__)

__all__ = ["registrar_recepcion_orden", "solicitar_orden_compra"]

#: Estados desde los que se admite registrar la recepción. La aprobación formal
#: es obligatoria: una orden en BORRADOR todavía no es un compromiso con el
#: proveedor y no puede ingresar mercadería.
_ESTADOS_RECIBIBLES: Final[frozenset[str]] = frozenset({EstadoOrden.SOLICITADA})

#: Roles con potestad para aprobar una orden de compra. Los superusuarios
#: siempre pueden hacerlo, independientemente de su rol operativo.
_ROLES_AUTORIZADORES: Final[frozenset[str]] = frozenset(
    {Usuario.Rol.ADMINISTRADOR, Usuario.Rol.GERENTE}
)

#: Precisión monetaria usada en los importes de la bitácora.
_CENTAVOS: Final[Decimal] = Decimal("0.01")


def _normalizar_ip(ip_address: str | None) -> str | None:
    """Valida y normaliza la IP del operador antes de guardarla.

    Se acepta `None` o una cadena vacía porque la firma del servicio los admite,
    pero cualquier texto que no sea una IPv4/IPv6 válida se rechaza en lugar de
    dejar que PostgreSQL falle al insertar en la bitácora.
    """
    if ip_address is None:
        return None
    texto = str(ip_address).strip()
    if not texto:
        return None
    try:
        return str(ipaddress.ip_address(texto))
    except ValueError as exc:
        raise SolicitudInvalida(
            f"La dirección IP «{texto}» no es válida.",
            code="ip_invalida",
        ) from exc


def _validar_usuario_autorizador(usuario: Usuario | None) -> Usuario:
    """Comprueba que el usuario exista, esté activo y tenga rol autorizador."""
    if usuario is None or not getattr(usuario, "pk", None):
        raise SolicitudInvalida(
            "La solicitud requiere un usuario autenticado.",
            code="usuario_requerido",
        )
    if not getattr(usuario, "is_authenticated", False):
        raise UsuarioNoAutorizado(
            "El usuario no está autenticado y no puede autorizar compras.",
            code="usuario_no_autenticado",
        )
    if not getattr(usuario, "is_active", True):
        raise UsuarioNoAutorizado(
            "El usuario está inactivo y no puede autorizar compras.",
            code="usuario_inactivo",
        )
    if not getattr(usuario, "is_superuser", False):
        rol = getattr(usuario, "rol", None)
        if rol not in _ROLES_AUTORIZADORES:
            display = (
                usuario.get_rol_display()
                if hasattr(usuario, "get_rol_display")
                else rol
            )
            raise UsuarioNoAutorizado(
                f"El rol «{display}» no está autorizado para aprobar órdenes de "
                "compra. Solo Gerencia y Administración pueden hacerlo.",
                code="rol_no_autorizado",
            )
    return usuario


def _cargar_detalles_bloqueados(
    orden: OrdenCompra,
) -> list[DetalleOrdenCompra]:
    """Bloquea las líneas de la orden para validarlas y congelarlas.

    El bloqueo se toma en orden de `producto_id` para respetar el orden global
    de bloqueo del inventario y evitar interbloqueos con otras transacciones.
    """
    return list(
        DetalleOrdenCompra.objects.select_for_update(of=("self",))
        .filter(orden_compra=orden)
        .select_related("producto")
        .order_by("producto_id", "pk")
    )


def _validar_detalles_para_solicitud(
    orden: OrdenCompra,
    detalles: Sequence[DetalleOrdenCompra],
) -> None:
    """Valida que la orden tenga líneas comercialmente utilizables.

    Un borrador puede contener precios provisionales en cero, pero no puede
    enviarse formalmente al proveedor con cantidades, precios o productos
    inválidos. La validación se hace en el servicio (no solo en el modelo)
    porque la acción de aprobar es la que crea el compromiso comercial.
    """
    if not detalles:
        raise OrdenSinDetalles(orden, "solicitarla")

    for detalle in detalles:
        if detalle.cantidad_pedida < 1:
            raise DetalleOrdenInvalido(
                orden,
                detalle,
                "la cantidad pedida debe ser al menos 1",
            )
        if detalle.cantidad_recibida != 0:
            raise DetalleOrdenInvalido(
                orden,
                detalle,
                "un borrador no puede tener unidades ya recibidas",
            )
        if detalle.precio_compra <= Decimal("0.00"):
            raise DetalleOrdenInvalido(
                orden,
                detalle,
                "el precio de compra debe ser mayor que cero",
            )
        if not detalle.producto.activo:
            raise DetalleOrdenInvalido(
                orden,
                detalle,
                "el producto está inactivo",
            )


def solicitar_orden_compra(
    orden_id: int,
    usuario_autorizador: Usuario,
    ip_address: str | None = None,
) -> OrdenCompra:
    """Aprueba formalmente una orden de compra y la pasa a ``SOLICITADA``.

    La operación es el acto administrativo que convierte un borrador en un
    compromiso con el proveedor. Valida el estado, el proveedor y cada línea,
    congela la orden y deja un asiento impecable en la bitácora de auditoría.

    Args:
        orden_id: Orden de compra en estado ``BORRADOR``.
        usuario_autorizador: Usuario con rol de Gerencia o Administración (los
            superusuarios también están habilitados).
        ip_address: IP del operador. Se valida y normaliza antes de guardarse.

    Returns:
        La orden en estado ``SOLICITADA``.

    Raises:
        OrdenCompraNoEncontrada: La orden no existe.
        OrdenNoSolicitable: La orden no está en borrador o su proveedor está
            inactivo.
        OrdenSinDetalles: La orden no tiene líneas.
        DetalleOrdenInvalido: Alguna línea tiene cantidad, precio o producto
            inválidos, o ya registra unidades recibidas.
        SolicitudInvalida: Usuario o IP de entrada inválidos.
        UsuarioNoAutorizado: El usuario no puede aprobar compras.
    """
    usuario = _validar_usuario_autorizador(usuario_autorizador)
    ip_normalizada = _normalizar_ip(ip_address)

    with transaction.atomic():
        try:
            orden = (
                OrdenCompra.objects.select_for_update()
                .select_related("proveedor")
                .get(pk=orden_id)
            )
        except OrdenCompra.DoesNotExist as exc:
            raise OrdenCompraNoEncontrada(orden_id) from exc

        if orden.estado != EstadoOrden.BORRADOR:
            raise OrdenNoSolicitable(
                orden,
                "solo una orden en borrador puede aprobarse formalmente",
            )

        if not orden.proveedor.activo:
            raise OrdenNoSolicitable(
                orden,
                f"el proveedor «{orden.proveedor.nombre}» está inactivo",
            )

        detalles = _cargar_detalles_bloqueados(orden)
        _validar_detalles_para_solicitud(orden, detalles)

        total_estimado = sum(
            (
                detalle.precio_compra * detalle.cantidad_pedida
                for detalle in detalles
            ),
            start=Decimal("0.00"),
        ).quantize(_CENTAVOS, rounding=ROUND_HALF_UP)

        # El guard de `OrdenCompra.save()` valida la transición BORRADOR →
        # SOLICITADA y congela el proveedor, el responsable y la observación.
        orden.estado = EstadoOrden.SOLICITADA
        orden.save(update_fields=["estado", "actualizado_en"])

        BitacoraAuditoria.objects.create(
            usuario=usuario,
            ip_address=ip_normalizada,
            modulo="compras",
            accion=AccionAuditoria.SOLICITAR,
            entidad=OrdenCompra.__name__,
            entidad_id=str(orden.pk),
            estado_anterior=EstadoOrden.BORRADOR,
            estado_nuevo=EstadoOrden.SOLICITADA,
            descripcion=(
                f"Orden de compra OC-{orden.pk} aprobada formalmente y solicitada "
                f"al proveedor «{orden.proveedor.nombre}» "
                f"(NIT {orden.proveedor.nit})."
            ),
            detalle={
                "proveedor": {
                    "id": orden.proveedor_id,
                    "nombre": orden.proveedor.nombre,
                    "nit": orden.proveedor.nit,
                },
                "usuario_autorizador": {
                    "id": usuario.pk,
                    "username": usuario.get_username(),
                    "rol": str(usuario.rol),
                    "superusuario": bool(
                        getattr(usuario, "is_superuser", False)
                    ),
                },
                "lineas": [
                    {
                        "detalle_id": detalle.pk,
                        "producto_id": detalle.producto_id,
                        "sku": detalle.producto.sku,
                        "cantidad_pedida": detalle.cantidad_pedida,
                        "precio_compra": str(detalle.precio_compra),
                        "subtotal": str(
                            (
                                detalle.precio_compra * detalle.cantidad_pedida
                            ).quantize(_CENTAVOS, rounding=ROUND_HALF_UP)
                        ),
                    }
                    for detalle in detalles
                ],
                "total_estimado": str(total_estimado),
            },
        )

    logger.info(
        "Orden #%s solicitada por usuario=%s (%s) desde IP=%s; total estimado=%s",
        orden.pk,
        usuario.pk,
        usuario.get_username(),
        ip_normalizada,
        total_estimado,
    )
    return orden


def _normalizar_series_por_producto(
    series_por_producto: Mapping[int | str, Sequence[str]] | None,
) -> dict[int, list[str]]:
    """Normaliza el mapa de series a ``{producto_id: [series...]}``.

    Se aceptan claves enteras o numéricas en texto porque los formularios HTML
    suelen enviar los identificadores como cadenas. Las claves que no sean
    identificadores de producto se rechazan para evitar recepciones silenciosas
    sobre el producto equivocado.
    """
    if series_por_producto is None:
        return {}
    if not isinstance(series_por_producto, Mapping):
        raise SeriesPorProductoInvalidas(
            "«series_por_producto» debe ser un diccionario "
            "{producto_id: [números de serie]}."
        )

    normalizado: dict[int, list[str]] = {}
    for clave, series in series_por_producto.items():
        if isinstance(clave, bool):
            raise SeriesPorProductoInvalidas(
                f"La clave «{clave}» no es un identificador de producto válido."
            )
        try:
            producto_id = int(clave)
        except (TypeError, ValueError) as exc:
            raise SeriesPorProductoInvalidas(
                f"La clave «{clave}» no es un identificador de producto válido."
            ) from exc
        if producto_id <= 0:
            raise SeriesPorProductoInvalidas(
                f"El identificador de producto «{producto_id}» no es válido."
            )
        if series is None:
            continue
        if isinstance(series, (str, bytes)):
            raise SeriesPorProductoInvalidas(
                f"Las series del producto {producto_id} deben enviarse como una "
                "lista, no como una cadena."
            )
        try:
            limpias = [str(serie).strip() for serie in series]
        except TypeError as exc:
            raise SeriesPorProductoInvalidas(
                f"Las series del producto {producto_id} no son iterables."
            ) from exc
        normalizado[producto_id] = limpias
    return normalizado


def _series_de_producto(
    series_normalizadas: Mapping[int, Sequence[str]],
    producto_id: int,
) -> list[str] | None:
    """Devuelve la lista de series de un producto o ``None`` si no se envió."""
    series = series_normalizadas.get(producto_id)
    return list(series) if series is not None else None


def registrar_recepcion_orden(
    orden_id: int,
    almacen_id: int,
    usuario_operador: Usuario,
    series_por_producto: Mapping[int | str, Sequence[str]] | None = None,
) -> OrdenCompra:
    """Recibe la mercadería de una orden aprobada y actualiza el inventario.

    Solo admite órdenes en estado ``SOLICITADA``: la aprobación formal previa es
    obligatoria. Para cada detalle pendiente invoca
    `inventario.services.registrar_ingreso_compra()`, que incrementa el stock,
    registra el asiento inmutable del kardex y crea las unidades serializadas.
    Al finalizar, la orden pasa a ``RECIBIDA`` con su marca de tiempo.

    La operación es **idempotente**: si la orden ya estaba recibida, no vuelve
    a ingresar stock y devuelve la orden tal como está.

    Args:
        orden_id: Orden de compra a recibir.
        almacen_id: Almacén de destino de la mercadería.
        usuario_operador: Usuario de almacén que registra la recepción.
        series_por_producto: Mapa ``{producto_id: [números de serie]}``. Es
            obligatorio para productos serializados y debe tener exactamente
            una serie por unidad pendiente. Para productos no serializados se
            omite o se envía una lista vacía.

    Returns:
        La orden en estado ``RECIBIDA``.

    Raises:
        OrdenCompraNoEncontrada: La orden no existe.
        OrdenNoRecepcionable: La orden está en borrador, cancelada o en un
            estado no válido.
        OrdenSinDetalles: La orden no tiene líneas.
        RecepcionInvalida: Usuario, almacén o consistencia de la orden inválidos.
        SeriesInvalidas: Series faltantes, sobrantes o duplicadas (inventario).
        StockInsuficienteError: No aplica en entradas, pero se propaga cualquier
            error del servicio de inventario y se revierte toda la recepción.
    """
    if not getattr(usuario_operador, "pk", None):
        raise RecepcionInvalida(
            "La recepción requiere un usuario operador autenticado."
        )

    series_normalizadas = _normalizar_series_por_producto(series_por_producto)

    with transaction.atomic():
        try:
            orden = (
                OrdenCompra.objects.select_for_update()
                .select_related("proveedor")
                .get(pk=orden_id)
            )
        except OrdenCompra.DoesNotExist as exc:
            raise OrdenCompraNoEncontrada(orden_id) from exc

        # Idempotencia: una orden ya recibida no vuelve a ingresar mercadería.
        if orden.estado == EstadoOrden.RECIBIDA:
            if orden.detalles.filter(
                cantidad_recibida__lt=F("cantidad_pedida")
            ).exists():
                raise RecepcionInvalida(
                    f"La orden #{orden.pk} está marcada como RECIBIDA pero tiene "
                    "detalles con cantidades pendientes. Revise la consistencia "
                    "del documento antes de continuar."
                )
            logger.info(
                "Orden #%s ya estaba recibida; no se modifica el inventario.",
                orden.pk,
            )
            return orden

        if orden.estado == EstadoOrden.CANCELADA:
            raise OrdenNoRecepcionable(orden, "la orden fue cancelada")

        if orden.estado not in _ESTADOS_RECIBIBLES:
            raise OrdenNoRecepcionable(
                orden,
                "solo se reciben órdenes aprobadas formalmente (SOLICITADA)",
            )

        try:
            almacen = Almacen.objects.get(pk=almacen_id)
        except Almacen.DoesNotExist as exc:
            raise RecepcionInvalida(
                f"No existe el almacén con identificador {almacen_id}."
            ) from exc

        # Se bloquean las líneas y se ordenan por producto para respetar el
        # orden global de bloqueo del inventario (Producto → Reserva).
        detalles = list(
            DetalleOrdenCompra.objects.select_for_update(of=("self",))
            .filter(orden_compra=orden)
            .select_related("producto")
            .order_by("producto_id", "pk")
        )
        if not detalles:
            raise OrdenSinDetalles(orden)

        productos_de_la_orden = {detalle.producto_id for detalle in detalles}
        sobrantes = set(series_normalizadas) - productos_de_la_orden
        if sobrantes:
            raise SeriesPorProductoInvalidas(
                "Se enviaron series para productos que no pertenecen a la orden: "
                + ", ".join(str(producto_id) for producto_id in sorted(sobrantes))
            )

        unidades_recibidas = 0
        lineas_procesadas = 0

        for detalle in detalles:
            pendiente = detalle.cantidad_pedida - detalle.cantidad_recibida
            if pendiente <= 0:
                continue

            registrar_ingreso_compra(
                producto_id=detalle.producto_id,
                almacen_id=almacen.pk,
                cantidad=pendiente,
                usuario=usuario_operador,
                referencia=f"OC-{orden.pk}",
                lista_series=_series_de_producto(
                    series_normalizadas,
                    detalle.producto_id,
                ),
                costo_unitario=detalle.precio_compra,
                observacion=f"Recepción de la orden de compra #{orden.pk}",
            )

            detalle.cantidad_recibida += pendiente
            detalle.save(
                update_fields=["cantidad_recibida", "actualizado_en"]
            )
            unidades_recibidas += pendiente
            lineas_procesadas += 1

        orden.estado = EstadoOrden.RECIBIDA
        orden.recibida_en = timezone.now()
        orden.save(update_fields=["estado", "recibida_en", "actualizado_en"])

    logger.info(
        "Orden #%s recibida: proveedor=%s almacen=%s lineas=%d unidades=%d usuario=%s",
        orden.pk,
        orden.proveedor.nombre,
        almacen.codigo,
        lineas_procesadas,
        unidades_recibidas,
        getattr(usuario_operador, "pk", None),
    )
    return orden
