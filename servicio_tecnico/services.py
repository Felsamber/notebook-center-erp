"""Capa de servicios del módulo de Servicio Técnico y Garantías.

Este módulo es el **único punto autorizado** para abrir una orden de servicio,
asociar una garantía vigente, cambiar el estado del equipo serializado y
descontar repuestos del inventario general. Las vistas y formularios (aún no
implementados) solo validan la entrada, invocan el servicio correspondiente y
muestran el resultado.

Reglas de negocio (AGENTS.md)
-----------------------------
1. **Trazabilidad unitaria.** La orden se vincula al `ItemSerializado` concreto
   y a la `Factura` que consolidó la venta. No se abre servicio a un equipo que
   no fue vendido al cliente solicitante.
2. **Garantía calculada, no supuesta.** El servicio busca la garantía activa de
   esa venta y solo la asocia si la fecha actual cae dentro de la cobertura. Si
   la garantía activa ya venció, la marca como `VENCIDA` y abre la orden sin
   cobertura.
3. **Estado del equipo.** Al abrir la orden, el ítem pasa a `EN_SERVICIO`. El
   bloqueo `select_for_update()` impide que dos recepciones simultáneas abran
   dos órdenes sobre la misma unidad.
4. **Repuestos sin duplicar la verdad.** El consumo de repuestos invoca
   `inventario.services.registrar_salida()`, que es el único autorizado para
   mutar el stock y registrar el kardex. Servicio técnico no escribe existencias
   por su cuenta.
5. **Bitácora obligatoria.** Cada apertura y cada consumo dejan un asiento
   append-only en `core.BitacoraAuditoria` con usuario, fecha/hora del servidor
   e IP del operador.

Atomicidad y concurrencia
-------------------------
`transaction.atomic()` envuelve cada operación. La orden de servicio se bloquea
antes de agregar consumos y el producto se bloquea dentro de
`registrar_salida()`. El orden global de bloqueo es **OrdenServicio → Producto**,
que no se cruza con el orden **Producto → Reserva** del módulo de inventario.
"""

from __future__ import annotations

import logging
from typing import Final

from django.db import transaction
from django.utils import timezone

from core.models import AccionAuditoria, BitacoraAuditoria
from core.utils import normalizar_ip
from facturacion.models import Factura
from inventario.models import ItemSerializado, MovimientoInventario, Producto
from inventario.services import registrar_salida
from usuarios.models import Usuario

from .exceptions import (
    ClienteInvalido,
    ClienteNoEncontrado,
    ConsumoInvalido,
    DatosOrdenInvalidos,
    EquipoDadoDeBaja,
    EquipoNoEncontrado,
    EquipoNoPerteneceAlCliente,
    EquipoNoVendido,
    EquipoYaEnServicio,
    OrdenNoListaParaEntrega,
    OrdenServicioCerrada,
    OrdenServicioNoEncontrada,
    TecnicoNoAutorizado,
)
from .models import (
    ConsumoRepuesto,
    EstadoGarantia,
    EstadoOrdenServicio,
    Garantia,
    OrdenServicio,
    SecuenciaOrdenServicio,
)

logger = logging.getLogger(__name__)

__all__ = [
    "abrir_orden_servicio",
    "entregar_equipo_reparado",
    "registrar_consumo_repuesto",
]

#: Roles habilitados para operar en el laboratorio. Los superusuarios siempre
#: están habilitados, con independencia de su rol operativo.
_ROLES_TECNICOS: Final[frozenset[str]] = frozenset(
    {
        Usuario.Rol.LABORATORIO,
        Usuario.Rol.ADMINISTRADOR,
        Usuario.Rol.GERENTE,
    }
)

#: Roles que pueden operar cualquier orden, no solo las que tienen asignadas.
_ROLES_SUPERVISION: Final[frozenset[str]] = frozenset(
    {Usuario.Rol.ADMINISTRADOR, Usuario.Rol.GERENTE}
)

#: Tipo de documento del correlativo de órdenes de servicio.
_TIPO_DOCUMENTO_ORDEN: Final[str] = "ORDEN_SERVICIO"


# ---------------------------------------------------------------------------
# Utilidades internas (siempre se invocan dentro del bloque atómico)
# ---------------------------------------------------------------------------
def _normalizar_ip_operador(ip_address: str | None) -> str | None:
    """Valida la IP del operador y la traduce a un error de dominio."""
    try:
        return normalizar_ip(ip_address)
    except ValueError as exc:
        raise DatosOrdenInvalidos(
            f"La dirección IP «{ip_address}» no es válida.",
            code="ip_invalida",
        ) from exc


def _validar_tecnico(usuario: Usuario | None) -> Usuario:
    """Comprueba que el usuario exista, esté activo y tenga rol de taller."""
    if usuario is None or not getattr(usuario, "pk", None):
        raise DatosOrdenInvalidos(
            "La operación requiere un usuario técnico autenticado.",
            code="usuario_requerido",
        )
    if not getattr(usuario, "is_authenticated", False):
        raise TecnicoNoAutorizado(
            "El usuario no está autenticado y no puede operar el taller.",
            code="usuario_no_autenticado",
        )
    if not getattr(usuario, "is_active", True):
        raise TecnicoNoAutorizado(
            "El usuario está inactivo y no puede operar el taller.",
            code="usuario_inactivo",
        )
    if not getattr(usuario, "is_superuser", False):
        rol = getattr(usuario, "rol", None)
        if rol not in _ROLES_TECNICOS:
            display = (
                usuario.get_rol_display()
                if hasattr(usuario, "get_rol_display")
                else rol
            )
            raise TecnicoNoAutorizado(
                f"El rol «{display}» no está autorizado para operar el servicio "
                "técnico. Se requiere Laboratorio, Gerencia o Administración.",
                code="rol_no_autorizado",
            )
    return usuario


def _validar_falla_reportada(falla_reportada: str | None) -> str:
    """Normaliza y valida la descripción de la falla manifestada por el cliente."""
    texto = (falla_reportada or "").strip()
    if not texto:
        raise DatosOrdenInvalidos(
            "La orden de servicio debe registrar la falla reportada por el "
            "cliente.",
            code="falla_requerida",
        )
    return texto


def _validar_cantidad_repuesto(cantidad: int) -> int:
    """Valida que la cantidad consumida sea un entero positivo (no booleano)."""
    if not isinstance(cantidad, int) or isinstance(cantidad, bool) or cantidad <= 0:
        raise ConsumoInvalido(
            "La cantidad de repuesto debe ser un número entero mayor que cero.",
            code="cantidad_invalida",
        )
    return cantidad


def _obtener_cliente(cliente_id: int) -> Usuario:
    """Obtiene el cliente y comprueba que pueda recibir una orden."""
    try:
        cliente = Usuario.objects.get(pk=cliente_id)
    except Usuario.DoesNotExist as exc:
        raise ClienteNoEncontrado(cliente_id) from exc
    if not cliente.is_active:
        raise ClienteInvalido(
            f"El cliente «{cliente.get_username()}» está inactivo y no puede "
            "recibir una orden de servicio.",
            code="cliente_inactivo",
        )
    return cliente


def _validar_equipo_servible(item: ItemSerializado) -> None:
    """Comprueba que el equipo pueda ingresar al taller."""
    if item.estado == ItemSerializado.Estado.EN_SERVICIO:
        raise EquipoYaEnServicio(item)
    if item.estado == ItemSerializado.Estado.BAJA:
        raise EquipoDadoDeBaja(item)
    if item.estado != ItemSerializado.Estado.VENDIDO:
        raise EquipoNoVendido(item)


def _obtener_venta_de_origen(
    item: ItemSerializado,
    cliente: Usuario,
) -> Factura | None:
    """Busca la factura que vendió esta unidad concreta al cliente.

    La factura referencia la reserva confirmada y la reserva conserva las
    unidades serializadas que la componen. Se toma la emisión más reciente para
    cubrir el caso de un equipo devuelto y vuelto a vender.
    """
    return (
        Factura.objects.filter(
            reserva__cliente_id=cliente.pk,
            reserva__items_serializados=item,
        )
        .select_related("reserva")
        .order_by("-fecha_emision", "-pk")
        .first()
    )


def _resolver_garantia(
    item: ItemSerializado,
    venta: Factura,
) -> Garantia | None:
    """Devuelve la garantía vigente de la venta o ``None`` si no hay cobertura.

    Si encuentra una garantía marcada como activa pero cuya fecha de fin ya
    pasó, la actualiza a `VENCIDA` para que la base de datos refleje la realidad
    antes de abrir la orden.
    """
    garantia = (
        Garantia.objects.select_for_update()
        .filter(
            item_serializado=item,
            factura=venta,
            estado=EstadoGarantia.ACTIVA,
        )
        .order_by("-fecha_fin", "-pk")
        .first()
    )
    if garantia is None:
        return None

    hoy = timezone.localdate()
    if garantia.fecha_fin < hoy:
        garantia.estado = EstadoGarantia.VENCIDA
        garantia.save(update_fields=["estado", "actualizado_en"])
        logger.info(
            "Garantía #%s del equipo %s marcada como VENCIDA al abrir la orden.",
            garantia.pk,
            item.numero_serie,
        )
        return None

    if garantia.fecha_inicio > hoy:
        # La cobertura aún no comienza; no se asocia a la orden actual.
        return None

    return garantia


def _siguiente_numero_orden() -> str:
    """Genera el siguiente número correlativo bajo bloqueo de fila.

    El `get_or_create` garantiza la existencia de la fila; la segunda consulta
    con `select_for_update()` es la que serializa a las transacciones
    concurrentes antes de incrementar el contador.
    """
    secuencia, _ = SecuenciaOrdenServicio.objects.get_or_create(
        tipo_documento=_TIPO_DOCUMENTO_ORDEN
    )
    secuencia = SecuenciaOrdenServicio.objects.select_for_update().get(
        pk=secuencia.pk
    )
    secuencia.ultimo_numero += 1
    secuencia.save(update_fields=["ultimo_numero"])
    return f"OS-{secuencia.ultimo_numero:06d}"


def _puede_operar_orden(usuario: Usuario, orden: OrdenServicio) -> bool:
    """Indica si el usuario puede operar la orden indicada.

    El técnico asignado puede hacerlo; Gerencia y Administración pueden operar
    cualquier orden como supervisión.
    """
    if getattr(usuario, "is_superuser", False):
        return True
    if getattr(usuario, "rol", None) in _ROLES_SUPERVISION:
        return True
    return orden.tecnico_id == usuario.pk


# ---------------------------------------------------------------------------
# Servicio principal: apertura de la orden
# ---------------------------------------------------------------------------
def abrir_orden_servicio(
    item_serializado_id: int,
    cliente_id: int,
    usuario_tecnico: Usuario,
    falla_reportada: str,
    ip_address: str | None = None,
) -> OrdenServicio:
    """Abre una orden de servicio para un equipo vendido.

    Verifica la venta de origen, calcula la cobertura de garantía, bloquea el
    equipo, lo pasa a `EN_SERVICIO`, genera el número correlativo y registra el
    asiento de auditoría. Toda la operación es atómica: si falla cualquier paso,
    no queda ni la orden ni el cambio de estado ni la bitácora.

    Args:
        item_serializado_id: Unidad física que ingresa al taller.
        cliente_id: Cliente que solicita el servicio y a quien se le vendió el
            equipo.
        usuario_tecnico: Usuario de laboratorio que recibe el equipo.
        falla_reportada: Descripción del problema manifestado por el cliente.
        ip_address: IP del operador. Se valida y normaliza antes de guardarse.

    Returns:
        La orden de servicio recién creada, con la garantía asociada si estaba
        vigente.

    Raises:
        EquipoNoEncontrado: El ítem serializado no existe.
        ClienteNoEncontrado: El cliente no existe.
        ClienteInvalido: El cliente está inactivo.
        EquipoYaEnServicio: El equipo ya tiene una orden abierta.
        EquipoDadoDeBaja: El equipo fue dado de baja.
        EquipoNoVendido: El equipo no registra una venta consolidada.
        EquipoNoPerteneceAlCliente: La venta no corresponde al cliente.
        TecnicoNoAutorizado: El usuario no tiene rol de taller.
        DatosOrdenInvalidos: La falla o la IP no son válidos.
    """
    usuario = _validar_tecnico(usuario_tecnico)
    falla = _validar_falla_reportada(falla_reportada)
    ip_normalizada = _normalizar_ip_operador(ip_address)

    with transaction.atomic():
        try:
            item = (
                ItemSerializado.objects.select_for_update(of=("self",))
                .select_related("producto", "almacen")
                .get(pk=item_serializado_id)
            )
        except ItemSerializado.DoesNotExist as exc:
            raise EquipoNoEncontrado(item_serializado_id) from exc

        cliente = _obtener_cliente(cliente_id)
        _validar_equipo_servible(item)

        venta = _obtener_venta_de_origen(item, cliente)
        if venta is None:
            raise EquipoNoPerteneceAlCliente(item, cliente.pk)

        # Defensa adicional ante datos inconsistentes: el estado del ítem ya
        # debería reflejar la orden abierta, pero la consulta evita duplicados.
        if (
            OrdenServicio.objects.filter(item_serializado=item)
            .exclude(estado=EstadoOrdenServicio.ENTREGADO)
            .exists()
        ):
            raise EquipoYaEnServicio(item)

        garantia = _resolver_garantia(item, venta)

        item.estado = ItemSerializado.Estado.EN_SERVICIO
        item.save(update_fields=["estado", "actualizado_en"])

        orden = OrdenServicio.objects.create(
            numero=_siguiente_numero_orden(),
            item_serializado=item,
            cliente=cliente,
            tecnico=usuario,
            garantia=garantia,
            estado=EstadoOrdenServicio.RECEPCION,
            falla_reportada=falla,
            fecha_recepcion=timezone.now(),
            ip_address=ip_normalizada,
        )

        BitacoraAuditoria.objects.create(
            usuario=usuario,
            ip_address=ip_normalizada,
            modulo="servicio_tecnico",
            accion=AccionAuditoria.CREAR,
            entidad=OrdenServicio.__name__,
            entidad_id=str(orden.pk),
            estado_anterior=ItemSerializado.Estado.VENDIDO,
            estado_nuevo=EstadoOrdenServicio.RECEPCION,
            descripcion=(
                f"Orden de servicio {orden.numero} abierta para el equipo "
                f"«{item.numero_serie}» del cliente "
                f"«{cliente.get_username()}»."
            ),
            detalle={
                "orden": {
                    "id": orden.pk,
                    "numero": orden.numero,
                },
                "equipo": {
                    "id": item.pk,
                    "numero_serie": item.numero_serie,
                    "producto_id": item.producto_id,
                    "sku": item.producto.sku,
                },
                "cliente": {
                    "id": cliente.pk,
                    "username": cliente.get_username(),
                },
                "tecnico": {
                    "id": usuario.pk,
                    "username": usuario.get_username(),
                    "rol": str(usuario.rol),
                },
                "venta": {
                    "factura_id": venta.pk,
                    "numero": venta.numero,
                    "fecha_emision": venta.fecha_emision.isoformat(),
                },
                "garantia": (
                    {
                        "id": garantia.pk,
                        "fecha_inicio": garantia.fecha_inicio.isoformat(),
                        "fecha_fin": garantia.fecha_fin.isoformat(),
                    }
                    if garantia is not None
                    else None
                ),
                "en_garantia": garantia is not None,
                "falla_reportada": falla,
            },
        )

    logger.info(
        "Orden de servicio %s abierta: equipo=%s cliente=%s tecnico=%s "
        "garantia=%s ip=%s",
        orden.numero,
        item.numero_serie,
        cliente.pk,
        usuario.pk,
        getattr(garantia, "pk", None),
        ip_normalizada,
    )
    return orden


# ---------------------------------------------------------------------------
# Servicio complementario: consumo de repuestos
# ---------------------------------------------------------------------------
def registrar_consumo_repuesto(
    orden_servicio_id: int,
    producto_id: int,
    cantidad: int,
    usuario_tecnico: Usuario,
    ip_address: str | None = None,
) -> ConsumoRepuesto:
    """Descuenta un repuesto del inventario y lo vincula a la orden de servicio.

    El servicio no modifica existencias directamente: invoca
    `inventario.services.registrar_salida()`, que bloquea el producto, valida el
    stock y registra el asiento inmutable del kardex. Luego crea el
    `ConsumoRepuesto` y el asiento de auditoría.

    Args:
        orden_servicio_id: Orden abierta que consume el repuesto.
        producto_id: Producto no serializado a descontar.
        cantidad: Unidades consumidas (entero > 0).
        usuario_tecnico: Técnico asignado o usuario de supervisión.
        ip_address: IP del operador (auditoría).

    Returns:
        El consumo registrado, con su movimiento de inventario asociado.

    Raises:
        OrdenServicioNoEncontrada: La orden no existe.
        OrdenServicioCerrada: La orden ya fue entregada.
        TecnicoNoAutorizado: El usuario no puede operar esa orden.
        ConsumoInvalido: Cantidad, producto o repuesto inválidos, o repuesto ya
            registrado en la orden.
        StockInsuficienteError: El inventario no alcanza para la salida.
        ProductoSerializado: El producto se controla por número de serie.
        ProductoNoEncontrado: El producto no existe en inventario.
    """
    usuario = _validar_tecnico(usuario_tecnico)
    cantidad = _validar_cantidad_repuesto(cantidad)
    ip_normalizada = _normalizar_ip_operador(ip_address)

    with transaction.atomic():
        try:
            orden = (
                OrdenServicio.objects.select_for_update(of=("self",))
                .select_related("item_serializado")
                .get(pk=orden_servicio_id)
            )
        except OrdenServicio.DoesNotExist as exc:
            raise OrdenServicioNoEncontrada(orden_servicio_id) from exc

        if orden.estado == EstadoOrdenServicio.ENTREGADO:
            raise OrdenServicioCerrada(orden)

        if not _puede_operar_orden(usuario, orden):
            raise TecnicoNoAutorizado(
                f"El usuario «{usuario.get_username()}» no es el técnico asignado "
                f"a la orden {orden.numero} y no puede registrar consumos.",
                code="tecnico_no_asignado",
            )

        try:
            producto = Producto.objects.get(pk=producto_id)
        except Producto.DoesNotExist as exc:
            raise ConsumoInvalido(
                f"No existe el producto con identificador {producto_id}.",
                code="producto_no_encontrado",
            ) from exc

        if not producto.activo:
            raise ConsumoInvalido(
                f"El producto «{producto.sku}» está inactivo y no puede "
                "consumirse como repuesto.",
                code="producto_inactivo",
            )
        if producto.es_serializado:
            raise ConsumoInvalido(
                f"El producto «{producto.sku}» se controla por número de serie y "
                "no puede registrarse como repuesto de consumo masivo.",
                code="producto_serializado",
            )

        # La fila de la orden está bloqueada: dos consumos concurrentes del
        # mismo repuesto se serializan y esta comprobación evita duplicados.
        if ConsumoRepuesto.objects.filter(
            orden_servicio=orden,
            producto=producto,
        ).exists():
            raise ConsumoInvalido(
                f"El repuesto «{producto.sku}» ya está registrado en la orden "
                f"{orden.numero}. Ajuste el consumo existente con un movimiento "
                "de inventario complementario.",
                code="consumo_duplicado",
            )

        movimiento = registrar_salida(
            producto_id=producto.pk,
            cantidad=cantidad,
            tipo=MovimientoInventario.Tipo.SALIDA_SERVICIO,
            usuario=usuario,
            ip_address=ip_normalizada,
            referencia=f"OS-{orden.numero}",
            observacion=(
                f"Consumo de repuesto para la orden de servicio {orden.numero} "
                f"(equipo {orden.item_serializado.numero_serie})."
            ),
        )

        consumo = ConsumoRepuesto.objects.create(
            orden_servicio=orden,
            producto=producto,
            cantidad=cantidad,
            costo_unitario=producto.precio_costo,
            movimiento_inventario=movimiento,
            registrado_por=usuario,
            ip_address=ip_normalizada,
        )

        BitacoraAuditoria.objects.create(
            usuario=usuario,
            ip_address=ip_normalizada,
            modulo="servicio_tecnico",
            accion=AccionAuditoria.CREAR,
            entidad=ConsumoRepuesto.__name__,
            entidad_id=str(consumo.pk),
            estado_anterior="",
            estado_nuevo="",
            descripcion=(
                f"Consumo de {cantidad} u. del repuesto «{producto.sku}» en la "
                f"orden de servicio {orden.numero}."
            ),
            detalle={
                "orden": {
                    "id": orden.pk,
                    "numero": orden.numero,
                },
                "repuesto": {
                    "id": producto.pk,
                    "sku": producto.sku,
                    "nombre": producto.nombre,
                },
                "cantidad": cantidad,
                "movimiento_inventario_id": movimiento.pk,
                "stock_anterior": movimiento.stock_anterior,
                "stock_resultante": movimiento.stock_resultante,
            },
        )

    logger.info(
        "Consumo de repuesto #%s registrado: orden=%s producto=%s cantidad=%d "
        "stock=%d→%d usuario=%s ip=%s",
        consumo.pk,
        orden.numero,
        producto.sku,
        cantidad,
        movimiento.stock_anterior,
        movimiento.stock_resultante,
        usuario.pk,
        ip_normalizada,
    )
    return consumo


# ---------------------------------------------------------------------------
# Servicio de cierre: entrega del equipo reparado
# ---------------------------------------------------------------------------
def entregar_equipo_reparado(
    orden_id: int,
    usuario_tecnico: Usuario,
    ip_address: str | None = None,
) -> OrdenServicio:
    """Cierra la orden y devuelve el equipo a su estado comercial `VENDIDO`.

    Solo se entrega una orden que llegó a `LISTO_PARA_ENTREGA`. La operación
    bloquea la orden y el ítem serializado, marca la fecha de entrega, registra
    el asiento inmutable de auditoría y deja el equipo disponible para una
    futura garantía u orden de servicio. Todo ocurre en una única transacción:
    si falla la bitácora, no queda la orden cerrada ni el equipo cambiado.

    Args:
        orden_id: Orden de servicio a cerrar.
        usuario_tecnico: Técnico asignado o usuario de supervisión que entrega.
        ip_address: IP del operador. Se valida y normaliza antes de guardarse.

    Returns:
        La orden actualizada en estado `ENTREGADO`, con su fecha de entrega.

    Raises:
        OrdenServicioNoEncontrada: La orden no existe.
        OrdenServicioCerrada: La orden ya fue entregada.
        OrdenNoListaParaEntrega: La orden aún no está lista para entregar.
        TecnicoNoAutorizado: El usuario no puede operar esa orden.
        DatosOrdenInvalidos: La IP es inválida o el equipo no está en servicio.
    """
    usuario = _validar_tecnico(usuario_tecnico)
    ip_normalizada = _normalizar_ip_operador(ip_address)

    with transaction.atomic():
        try:
            orden = (
                OrdenServicio.objects.select_for_update(of=("self",))
                .select_related("item_serializado")
                .get(pk=orden_id)
            )
        except OrdenServicio.DoesNotExist as exc:
            raise OrdenServicioNoEncontrada(orden_id) from exc

        if orden.estado == EstadoOrdenServicio.ENTREGADO:
            raise OrdenServicioCerrada(orden)
        if orden.estado != EstadoOrdenServicio.LISTO_PARA_ENTREGA:
            raise OrdenNoListaParaEntrega(orden)
        if not _puede_operar_orden(usuario, orden):
            raise TecnicoNoAutorizado(
                f"El usuario «{usuario.get_username()}» no es el técnico asignado "
                f"a la orden {orden.numero} y no puede entregar el equipo.",
                code="tecnico_no_asignado",
            )

        # Bloqueo explícito del equipo: impide que otra operación lo mute entre
        # la validación y el cambio a VENDIDO.
        item = ItemSerializado.objects.select_for_update(of=("self",)).get(
            pk=orden.item_serializado_id
        )
        if item.estado != ItemSerializado.Estado.EN_SERVICIO:
            raise DatosOrdenInvalidos(
                f"El equipo «{item.numero_serie}» está en estado "
                f"«{item.get_estado_display()}» y no puede entregarse como "
                "reparado. Revise la consistencia de la orden.",
                code="equipo_no_en_servicio",
            )

        ahora = timezone.now()
        orden.estado = EstadoOrdenServicio.ENTREGADO
        orden.fecha_entrega = ahora
        orden.save(update_fields=["estado", "fecha_entrega", "actualizado_en"])

        item.estado = ItemSerializado.Estado.VENDIDO
        item.save(update_fields=["estado", "actualizado_en"])

        BitacoraAuditoria.objects.create(
            usuario=usuario,
            ip_address=ip_normalizada,
            modulo="servicio_tecnico",
            accion=AccionAuditoria.ACTUALIZAR,
            entidad=OrdenServicio.__name__,
            entidad_id=str(orden.pk),
            estado_anterior=EstadoOrdenServicio.LISTO_PARA_ENTREGA,
            estado_nuevo=EstadoOrdenServicio.ENTREGADO,
            descripcion=(
                f"Orden de servicio {orden.numero} entregada al cliente "
                f"«{orden.cliente.get_username()}». El equipo "
                f"«{item.numero_serie}» vuelve al estado VENDIDO."
            ),
            detalle={
                "orden": {
                    "id": orden.pk,
                    "numero": orden.numero,
                },
                "equipo": {
                    "id": item.pk,
                    "numero_serie": item.numero_serie,
                    "producto_id": item.producto_id,
                },
                "cliente": {
                    "id": orden.cliente_id,
                    "username": orden.cliente.get_username(),
                },
                "tecnico": {
                    "id": usuario.pk,
                    "username": usuario.get_username(),
                    "rol": str(usuario.rol),
                },
                "garantia_id": orden.garantia_id,
                "consumos": orden.consumos.count(),
                "fecha_entrega": ahora.isoformat(),
            },
        )

    logger.info(
        "Orden de servicio %s entregada: equipo=%s cliente=%s tecnico=%s ip=%s",
        orden.numero,
        item.numero_serie,
        orden.cliente_id,
        usuario.pk,
        ip_normalizada,
    )
    return orden
