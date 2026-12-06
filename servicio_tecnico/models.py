"""Modelos del módulo de Servicio Técnico y Garantías (Sprint 4).

Diseño derivado de AGENTS.md:

* **Sin lógica de negocio en los modelos.** Aquí solo se declaran estructura,
  relaciones, estados e invariantes de base de datos. La apertura de una orden,
  la verificación de la garantía y el descuento de repuestos viven en
  `servicio_tecnico.services`.
* **Trazabilidad unitaria.** Tanto la garantía como la orden de servicio se
  vinculan mediante `ForeignKey` al `ItemSerializado` concreto y a la venta de
  origen (la `Factura` que consolidó el pago). No se admite una orden aislada.
* **Inmutabilidad comercial.** Una garantía conserva sus fechas y su venta de
  origen; una orden de servicio congela el equipo, el cliente, el técnico y la
  falla reportada al abrirse. Los consumos de repuestos quedan como asientos
  históricos: no se editan ni se eliminan.
* **Correlativo transaccional.** `SecuenciaOrdenServicio` se bloquea con
  `select_for_update()` desde el servicio para que dos recepciones simultáneas
  no generen el mismo número de orden.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

from core.exceptions import RegistroInmutable
from core.models import TimeStampedModel


# ---------------------------------------------------------------------------
# Garantías
# ---------------------------------------------------------------------------
class EstadoGarantia(models.TextChoices):
    """Ciclo de vida de una garantía.

    Se declara a nivel de módulo para poder referenciarlo desde
    `Garantia.Meta.constraints`.
    """

    ACTIVA = "ACTIVA", "Activa"
    VENCIDA = "VENCIDA", "Vencida"
    INVALIDADA = "INVALIDADA", "Invalidada"


#: Transiciones permitidas de la garantía. La cobertura solo puede perderse,
#: nunca reactivarse retroactivamente.
_TRANSICIONES_GARANTIA = frozenset(
    {
        (EstadoGarantia.ACTIVA, EstadoGarantia.VENCIDA),
        (EstadoGarantia.ACTIVA, EstadoGarantia.INVALIDADA),
        (EstadoGarantia.VENCIDA, EstadoGarantia.INVALIDADA),
    }
)

#: Campos de la garantía que quedan congelados una vez registrada.
_CAMPOS_GARANTIA_PROTEGIDOS = (
    "item_serializado_id",
    "factura_id",
    "fecha_inicio",
    "fecha_fin",
)


class GarantiaQuerySet(models.QuerySet):
    """Bloquea la edición y el borrado masivos de garantías históricas."""

    def update(self, **kwargs):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las garantías son registros comerciales inmutables: no pueden "
            "actualizarse en bloque."
        )

    def delete(self):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las garantías no se eliminan físicamente; registre su invalidación "
            "como un nuevo estado."
        )


class Garantia(TimeStampedModel):
    """Cobertura de garantía de un equipo vendido.

    La venta de origen es la `Factura` que consolidó el pago. La garantía se
    vincula al equipo serializado concreto, de modo que una orden de servicio
    siempre puede reconstruir qué unidad, qué cliente y qué venta la respaldan.
    """

    Estado = EstadoGarantia

    item_serializado = models.ForeignKey(
        "inventario.ItemSerializado",
        verbose_name="equipo serializado",
        on_delete=models.PROTECT,
        related_name="garantias",
        help_text="Unidad física concreta cubierta por la garantía.",
    )
    factura = models.ForeignKey(
        "facturacion.Factura",
        verbose_name="venta de origen",
        on_delete=models.PROTECT,
        related_name="garantias",
        help_text="Factura que consolidó la venta del equipo.",
    )
    fecha_inicio = models.DateField(
        "inicio de cobertura",
        default=timezone.localdate,
        db_index=True,
    )
    fecha_fin = models.DateField(
        "fin de cobertura",
        db_index=True,
    )
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.ACTIVA,
        db_index=True,
    )
    observacion = models.TextField("observación", blank=True)

    objects = GarantiaQuerySet.as_manager()

    class Meta:
        verbose_name = "garantía"
        verbose_name_plural = "garantías"
        ordering = ["-fecha_inicio", "-id"]
        indexes = [
            models.Index(
                fields=["item_serializado", "estado"],
                name="ix_garantia_item_estado",
            ),
            models.Index(
                fields=["factura", "estado"],
                name="ix_garantia_factura_estado",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(estado__in=EstadoGarantia.values),
                name="ck_servicio_garantia_estado_valido",
                violation_error_message="El estado de la garantía no es válido.",
            ),
            models.CheckConstraint(
                condition=Q(fecha_fin__gte=F("fecha_inicio")),
                name="ck_servicio_garantia_fechas_coherentes",
                violation_error_message=(
                    "El fin de la garantía no puede ser anterior a su inicio."
                ),
            ),
            # Una unidad solo puede tener una garantía activa a la vez.
            models.UniqueConstraint(
                fields=["item_serializado"],
                condition=Q(estado=EstadoGarantia.ACTIVA),
                name="uq_servicio_garantia_activa_por_equipo",
                violation_error_message=(
                    "El equipo ya tiene una garantía activa. Invalide o deje "
                    "vencer la anterior antes de registrar una nueva."
                ),
            ),
            # Una misma venta no debe generar dos garantías para el mismo equipo.
            models.UniqueConstraint(
                fields=["item_serializado", "factura"],
                name="uq_servicio_garantia_equipo_venta",
                violation_error_message=(
                    "Ya existe una garantía registrada para este equipo en la "
                    "venta indicada."
                ),
            ),
        ]

    def __str__(self) -> str:
        return (
            f"Garantía #{self.pk} · {self.item_serializado.numero_serie} · "
            f"{self.fecha_inicio:%Y-%m-%d} → {self.fecha_fin:%Y-%m-%d} · "
            f"{self.get_estado_display()}"
        )

    @property
    def vigente(self) -> bool:
        """Indica si la garantía cubre la fecha actual."""
        hoy = timezone.localdate()
        return (
            self.estado == self.Estado.ACTIVA
            and self.fecha_inicio <= hoy <= self.fecha_fin
        )

    @property
    def dias_restantes(self) -> int:
        """Días calendario que faltan para el fin de la cobertura.

        Un valor negativo indica que la garantía ya venció.
        """
        return (self.fecha_fin - timezone.localdate()).days

    def save(self, *args, **kwargs):
        """Congela la venta de origen y las fechas; solo admite pérdida de cobertura."""
        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            if any(
                getattr(self, campo) != getattr(anterior, campo)
                for campo in _CAMPOS_GARANTIA_PROTEGIDOS
            ):
                raise RegistroInmutable(
                    "La venta de origen y las fechas de una garantía no pueden "
                    "modificarse. Si la cobertura fue errónea, invalídela y "
                    "registre una nueva."
                )
            if (
                self.estado != anterior.estado
                and (anterior.estado, self.estado) not in _TRANSICIONES_GARANTIA
            ):
                raise RegistroInmutable(
                    "Transición de garantía no permitida: "
                    f"«{anterior.get_estado_display()}» → "
                    f"«{self.get_estado_display()}»."
                )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Bloquea el borrado físico de la cobertura registrada."""
        raise RegistroInmutable(
            "Las garantías no se eliminan físicamente. Use el estado "
            "«Invalidada» para dejar constancia del cambio."
        )


# ---------------------------------------------------------------------------
# Órdenes de servicio técnico
# ---------------------------------------------------------------------------
class EstadoOrdenServicio(models.TextChoices):
    """Estados del flujo de una orden de servicio técnico."""

    RECEPCION = "RECEPCION", "Recepción"
    DIAGNOSTICO = "DIAGNOSTICO", "Diagnóstico"
    EN_REPARACION = "EN_REPARACION", "En reparación"
    LISTO_PARA_ENTREGA = "LISTO_PARA_ENTREGA", "Listo para entrega"
    ENTREGADO = "ENTREGADO", "Entregado"


#: Flujo lineal permitido. La entrega es el estado terminal.
_TRANSICIONES_ORDEN = frozenset(
    {
        (EstadoOrdenServicio.RECEPCION, EstadoOrdenServicio.DIAGNOSTICO),
        (EstadoOrdenServicio.DIAGNOSTICO, EstadoOrdenServicio.EN_REPARACION),
        (
            EstadoOrdenServicio.EN_REPARACION,
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
        ),
        (
            EstadoOrdenServicio.LISTO_PARA_ENTREGA,
            EstadoOrdenServicio.ENTREGADO,
        ),
    }
)

#: Campos que se congelan al abrir la orden.
_CAMPOS_ORDEN_PROTEGIDOS = (
    "numero",
    "item_serializado_id",
    "cliente_id",
    "tecnico_id",
    "garantia_id",
    "falla_reportada",
    "fecha_recepcion",
)


class OrdenServicioQuerySet(models.QuerySet):
    """Bloquea la edición y el borrado masivos de órdenes de servicio."""

    def update(self, **kwargs):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las órdenes de servicio son registros comerciales inmutables: no "
            "pueden actualizarse en bloque."
        )

    def delete(self):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las órdenes de servicio no se eliminan físicamente; avance su "
            "estado hasta la entrega."
        )


class OrdenServicio(TimeStampedModel):
    """Orden de recepción y reparación de un equipo vendido.

    Se crea exclusivamente desde `servicio_tecnico.services.abrir_orden_servicio`.
    Al abrirse congela el equipo, el cliente, el técnico, la garantía asociada
    (si existe) y la falla reportada. Solo pueden avanzar el estado, el
    diagnóstico, la observación y la fecha de entrega.
    """

    Estado = EstadoOrdenServicio

    numero = models.CharField(
        "número de orden",
        max_length=20,
        unique=True,
        error_messages={
            "unique": "Este número de orden de servicio ya está registrado."
        },
        help_text="Correlativo generado por el sistema (p. ej. OS-000001).",
    )
    item_serializado = models.ForeignKey(
        "inventario.ItemSerializado",
        verbose_name="equipo serializado",
        on_delete=models.PROTECT,
        related_name="ordenes_servicio",
    )
    cliente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="cliente",
        on_delete=models.PROTECT,
        related_name="ordenes_servicio",
    )
    tecnico = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="técnico asignado",
        on_delete=models.PROTECT,
        related_name="ordenes_servicio_asignadas",
        help_text="Usuario del laboratorio responsable de la reparación.",
    )
    garantia = models.ForeignKey(
        Garantia,
        verbose_name="garantía aplicada",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ordenes_servicio",
        help_text="Se completa solo cuando la garantía está vigente al abrir la orden.",
    )
    estado = models.CharField(
        "estado",
        max_length=30,
        choices=Estado.choices,
        default=Estado.RECEPCION,
        db_index=True,
    )
    falla_reportada = models.TextField(
        "falla reportada",
        help_text="Descripción del problema manifestado por el cliente.",
    )
    diagnostico = models.TextField("diagnóstico técnico", blank=True)
    fecha_recepcion = models.DateTimeField(
        "fecha de recepción",
        default=timezone.now,
        db_index=True,
        help_text="Marca de tiempo del servidor al abrir la orden.",
    )
    fecha_entrega = models.DateTimeField(
        "fecha de entrega",
        null=True,
        blank=True,
        db_index=True,
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
        help_text="IP del operador que abrió la orden (auditoría).",
    )
    observacion = models.TextField("observación", blank=True)

    objects = OrdenServicioQuerySet.as_manager()

    class Meta:
        verbose_name = "orden de servicio"
        verbose_name_plural = "órdenes de servicio"
        ordering = ["-fecha_recepcion", "-id"]
        indexes = [
            models.Index(
                fields=["estado", "-fecha_recepcion"],
                name="ix_orden_servicio_estado_fecha",
            ),
            models.Index(
                fields=["item_serializado", "estado"],
                name="ix_orden_servicio_item_estado",
            ),
            models.Index(
                fields=["cliente", "-fecha_recepcion"],
                name="ix_os_cliente_fecha",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(estado__in=EstadoOrdenServicio.values),
                name="ck_servicio_orden_estado_valido",
                violation_error_message="El estado de la orden de servicio no es válido.",
            ),
            # Solo una orden entregada puede tener fecha de entrega, y toda
            # orden entregada debe tenerla.
            models.CheckConstraint(
                condition=(
                    Q(
                        estado=EstadoOrdenServicio.ENTREGADO,
                        fecha_entrega__isnull=False,
                    )
                    | (
                        ~Q(estado=EstadoOrdenServicio.ENTREGADO)
                        & Q(fecha_entrega__isnull=True)
                    )
                ),
                name="ck_servicio_orden_entrega_coherente",
                violation_error_message=(
                    "Solo una orden entregada puede tener fecha de entrega, y "
                    "toda orden entregada debe tenerla."
                ),
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.numero} · {self.item_serializado.numero_serie} · "
            f"{self.get_estado_display()}"
        )

    @property
    def abierta(self) -> bool:
        """Indica si la orden aún no fue entregada al cliente."""
        return self.estado != self.Estado.ENTREGADO

    @property
    def cubierta_por_garantia(self) -> bool:
        """Indica si la orden se abrió dentro de una garantía vigente."""
        return self.garantia_id is not None

    def save(self, *args, **kwargs):
        """Congela los datos de apertura y valida el flujo de estados."""
        if self.estado == self.Estado.ENTREGADO and self.fecha_entrega is None:
            self.fecha_entrega = timezone.now()
            # Si el llamador restringe `update_fields`, la marca de entrega
            # también debe persistirse para cumplir el CheckConstraint.
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = set(update_fields) | {"fecha_entrega"}

        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            if any(
                getattr(self, campo) != getattr(anterior, campo)
                for campo in _CAMPOS_ORDEN_PROTEGIDOS
            ):
                raise RegistroInmutable(
                    "El equipo, el cliente, el técnico, la garantía, la falla "
                    "reportada y la fecha de recepción de una orden de servicio "
                    "no pueden modificarse."
                )
            if (
                self.estado != anterior.estado
                and (anterior.estado, self.estado) not in _TRANSICIONES_ORDEN
            ):
                raise RegistroInmutable(
                    "Transición de orden de servicio no permitida: "
                    f"«{anterior.get_estado_display()}» → "
                    f"«{self.get_estado_display()}»."
                )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Bloquea el borrado físico de la orden y de su historial."""
        raise RegistroInmutable(
            "Las órdenes de servicio no se eliminan físicamente; avance su "
            "estado hasta la entrega."
        )


# ---------------------------------------------------------------------------
# Consumo de repuestos
# ---------------------------------------------------------------------------
class ConsumoRepuestoQuerySet(models.QuerySet):
    """Bloquea la edición y el borrado masivos de consumos históricos."""

    def update(self, **kwargs):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Los consumos de repuestos son asientos históricos: no pueden "
            "actualizarse en bloque."
        )

    def delete(self):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Los consumos de repuestos no se eliminan físicamente."
        )


class ConsumoRepuesto(TimeStampedModel):
    """Repuesto descontado del inventario general durante una reparación.

    Es la tabla intermedia entre la orden de servicio y el producto consumido.
    Guarda la referencia al movimiento inmutable del kardex que respalda la
    salida de stock, además del usuario y la IP que registraron el consumo.
    """

    orden_servicio = models.ForeignKey(
        OrdenServicio,
        verbose_name="orden de servicio",
        on_delete=models.CASCADE,
        related_name="consumos",
    )
    producto = models.ForeignKey(
        "inventario.Producto",
        verbose_name="repuesto",
        on_delete=models.PROTECT,
        related_name="consumos_servicio",
        limit_choices_to={"es_serializado": False},
        help_text="Componente no serializado descontado del inventario general.",
    )
    cantidad = models.PositiveIntegerField(
        "cantidad consumida",
        validators=[MinValueValidator(1)],
    )
    costo_unitario = models.DecimalField(
        "costo unitario",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Costo del producto al momento del consumo (instantánea).",
    )
    movimiento_inventario = models.OneToOneField(
        "inventario.MovimientoInventario",
        verbose_name="movimiento de inventario",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="consumo_repuesto",
        help_text="Asiento del kardex que respalda la salida de stock.",
    )
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="registrado por",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="consumos_servicio",
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
    )

    objects = ConsumoRepuestoQuerySet.as_manager()

    class Meta:
        verbose_name = "consumo de repuesto"
        verbose_name_plural = "consumos de repuestos"
        ordering = ["-creado_en", "-id"]
        indexes = [
            models.Index(
                fields=["orden_servicio", "producto"],
                name="ix_consumo_orden_producto",
            ),
            models.Index(
                fields=["producto", "-creado_en"],
                name="ix_consumo_producto_fecha",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(cantidad__gte=1),
                name="ck_servicio_consumo_cantidad_positiva",
                violation_error_message="El consumo debe registrar al menos una unidad.",
            ),
            models.CheckConstraint(
                condition=Q(costo_unitario__gte=0),
                name="ck_servicio_consumo_costo_no_negativo",
                violation_error_message="El costo unitario no puede ser negativo.",
            ),
            models.UniqueConstraint(
                fields=["orden_servicio", "producto"],
                name="uq_servicio_consumo_orden_producto",
                violation_error_message=(
                    "El repuesto ya está registrado en esta orden de servicio. "
                    "Registre una nueva orden si necesita consumirlo nuevamente."
                ),
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.orden_servicio.numero} · {self.producto.sku} · "
            f"{self.cantidad} u."
        )

    def save(self, *args, **kwargs):
        """Permite solo el asiento inicial del consumo."""
        if not self._state.adding:
            raise RegistroInmutable(
                "Un consumo de repuesto ya registrado no puede modificarse. "
                "Genere un movimiento de ajuste complementario si hubo un error."
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Bloquea el borrado físico del asiento de consumo."""
        raise RegistroInmutable(
            "Los consumos de repuestos no se eliminan físicamente."
        )


# ---------------------------------------------------------------------------
# Correlativo de órdenes
# ---------------------------------------------------------------------------
class SecuenciaOrdenServicio(models.Model):
    """Contador correlativo de órdenes de servicio.

    El servicio toma la fila con `select_for_update()` y la incrementa dentro de
    la misma transacción que crea la orden. Así dos recepciones simultáneas no
    obtienen el mismo número.
    """

    tipo_documento = models.CharField(
        "tipo de documento",
        max_length=20,
        unique=True,
        default="ORDEN_SERVICIO",
    )
    ultimo_numero = models.PositiveIntegerField("último número emitido", default=0)

    class Meta:
        verbose_name = "secuencia de órdenes de servicio"
        verbose_name_plural = "secuencias de órdenes de servicio"
        ordering = ["tipo_documento"]

    def __str__(self) -> str:
        return f"{self.tipo_documento} · último {self.ultimo_numero}"
