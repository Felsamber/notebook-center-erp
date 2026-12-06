"""Modelos del canal de comercio electrónico.

La tienda pública comparte el catálogo y el stock de `inventario`, pero necesita
una cabecera propia para agrupar las reservas de un mismo pedido y conservar los
datos logísticos del cliente. `Pedido` cumple ese rol: una venta web puede
retener varias unidades de distintos productos y todas deben quedar bajo un
único número, una única dirección de envío y un único estado comercial.

Las reservas siguen viviendo en `inventario.Reserva`; aquí no se duplica stock ni
se redefinen sus reglas. El vínculo se declara como una `ForeignKey` desde
`Reserva` hacia `Pedido`, de modo que la relación sea cabecera–detalle y cada
reserva pertenezca a un solo pedido.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from core.models import TimeStampedModel


class EstadoPedido(models.TextChoices):
    """Estados comerciales del pedido web.

    Se declara a nivel de módulo para poder referenciarlo desde
    `Pedido.Meta.constraints`.
    """

    PENDIENTE = "PENDIENTE", "Pendiente de pago"
    PAGADO = "PAGADO", "Pagado"
    ENVIADO = "ENVIADO", "Enviado"
    ENTREGADO = "ENTREGADO", "Entregado"


class Pedido(TimeStampedModel):
    """Cabecera de un pedido generado en la tienda pública.

    Agrupa las reservas temporales creadas en el checkout. Mientras el pedido
    está `PENDIENTE`, las reservas conservan el stock retenido y el proceso
    programado `liberar_expirados` puede liberarlas si el TTL vence. Cuando
    ventas verifica el pago, el pedido pasa a `PAGADO` y recién entonces se
    consolida la venta y se emite la factura electrónica.
    """

    Estado = EstadoPedido

    numero = models.CharField(
        "número de pedido",
        max_length=20,
        unique=True,
        error_messages={"unique": "Este número de pedido ya está registrado."},
        help_text="Correlativo generado por el sistema (p. ej. PED-000001).",
    )
    cliente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="cliente",
        on_delete=models.PROTECT,
        related_name="pedidos",
    )
    direccion_envio = models.TextField(
        "dirección de envío",
        help_text="Dirección declarada por el cliente para la entrega del pedido.",
    )
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.PENDIENTE,
        db_index=True,
    )
    observacion = models.TextField("observación", blank=True)

    class Meta:
        verbose_name = "pedido"
        verbose_name_plural = "pedidos"
        ordering = ["-creado_en", "-id"]
        indexes = [
            models.Index(
                fields=["cliente", "-creado_en"],
                name="ix_pedido_cliente_fecha",
            ),
            models.Index(
                fields=["estado", "-creado_en"],
                name="ix_pedido_estado_fecha",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(estado__in=EstadoPedido.values),
                name="ck_comercio_pedido_estado_valido",
                violation_error_message="El estado del pedido no es válido.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.numero} · {self.cliente} · {self.get_estado_display()}"

    @property
    def pendiente_de_pago(self) -> bool:
        """Indica si el pedido aún no fue verificado por el área de ventas."""
        return self.estado == self.Estado.PENDIENTE


class SecuenciaPedido(models.Model):
    """Contador correlativo de pedidos web.

    El servicio de checkout toma la fila con `select_for_update()` y la
    incrementa dentro de la misma transacción que crea el pedido. Así dos
    clientes que confirman al mismo tiempo no reciben el mismo número.
    """

    tipo_documento = models.CharField(
        "tipo de documento",
        max_length=20,
        unique=True,
        default="PEDIDO",
    )
    ultimo_numero = models.PositiveIntegerField("último número emitido", default=0)

    class Meta:
        verbose_name = "secuencia de pedidos"
        verbose_name_plural = "secuencias de pedidos"
        ordering = ["tipo_documento"]

    def __str__(self) -> str:
        return f"{self.tipo_documento} · último {self.ultimo_numero}"
