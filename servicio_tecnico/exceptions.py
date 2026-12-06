"""Errores de dominio del módulo de servicio técnico y garantías.

Las vistas (cuando existan) solo traducen estas excepciones a mensajes. La
validación del equipo, la cobertura de garantía, el cambio de estado del ítem
serializado y el asiento de auditoría viven en `servicio_tecnico.services`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.core.exceptions import ValidationError

if TYPE_CHECKING:  # evita import circular: models.py no importa este módulo
    from inventario.models import ItemSerializado

    from .models import OrdenServicio


class ServicioTecnicoError(ValidationError):
    """Error de negocio controlado del dominio de servicio técnico."""


class EquipoNoEncontrado(ServicioTecnicoError):
    """No existe el ítem serializado solicitado."""

    def __init__(self, item_id: int) -> None:
        self.item_id = item_id
        super().__init__(
            f"No existe el equipo serializado con identificador {item_id}.",
            code="equipo_no_encontrado",
        )


class ClienteNoEncontrado(ServicioTecnicoError):
    """No existe el cliente solicitado."""

    def __init__(self, cliente_id: int) -> None:
        self.cliente_id = cliente_id
        super().__init__(
            f"No existe el cliente con identificador {cliente_id}.",
            code="cliente_no_encontrado",
        )


class ClienteInvalido(ServicioTecnicoError):
    """El cliente existe pero no puede recibir una orden de servicio."""


class TecnicoNoAutorizado(ServicioTecnicoError):
    """El usuario no tiene rol técnico o no está habilitado para la orden."""


class EquipoNoVendido(ServicioTecnicoError):
    """El equipo no registra una venta consolidada y no puede ingresar a taller."""

    def __init__(self, item: "ItemSerializado") -> None:
        self.item = item
        super().__init__(
            f"El equipo «{item.numero_serie}» está en estado "
            f"«{item.get_estado_display()}»: solo un equipo vendido puede ingresar "
            "a servicio técnico.",
            code="equipo_no_vendido",
        )


class EquipoNoPerteneceAlCliente(ServicioTecnicoError):
    """El equipo no fue vendido al cliente que solicita el servicio."""

    def __init__(self, item: "ItemSerializado", cliente_id: int) -> None:
        self.item = item
        self.cliente_id = cliente_id
        super().__init__(
            f"El equipo «{item.numero_serie}» no registra una venta a favor del "
            f"cliente {cliente_id}. Verifique la venta de origen antes de abrir "
            "la orden de servicio.",
            code="equipo_de_otro_cliente",
        )


class EquipoYaEnServicio(ServicioTecnicoError):
    """El equipo ya tiene una orden de servicio abierta."""

    def __init__(self, item: "ItemSerializado") -> None:
        self.item = item
        super().__init__(
            f"El equipo «{item.numero_serie}» ya se encuentra en servicio técnico "
            "o tiene una orden abierta. Cierre la orden existente antes de abrir "
            "una nueva.",
            code="equipo_ya_en_servicio",
        )


class EquipoDadoDeBaja(ServicioTecnicoError):
    """El equipo fue dado de baja y no admite una orden de servicio."""

    def __init__(self, item: "ItemSerializado") -> None:
        self.item = item
        super().__init__(
            f"El equipo «{item.numero_serie}» fue dado de baja y no puede ingresar "
            "a servicio técnico.",
            code="equipo_dado_de_baja",
        )


class DatosOrdenInvalidos(ServicioTecnicoError):
    """Los datos de entrada de la orden no son utilizables."""


class OrdenServicioNoEncontrada(ServicioTecnicoError):
    """No existe la orden de servicio solicitada."""

    def __init__(self, orden_id: int) -> None:
        self.orden_id = orden_id
        super().__init__(
            f"No existe la orden de servicio #{orden_id}.",
            code="orden_servicio_no_encontrada",
        )


class OrdenServicioCerrada(ServicioTecnicoError):
    """La orden ya fue entregada y no admite nuevas operaciones."""

    def __init__(self, orden: "OrdenServicio") -> None:
        self.orden = orden
        super().__init__(
            f"La orden de servicio {orden.numero} ya fue entregada y no admite "
            "nuevas operaciones.",
            code="orden_servicio_cerrada",
        )


class OrdenNoListaParaEntrega(ServicioTecnicoError):
    """La orden todavía no llegó al estado «Listo para entrega»."""

    def __init__(self, orden: "OrdenServicio") -> None:
        self.orden = orden
        super().__init__(
            f"La orden de servicio {orden.numero} está en estado "
            f"«{orden.get_estado_display()}» y no puede entregarse. Debe avanzar "
            "hasta «Listo para entrega».",
            code="orden_no_lista_para_entrega",
        )


class ConsumoInvalido(ServicioTecnicoError):
    """El repuesto o la cantidad solicitada no son válidos."""
