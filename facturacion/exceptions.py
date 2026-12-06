"""Errores de dominio del módulo de facturación.

Igual que en inventario, heredan de `ValidationError` para integrarse con
formularios y con el panel cuando existan. Ninguna vista debe construir
mensajes fiscales por su cuenta: solo traduce estas excepciones.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError


class FacturacionError(ValidationError):
    """Error de negocio controlado del dominio de facturación."""


class DatosClienteInvalidos(FacturacionError):
    """Los datos fiscales del cliente no son utilizables en la factura."""

    def __init__(self, detalle: str) -> None:
        super().__init__(
            f"Datos fiscales del cliente inválidos: {detalle}",
            code="datos_cliente_invalidos",
        )


class FacturaYaEmitida(FacturacionError):
    """La reserva ya tiene una factura asociada."""

    def __init__(self, numero_factura: int) -> None:
        self.numero_factura = numero_factura
        super().__init__(
            f"La reserva ya fue facturada con el número {numero_factura}. "
            "No se puede emitir una segunda factura sobre la misma venta.",
            code="factura_ya_emitida",
        )


class ErrorGeneracionXML(FacturacionError):
    """No fue posible construir el XML fiscal de la factura."""


class ErrorFirmaDigital(FacturacionError):
    """Falló la firma digital del XML (certificado ausente o inválido).

    La firma es requisito previo al envío al SIN: sin ella no existe documento
    fiscal válido y la operación completa debe revertirse.
    """

    def __init__(self, detalle: str) -> None:
        super().__init__(
            f"No se pudo firmar digitalmente la factura: {detalle}",
            code="error_firma_digital",
        )


class SINServicioNoDisponible(FacturacionError):
    """El Servicio de Impuestos Nacionales no es alcanzable.

    Activa el modo de contingencia fuera de línea: la venta se registra
    localmente y se reenviará cuando se restablezca la conectividad.
    """

    def __init__(self, detalle: str = "sin conectividad con el SIN") -> None:
        super().__init__(
            f"Servicio de Impuestos Nacionales no disponible: {detalle}",
            code="sin_servicio",
        )


class FacturaRechazadaError(FacturacionError):
    """El SIN recibió el XML pero lo rechazó por validación."""

    def __init__(self, detalle: str) -> None:
        super().__init__(
            f"El SIN rechazó la factura: {detalle}",
            code="factura_rechazada",
        )
