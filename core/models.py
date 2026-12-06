"""Modelos abstractos y utilidades compartidas por todos los módulos.

`TimeStampedModel` no crea tabla: solo aporta columnas auditables reutilizables.
`BitacoraAuditoria` sí es una tabla transversal de solo anexado que registra las
operaciones sensibles del ERP (usuario, IP y marca de tiempo del servidor),
según las bitácoras obligatorias de AGENTS.md.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from .exceptions import RegistroInmutable


class TimeStampedModel(models.Model):
    """Añade marcas de tiempo gestionadas por el servidor de base de datos.

    `creado_en` y `actualizado_en` se generan en la base de datos, por lo que
    no pueden ser manipulados desde formularios ni desde la API.
    """

    creado_en = models.DateTimeField(
        "creado en",
        auto_now_add=True,
        db_index=True,
        help_text="Fecha y hora exacta del servidor al crear el registro.",
    )
    actualizado_en = models.DateTimeField(
        "actualizado en",
        auto_now=True,
        help_text="Fecha y hora exacta del servidor en la última modificación.",
    )

    class Meta:
        abstract = True
        get_latest_by = "creado_en"
        ordering = ["-creado_en"]


class AccionAuditoria(models.TextChoices):
    """Acciones sensibles que se registran en la bitácora de auditoría."""

    CREAR = "CREAR", "Creación"
    ACTUALIZAR = "ACTUALIZAR", "Actualización"
    SOLICITAR = "SOLICITAR", "Solicitud"
    RECIBIR = "RECIBIR", "Recepción"
    CANCELAR = "CANCELAR", "Cancelación"
    ANULAR = "ANULAR", "Anulación"


class BitacoraQuerySet(models.QuerySet):
    """Impide las mutaciones masivas sobre la bitácora.

    La bitácora es evidencia histórica: ni `update()` ni `delete()` en bloque
    deben poder alterarla. Las correcciones se registran con un nuevo asiento.
    """

    def update(self, **kwargs):  # noqa: D401 - la firma imita a Django
        raise RegistroInmutable(
            "La bitácora de auditoría es de solo anexado: no puede actualizarse "
            "en bloque."
        )

    def delete(self):
        raise RegistroInmutable(
            "La bitácora de auditoría no se elimina en bloque: es evidencia "
            "histórica."
        )


class BitacoraAuditoria(models.Model):
    """Registro append-only de operaciones sensibles del sistema.

    Guarda la marca de tiempo exacta del servidor (`auto_now_add`), el usuario
    autenticado y la IP del cliente u operador. No se edita ni se elimina: una
    corrección se documenta con un nuevo registro, tal como exige AGENTS.md.
    """

    objects = BitacoraQuerySet.as_manager()

    creado_en = models.DateTimeField(
        "creado en",
        auto_now_add=True,
        db_index=True,
        help_text="Fecha y hora exacta del servidor al registrar el evento.",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario responsable",
        on_delete=models.PROTECT,
        related_name="bitacora_auditoria",
        help_text="Usuario autenticado que ejecutó la operación.",
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
        help_text="IP del cliente u operador que originó la operación.",
    )
    modulo = models.CharField("módulo", max_length=50, db_index=True)
    accion = models.CharField(
        "acción",
        max_length=30,
        choices=AccionAuditoria.choices,
        db_index=True,
    )
    entidad = models.CharField("entidad", max_length=100, db_index=True)
    entidad_id = models.CharField(
        "identificador de la entidad",
        max_length=64,
        db_index=True,
    )
    estado_anterior = models.CharField(
        "estado anterior",
        max_length=30,
        blank=True,
    )
    estado_nuevo = models.CharField(
        "estado nuevo",
        max_length=30,
        blank=True,
    )
    descripcion = models.TextField("descripción", blank=True)
    detalle = models.JSONField("detalle estructurado", default=dict, blank=True)

    class Meta:
        verbose_name = "registro de bitácora"
        verbose_name_plural = "bitácora de auditoría"
        ordering = ["-creado_en", "-id"]
        indexes = [
            models.Index(
                fields=["modulo", "entidad", "entidad_id"],
                name="ix_bitacora_entidad",
            ),
            models.Index(
                fields=["usuario", "-creado_en"],
                name="ix_bitacora_usuario_fecha",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.get_accion_display()} · {self.entidad} #{self.entidad_id} · "
            f"{self.creado_en:%Y-%m-%d %H:%M:%S}"
        )

    def save(self, *args, **kwargs) -> None:
        """Solo permite la inserción inicial del asiento."""
        if not self._state.adding:
            raise RegistroInmutable(
                "La bitácora de auditoría es de solo anexado: no puede editarse."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs) -> None:
        """Impide el borrado físico de la evidencia histórica."""
        raise RegistroInmutable(
            "La bitácora de auditoría no se elimina: es evidencia histórica."
        )
