"""Modelo de usuario del ERP.

Se define desde el inicio del proyecto porque `AUTH_USER_MODEL` no puede
cambiarse sin reconstruir la base de datos. Los roles reflejan la estructura
organizacional exigida en AGENTS.md (ventas, almacén, laboratorio, gerencia
y administración).
"""

from django.contrib.auth.models import AbstractUser
from django.db import models


class Usuario(AbstractUser):
    """Usuario autenticado del sistema, con un rol operativo asociado."""

    class Rol(models.TextChoices):
        PROPIETARIO = "PROPIETARIO", "Propietario"
        ADMINISTRADOR = "ADMIN", "Administrador"
        GERENTE = "GERENTE", "Gerente"
        VENTAS = "VENTAS", "Asesor de ventas"
        ALMACEN = "ALMACEN", "Almacén"
        LABORATORIO = "LABORATORIO", "Laboratorio"

    rol = models.CharField(
        "rol",
        max_length=20,
        choices=Rol.choices,
        default=Rol.VENTAS,
        db_index=True,
        help_text="Determina los permisos funcionales del usuario en el ERP.",
    )

    class Meta:
        verbose_name = "usuario"
        verbose_name_plural = "usuarios"
        ordering = ["username"]

    def __str__(self) -> str:
        return self.get_full_name() or self.username
