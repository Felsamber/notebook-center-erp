"""Utilidades transversales reutilizables por todos los módulos del ERP."""

from __future__ import annotations

import ipaddress


def normalizar_ip(ip_address: str | None) -> str | None:
    """Valida y normaliza una dirección IPv4 o IPv6.

    La firma de los servicios acepta ``None`` o una cadena vacía porque la IP
    del operador es un dato opcional de auditoría. Cualquier otro texto debe
    ser una dirección válida; de lo contrario se lanza ``ValueError`` para que
    el módulo llamador lo traduzca a su excepción de dominio.

    Args:
        ip_address: Dirección IP recibida desde la vista o el formulario.

    Returns:
        La IP normalizada como texto, o ``None`` si no se proporcionó.

    Raises:
        ValueError: El texto no representa una dirección IP válida.
    """
    if ip_address is None:
        return None

    texto = str(ip_address).strip()
    if not texto:
        return None

    return str(ipaddress.ip_address(texto))
