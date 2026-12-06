"""Alias retrocompatible de ``liberar_expirados``.

El nombre canónico de la tarea programada es ``liberar_expirados`` (Sprint 5).
Se conserva este comando para no romper integraciones existentes de cron ni las
pruebas del Sprint 1; delega toda la lógica en el comando canónico.
"""

from __future__ import annotations

from .liberar_expirados import Command as LiberarExpiradosCommand


class Command(LiberarExpiradosCommand):
    help = "Alias de 'liberar_expirados': libera las reservas de stock vencidas por TTL."
