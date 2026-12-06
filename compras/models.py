"""Modelos del módulo de Compras y Proveedores (Sprint 3).

Diseño derivado de AGENTS.md:

* **Sin lógica de negocio en los modelos.** Aquí solo se declaran estructura,
  relaciones, estados e invariantes de base de datos. La recepción de
  mercadería y la actualización del stock viven en `compras.services`.
* **Trazabilidad documental.** Una orden de compra conserva su proveedor, el
  usuario que la registró, su estado y la marca de tiempo de recepción. Cuando
  deja el borrador se congela como compromiso comercial: no se edita ni se
  elimina; solo avanza por transiciones de estado controladas.
* **Aprobación formal explícita.** El paso ``BORRADOR → SOLICITADA`` no se hace
  editando el campo `estado`: lo ejecuta `compras.services.solicitar_orden_compra()`
  y deja un asiento en la bitácora de auditoría del sistema.
* **Cantidades coherentes.** La base de datos impide recibir más unidades que
  las pedidas y exige que cada orden recibida tenga fecha de recepción.
* **Un producto por orden.** `DetalleOrdenCompra` tiene una restricción única
  por `(orden_compra, producto)` para evitar líneas duplicadas que descuadren
  la recepción.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from core.exceptions import RegistroInmutable
from core.models import TimeStampedModel

#: Valida que el NIT del proveedor contenga solo dígitos.
validar_nit = RegexValidator(
    r"^\d{1,15}$",
    "El NIT debe contener solo dígitos y tener como máximo 15 caracteres.",
)


class Proveedor(TimeStampedModel):
    """Persona natural o jurídica que abastece al almacén."""

    nombre = models.CharField("nombre o razón social", max_length=200, db_index=True)
    nit = models.CharField(
        "NIT",
        max_length=20,
        unique=True,
        validators=[validar_nit],
        error_messages={"unique": "Este NIT ya está registrado para otro proveedor."},
        help_text="Número de Identificación Tributaria del proveedor.",
    )
    contacto = models.CharField(
        "persona de contacto",
        max_length=150,
        blank=True,
    )
    telefono = models.CharField("teléfono", max_length=30, blank=True)
    email = models.EmailField("correo electrónico", blank=True)
    direccion = models.CharField("dirección", max_length=255, blank=True)
    activo = models.BooleanField("activo", default=True)

    class Meta:
        verbose_name = "proveedor"
        verbose_name_plural = "proveedores"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                Lower("nombre"),
                name="uq_compras_proveedor_nombre",
                violation_error_message="Ya existe un proveedor con ese nombre.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.nombre} · NIT {self.nit}"


class EstadoOrden(models.TextChoices):
    """Ciclo de vida de una orden de compra.

    Se declara a nivel de módulo para poder referenciarlo desde
    `OrdenCompra.Meta.constraints`.
    """

    BORRADOR = "BORRADOR", "Borrador"
    SOLICITADA = "SOLICITADA", "Solicitada al proveedor"
    RECIBIDA = "RECIBIDA", "Recibida en almacén"
    CANCELADA = "CANCELADA", "Cancelada"


#: Transiciones válidas de la máquina de estados de la orden.
_TRANSICIONES_ESTADO = frozenset(
    {
        (EstadoOrden.BORRADOR, EstadoOrden.SOLICITADA),
        (EstadoOrden.BORRADOR, EstadoOrden.CANCELADA),
        (EstadoOrden.SOLICITADA, EstadoOrden.RECIBIDA),
        (EstadoOrden.SOLICITADA, EstadoOrden.CANCELADA),
    }
)

#: Campos de una línea que quedan congelados al aprobar formalmente la orden.
_CAMPOS_DETALLE_PROTEGIDOS = (
    "orden_compra_id",
    "producto_id",
    "cantidad_pedida",
    "precio_compra",
)


class OrdenCompra(TimeStampedModel):
    """Documento que solicita mercadería a un proveedor.

    Flujo formal: ``BORRADOR → SOLICITADA → RECIBIDA``. La cancelación es
    terminal. Una orden se envía al proveedor únicamente mediante
    `compras.services.solicitar_orden_compra()`, que valida el contenido y
    registra la bitácora; la recepción solo admite órdenes ``SOLICITADA``.

    Una orden que dejó el borrador conserva su proveedor, su responsable y su
    observación. Una orden ``RECIBIDA`` es totalmente inmutable: el servicio de
    recepción ya generó los asientos de kardex correspondientes.
    """

    Estado = EstadoOrden

    proveedor = models.ForeignKey(
        Proveedor,
        verbose_name="proveedor",
        on_delete=models.PROTECT,
        related_name="ordenes_compra",
    )
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=EstadoOrden.choices,
        default=EstadoOrden.BORRADOR,
        db_index=True,
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario responsable",
        on_delete=models.PROTECT,
        related_name="ordenes_compra",
        help_text="Usuario que registró la orden (auditoría).",
    )
    recibida_en = models.DateTimeField(
        "recibida en",
        null=True,
        blank=True,
        db_index=True,
        help_text="Marca de tiempo del servidor al consolidar la recepción.",
    )
    observacion = models.TextField("observación", blank=True)

    class Meta:
        verbose_name = "orden de compra"
        verbose_name_plural = "órdenes de compra"
        ordering = ["-creado_en", "-id"]
        indexes = [
            models.Index(
                fields=["estado", "-creado_en"],
                name="ix_orden_compra_estado_fecha",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(estado__in=EstadoOrden.values),
                name="ck_compras_orden_estado_valido",
                violation_error_message="El estado de la orden de compra no es válido.",
            ),
            # Una orden recibida debe tener fecha de recepción; las demás no.
            models.CheckConstraint(
                condition=(
                    Q(estado=EstadoOrden.RECIBIDA, recibida_en__isnull=False)
                    | (
                        ~Q(estado=EstadoOrden.RECIBIDA)
                        & Q(recibida_en__isnull=True)
                    )
                ),
                name="ck_compras_orden_recepcion_coherente",
                violation_error_message=(
                    "Solo una orden recibida puede tener fecha de recepción, y "
                    "toda orden recibida debe tenerla."
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"OC-{self.pk} · {self.proveedor.nombre} · {self.get_estado_display()}"

    @property
    def esta_recibida(self) -> bool:
        """Indica si la orden ya consolidó su ingreso al almacén."""
        return self.estado == self.Estado.RECIBIDA

    @property
    def es_borrador(self) -> bool:
        """Indica si la orden aún puede editarse y aprobarse."""
        return self.estado == self.Estado.BORRADOR

    def save(self, *args, **kwargs):
        """Protege la orden una vez que deja de ser un borrador.

        Se permite el avance del flujo (BORRADOR → SOLICITADA → RECIBIDA y la
        cancelación), pero no se alteran el proveedor, el responsable ni la
        observación de una orden ya solicitada. Una orden recibida es inmutable.
        """
        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            if anterior.estado == self.Estado.RECIBIDA:
                raise RegistroInmutable(
                    "Una orden de compra recibida no puede modificarse. "
                    "Registre una devolución o un ajuste de inventario por separado."
                )
            if self.estado != anterior.estado and (
                anterior.estado,
                self.estado,
            ) not in _TRANSICIONES_ESTADO:
                raise RegistroInmutable(
                    "Transición de estado no permitida: "
                    f"«{anterior.get_estado_display()}» → "
                    f"«{self.get_estado_display()}»."
                )
            if anterior.estado != self.Estado.BORRADOR:
                protegidos = ("proveedor_id", "usuario_id", "observacion")
                if any(
                    getattr(self, campo) != getattr(anterior, campo)
                    for campo in protegidos
                ):
                    raise RegistroInmutable(
                        "Una orden solicitada conserva su proveedor, su responsable "
                        "y su observación. Para cambiarlos, cancele la orden y cree "
                        "una nueva."
                    )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Solo los borradores pueden eliminarse físicamente."""
        if self.estado != self.Estado.BORRADOR:
            raise RegistroInmutable(
                "Solo un borrador puede eliminarse. Una orden solicitada, recibida "
                "o cancelada es un registro comercial y no se borra físicamente."
            )
        return super().delete(*args, **kwargs)


def _estado_de_orden(orden_compra_id: int | None) -> str | None:
    """Lee el estado actual de la orden sin depender de objetos cacheados."""
    if not orden_compra_id:
        return None
    return (
        OrdenCompra.objects.filter(pk=orden_compra_id)
        .values_list("estado", flat=True)
        .first()
    )


class DetalleOrdenCompra(TimeStampedModel):
    """Línea de una orden de compra: producto, cantidad y precio pactado."""

    orden_compra = models.ForeignKey(
        OrdenCompra,
        verbose_name="orden de compra",
        on_delete=models.CASCADE,
        related_name="detalles",
    )
    producto = models.ForeignKey(
        "inventario.Producto",
        verbose_name="producto",
        on_delete=models.PROTECT,
        related_name="detalles_orden_compra",
    )
    cantidad_pedida = models.PositiveIntegerField(
        "cantidad pedida",
        validators=[MinValueValidator(1)],
    )
    cantidad_recibida = models.PositiveIntegerField(
        "cantidad recibida",
        default=0,
        validators=[MinValueValidator(0)],
        help_text="Se incrementa al registrar la recepción de la orden.",
    )
    precio_compra = models.DecimalField(
        "precio de compra unitario",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    class Meta:
        verbose_name = "detalle de orden de compra"
        verbose_name_plural = "detalles de orden de compra"
        ordering = ["orden_compra", "id"]
        indexes = [
            models.Index(fields=["producto"], name="ix_detalle_oc_producto"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["orden_compra", "producto"],
                name="uq_compras_detalle_orden_producto",
                violation_error_message=(
                    "El producto ya está incluido en esta orden de compra."
                ),
            ),
            models.CheckConstraint(
                condition=Q(cantidad_pedida__gte=1),
                name="ck_compras_detalle_cantidad_pedida_positiva",
                violation_error_message="La cantidad pedida debe ser al menos 1.",
            ),
            models.CheckConstraint(
                condition=Q(cantidad_recibida__gte=0),
                name="ck_compras_detalle_cantidad_recibida_no_negativa",
                violation_error_message="La cantidad recibida no puede ser negativa.",
            ),
            models.CheckConstraint(
                condition=Q(cantidad_recibida__lte=F("cantidad_pedida")),
                name="ck_compras_detalle_recibida_lte_pedida",
                violation_error_message=(
                    "La cantidad recibida no puede superar la cantidad pedida."
                ),
            ),
            models.CheckConstraint(
                condition=Q(precio_compra__gte=0),
                name="ck_compras_detalle_precio_no_negativo",
                violation_error_message="El precio de compra no puede ser negativo.",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"OC-{self.orden_compra_id} · {self.producto.sku} · "
            f"{self.cantidad_pedida} u."
        )

    def save(self, *args, **kwargs):
        """Congela la línea en cuanto la orden deja de ser un borrador.

        En una orden solicitada solo puede avanzar `cantidad_recibida`, que es
        lo que hace el servicio de recepción. El producto, la cantidad pedida y
        el precio de compra quedan protegidos.
        """
        estado = _estado_de_orden(self.orden_compra_id)
        if estado is None or estado == EstadoOrden.BORRADOR:
            return super().save(*args, **kwargs)
        if estado == EstadoOrden.RECIBIDA:
            raise RegistroInmutable(
                "Los detalles de una orden de compra recibida no pueden modificarse."
            )
        if self._state.adding:
            raise RegistroInmutable(
                "No se pueden agregar detalles a una orden que ya fue solicitada."
            )
        anterior = type(self).objects.get(pk=self.pk)
        if any(
            getattr(self, campo) != getattr(anterior, campo)
            for campo in _CAMPOS_DETALLE_PROTEGIDOS
        ):
            raise RegistroInmutable(
                "El producto, la cantidad pedida y el precio de compra de una orden "
                "solicitada no pueden modificarse. Cancele la orden y cree una nueva."
            )
        if estado == EstadoOrden.CANCELADA:
            raise RegistroInmutable(
                "Los detalles de una orden cancelada no pueden modificarse."
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Solo se eliminan líneas de una orden en borrador."""
        if _estado_de_orden(self.orden_compra_id) != EstadoOrden.BORRADOR:
            raise RegistroInmutable(
                "Solo pueden eliminarse detalles de una orden en borrador."
            )
        return super().delete(*args, **kwargs)
