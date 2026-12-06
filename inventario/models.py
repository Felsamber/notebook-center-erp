"""Modelos del módulo de Inventario y Almacenes (Sprint 1).

Diseño derivado de AGENTS.md:

* **Sin lógica de negocio en los modelos.** Aquí solo se declaran estructura,
  tipos, relaciones e invariantes de base de datos. Todo cálculo de existencias,
  reservas o ajustes vive en `inventario.services`.
* **Invariantes en la base de datos.** Las existencias nunca pueden ser
  negativas, las reservas nunca pueden superar el stock físico y un producto
  serializado no puede declararse sin trazabilidad unitaria. Estas reglas se
  implementan con `CheckConstraint`, por lo que PostgreSQL las rechaza incluso
  si alguien escribe directamente en la base de datos.
* **Trazabilidad unitaria.** `ItemSerializado.numero_serie` es único a nivel
  de base de datos (`unique=True`), tal como exige el control individual de
  equipos.
* **Inmutabilidad.** `MovimientoInventario` es un libro (kardex) append-only:
  una vez registrado, no se edita ni se elimina físicamente. El costo unitario
  se captura al crear el asiento cuando fue verificado; los históricos sin
  respaldo quedan nulos hasta su carga controlada.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

from core.exceptions import RegistroInmutable
from core.models import TimeStampedModel


class Categoria(TimeStampedModel):
    """Categoría comercial del catálogo (permite jerarquías de un nivel o más)."""

    nombre = models.CharField("nombre", max_length=120)
    descripcion = models.TextField("descripción", blank=True)
    padre = models.ForeignKey(
        "self",
        verbose_name="categoría padre",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="subcategorias",
    )
    activo = models.BooleanField("activa", default=True)

    class Meta:
        verbose_name = "categoría"
        verbose_name_plural = "categorías"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                Lower("nombre"),
                name="uq_inventario_categoria_nombre",
                violation_error_message="Ya existe una categoría con ese nombre.",
            ),
        ]

    def __str__(self) -> str:
        return self.nombre


class Marca(TimeStampedModel):
    """Fabricante o marca del producto."""

    nombre = models.CharField("nombre", max_length=120)
    sitio_web = models.URLField("sitio web", blank=True)
    activo = models.BooleanField("activa", default=True)

    class Meta:
        verbose_name = "marca"
        verbose_name_plural = "marcas"
        ordering = ["nombre"]
        constraints = [
            models.UniqueConstraint(
                Lower("nombre"),
                name="uq_inventario_marca_nombre",
                violation_error_message="Ya existe una marca con ese nombre.",
            ),
        ]

    def __str__(self) -> str:
        return self.nombre


class Almacen(TimeStampedModel):
    """Ubicación física donde se resguarda el inventario."""

    codigo = models.CharField("código", max_length=20, unique=True)
    nombre = models.CharField("nombre", max_length=120)
    direccion = models.CharField("dirección", max_length=255, blank=True)
    es_principal = models.BooleanField(
        "almacén principal",
        default=False,
        help_text="Solo puede existir un almacén principal en el sistema.",
    )
    activo = models.BooleanField("activo", default=True)

    class Meta:
        verbose_name = "almacén"
        verbose_name_plural = "almacenes"
        ordering = ["nombre"]
        constraints = [
            # Índice único parcial: garantiza un solo almacén principal.
            models.UniqueConstraint(
                fields=["es_principal"],
                condition=Q(es_principal=True),
                name="uq_inventario_almacen_principal",
                violation_error_message="Ya existe un almacén marcado como principal.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.codigo} · {self.nombre}"


class Producto(TimeStampedModel):
    """Artículo del catálogo único compartido por el ERP y la tienda web.

    `existencias` representa el stock físico total. Para productos serializados
    debe coincidir con la cantidad de `ItemSerializado` en estado disponible;
    esa sincronización es responsabilidad de la capa de servicios, nunca de las
    vistas ni del administrador de Django.
    """

    sku = models.CharField(
        "SKU",
        max_length=64,
        unique=True,
        help_text="Código interno único del producto (Stock Keeping Unit).",
    )
    nombre = models.CharField("nombre", max_length=200, db_index=True)
    descripcion = models.TextField("descripción", blank=True)

    categoria = models.ForeignKey(
        Categoria,
        verbose_name="categoría",
        on_delete=models.PROTECT,
        related_name="productos",
    )
    marca = models.ForeignKey(
        Marca,
        verbose_name="marca",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="productos",
    )

    es_serializado = models.BooleanField(
        "control por número de serie",
        default=False,
        help_text=(
            "Actívelo para equipos (laptops, PC, monitores) que deben rastrearse "
            "individualmente mediante un número de serie único."
        ),
    )

    existencias = models.PositiveIntegerField(
        "existencias",
        default=0,
        validators=[MinValueValidator(0)],
        help_text="Unidades físicas disponibles en almacén.",
    )
    existencias_reservadas = models.PositiveIntegerField(
        "existencias reservadas",
        default=0,
        validators=[MinValueValidator(0)],
        help_text=(
            "Unidades comprometidas por pedidos web pendientes de pago (TTL). "
            "No descuentan el stock físico hasta confirmar el pago."
        ),
    )
    stock_minimo = models.PositiveIntegerField(
        "stock mínimo",
        default=0,
        help_text="Umbral para generar alertas de reposición.",
    )

    precio_costo = models.DecimalField(
        "precio de costo",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    precio_venta = models.DecimalField(
        "precio de venta",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    activo = models.BooleanField("activo", default=True)
    publicado_web = models.BooleanField(
        "publicado en la tienda web",
        default=False,
        help_text="Determina si el producto es visible en el canal de comercio electrónico.",
    )

    class Meta:
        verbose_name = "producto"
        verbose_name_plural = "productos"
        ordering = ["nombre"]
        indexes = [
            models.Index(fields=["es_serializado", "activo"], name="ix_prod_serializado_activo"),
            models.Index(fields=["categoria", "activo"], name="ix_prod_categoria_activo"),
        ]
        constraints = [
            # Regla obligatoria: las existencias jamás pueden ser negativas.
            models.CheckConstraint(
                condition=Q(existencias__gte=0),
                name="ck_inventario_producto_existencias_no_negativas",
                violation_error_message="Las existencias de un producto no pueden ser negativas.",
            ),
            models.CheckConstraint(
                condition=Q(existencias_reservadas__gte=0),
                name="ck_inventario_producto_reservadas_no_negativas",
                violation_error_message="Las existencias reservadas no pueden ser negativas.",
            ),
            # No se puede reservar más de lo que físicamente existe.
            models.CheckConstraint(
                condition=Q(existencias_reservadas__lte=F("existencias")),
                name="ck_inventario_producto_reservadas_lte_existencias",
                violation_error_message=(
                    "Las existencias reservadas no pueden superar las existencias físicas."
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"{self.sku} · {self.nombre}"

    @property
    def disponibles(self) -> int:
        """Unidades libres para una nueva venta (físicas menos reservadas)."""
        return self.existencias - self.existencias_reservadas

    @property
    def bajo_stock(self) -> bool:
        """Indica si el producto alcanzó o está por debajo del stock mínimo."""
        return self.existencias <= self.stock_minimo


class EstadoItem(models.TextChoices):
    """Estados posibles de una unidad física serializada.

    Se declara a nivel de módulo para poder referenciarlo desde `Meta.constraints`
    (el cuerpo de `Meta` no ve el espacio de nombres de la clase contenedora).
    """

    DISPONIBLE = "DISPONIBLE", "Disponible"
    RESERVADO = "RESERVADO", "Reservado"
    VENDIDO = "VENDIDO", "Vendido"
    EN_SERVICIO = "EN_SERVICIO", "En servicio técnico"
    BAJA = "BAJA", "Dado de baja"


class ItemSerializado(TimeStampedModel):
    """Unidad física individual de un producto serializado.

    El número de serie es único en toda la base de datos. Garantías y órdenes
    de servicio técnico deberán referenciar esta entidad y la venta de origen
    (se incorporarán en sus respectivos sprints).
    """

    Estado = EstadoItem

    numero_serie = models.CharField(
        "número de serie",
        max_length=120,
        unique=True,
        error_messages={"unique": "Este número de serie ya está registrado en el sistema."},
        help_text="Identificador único del fabricante para esta unidad.",
    )
    producto = models.ForeignKey(
        Producto,
        verbose_name="producto",
        on_delete=models.PROTECT,
        related_name="items_serializados",
        limit_choices_to={"es_serializado": True},
    )
    almacen = models.ForeignKey(
        Almacen,
        verbose_name="almacén",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="items_serializados",
    )
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.DISPONIBLE,
        db_index=True,
    )
    costo_adquisicion = models.DecimalField(
        "costo de adquisición",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    fecha_ingreso = models.DateField(
        "fecha de ingreso",
        default=timezone.localdate,
        db_index=True,
    )
    observaciones = models.TextField("observaciones", blank=True)

    class Meta:
        verbose_name = "ítem serializado"
        verbose_name_plural = "ítems serializados"
        ordering = ["producto", "numero_serie"]
        indexes = [
            models.Index(fields=["producto", "estado"], name="ix_item_producto_estado"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(estado__in=EstadoItem.values),
                name="ck_inventario_item_estado_valido",
                violation_error_message="El estado del ítem serializado no es válido.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.numero_serie} ({self.get_estado_display()})"

    @property
    def disponible(self) -> bool:
        """Indica si la unidad puede asignarse a una nueva venta."""
        return self.estado == self.Estado.DISPONIBLE


class MovimientoInventarioQuerySet(models.QuerySet):
    """Conjunto de consultas que bloquea modificaciones y borrados masivos."""

    def update(self, **kwargs):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Los movimientos de inventario son inmutables: registre un movimiento "
            "de ajuste complementario en lugar de modificar el historial."
        )

    def delete(self):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Los movimientos de inventario no se eliminan físicamente; registre "
            "una anulación mediante un nuevo movimiento."
        )


class MovimientoInventario(models.Model):
    """Asiento del kardex: bitácora inmutable de toda variación de existencias.

    Cada fila conserva el stock anterior, la variación aplicada y el stock
    resultante, además del usuario, la fecha/hora del servidor y la IP del
    operador, según las bitácoras obligatorias de AGENTS.md.
    """

    class Tipo(models.TextChoices):
        ENTRADA_COMPRA = "ENTRADA_COMPRA", "Entrada por compra"
        ENTRADA_AJUSTE = "ENTRADA_AJUSTE", "Entrada por ajuste positivo"
        ENTRADA_DEVOLUCION = "ENTRADA_DEVOLUCION", "Entrada por devolución"
        SALIDA_VENTA = "SALIDA_VENTA", "Salida por venta"
        SALIDA_AJUSTE = "SALIDA_AJUSTE", "Salida por ajuste negativo"
        SALIDA_BAJA = "SALIDA_BAJA", "Salida por baja o merma"
        SALIDA_SERVICIO = "SALIDA_SERVICIO", "Salida por servicio técnico"

    producto = models.ForeignKey(
        Producto,
        verbose_name="producto",
        on_delete=models.PROTECT,
        related_name="movimientos",
    )
    item_serializado = models.ForeignKey(
        ItemSerializado,
        verbose_name="ítem serializado",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimientos",
        help_text="Se completa únicamente cuando el movimiento afecta una unidad concreta.",
    )
    tipo = models.CharField("tipo de movimiento", max_length=20, choices=Tipo.choices, db_index=True)

    delta = models.IntegerField(
        "variación",
        help_text="Cambio aplicado: positivo para ingresos, negativo para egresos. Nunca cero.",
    )
    stock_anterior = models.PositiveIntegerField("stock anterior")
    stock_resultante = models.PositiveIntegerField("stock resultante")
    costo_unitario = models.DecimalField(
        "costo unitario histórico",
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text=(
            "Costo de adquisición o valoración aplicado a cada unidad en este "
            "asiento. Nulo cuando el dato histórico aún no fue verificado."
        ),
    )

    referencia = models.CharField(
        "referencia documental",
        max_length=100,
        blank=True,
        help_text="Número de compra, factura, pedido o acta que respalda el movimiento.",
    )
    observacion = models.TextField("observación", blank=True)

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario responsable",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="movimientos_inventario",
        help_text="Se deja vacío solo en procesos automáticos del sistema.",
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
        help_text="IP del cliente u operador que originó el movimiento.",
    )
    creado_en = models.DateTimeField(
        "registrado en",
        auto_now_add=True,
        db_index=True,
        help_text="Fecha y hora exacta del servidor al registrar el asiento.",
    )

    objects = MovimientoInventarioQuerySet.as_manager()

    class Meta:
        verbose_name = "movimiento de inventario"
        verbose_name_plural = "movimientos de inventario"
        ordering = ["-creado_en", "-id"]
        indexes = [
            models.Index(fields=["producto", "-creado_en"], name="ix_mov_producto_fecha"),
            models.Index(fields=["tipo", "-creado_en"], name="ix_mov_tipo_fecha"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~Q(delta=0),
                name="ck_inventario_movimiento_delta_no_cero",
                violation_error_message="La variación de un movimiento no puede ser cero.",
            ),
            # El kardex debe ser aritméticamente consistente a nivel de base de datos.
            models.CheckConstraint(
                condition=Q(stock_resultante=F("stock_anterior") + F("delta")),
                name="ck_inventario_movimiento_ecuacion_kardex",
                violation_error_message=(
                    "El stock resultante debe ser igual al stock anterior más la variación."
                ),
            ),
            models.CheckConstraint(
                condition=Q(costo_unitario__isnull=True)
                | Q(costo_unitario__gte=0),
                name="ck_inventario_movimiento_costo_no_negativo",
                violation_error_message="El costo unitario no puede ser negativo.",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_tipo_display()} · {self.producto.sku} · {self.delta:+d}"

    def save(self, *args, **kwargs):
        """Permite solo inserciones; rechaza cualquier modificación posterior."""
        if not self._state.adding:
            raise RegistroInmutable(
                "Un movimiento de inventario ya registrado no puede modificarse. "
                "Genere un movimiento complementario de ajuste."
            )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Bloquea el borrado físico del asiento contable de inventario."""
        raise RegistroInmutable(
            "Los movimientos de inventario no se eliminan físicamente."
        )


class EstadoReserva(models.TextChoices):
    """Ciclo de vida de una reserva temporal de stock.

    Se declara a nivel de módulo para poder referenciarlo desde
    `Reserva.Meta.constraints`.
    """

    ACTIVA = "ACTIVA", "Activa (pendiente de pago)"
    CONFIRMADA = "CONFIRMADA", "Confirmada (pago verificado)"
    LIBERADA = "LIBERADA", "Liberada manualmente"
    EXPIRADA = "EXPIRADA", "Expirada por TTL"
    CANCELADA = "CANCELADA", "Cancelada"


class Reserva(TimeStampedModel):
    """Retención temporal de stock generada por un pedido web.

    Regla de negocio (AGENTS.md): un pedido web **no descuenta** el stock
    definitivo al generarse. Retiene unidades mediante esta entidad hasta que
    ventas verifica el pago; si el TTL vence antes, el proceso programado
    libera la retención con `inventario.services.liberar_reserva_expirada`.

    La reserva no altera `Producto.existencias` (stock físico), solo
    `Producto.existencias_reservadas`. Por eso no genera asientos en el kardex.
    """

    Estado = EstadoReserva

    producto = models.ForeignKey(
        Producto,
        verbose_name="producto",
        on_delete=models.PROTECT,
        related_name="reservas",
    )
    cliente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="cliente",
        on_delete=models.PROTECT,
        related_name="reservas",
    )
    cantidad = models.PositiveIntegerField(
        "cantidad reservada",
        validators=[MinValueValidator(1)],
    )
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.ACTIVA,
        db_index=True,
    )
    expira_en = models.DateTimeField(
        "expira en",
        db_index=True,
        help_text="Momento exacto en que la reserva deja de ser válida (TTL).",
    )
    resuelta_en = models.DateTimeField(
        "resuelta en",
        null=True,
        blank=True,
        help_text="Momento en que la reserva salió del estado activo.",
    )
    observacion = models.TextField("observación", blank=True)

    items_serializados = models.ManyToManyField(
        ItemSerializado,
        verbose_name="ítems serializados",
        blank=True,
        related_name="reservas",
        help_text="Unidades concretas retenidas cuando el producto es serializado.",
    )
    pedido = models.ForeignKey(
        "comercio_electronico.Pedido",
        verbose_name="pedido web",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reservas",
        help_text=(
            "Pedido que agrupa esta reserva. Nulo cuando la reserva se creó "
            "desde el mostrador o antes de existir la cabecera web."
        ),
    )

    class Meta:
        verbose_name = "reserva de stock"
        verbose_name_plural = "reservas de stock"
        ordering = ["-creado_en"]
        indexes = [
            # Índice para el proceso programado que libera reservas vencidas.
            models.Index(fields=["estado", "expira_en"], name="ix_reserva_estado_expira"),
            models.Index(fields=["cliente", "-creado_en"], name="ix_reserva_cliente_fecha"),
            models.Index(fields=["pedido", "estado"], name="ix_reserva_pedido_estado"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(cantidad__gte=1),
                name="ck_inventario_reserva_cantidad_positiva",
                violation_error_message="Una reserva debe retener al menos una unidad.",
            ),
            models.CheckConstraint(
                condition=Q(estado__in=EstadoReserva.values),
                name="ck_inventario_reserva_estado_valido",
                violation_error_message="El estado de la reserva no es válido.",
            ),
        ]

    def __str__(self) -> str:
        return f"Reserva #{self.pk} · {self.producto.sku} · {self.cantidad} u. ({self.get_estado_display()})"

    @property
    def vigente(self) -> bool:
        """Indica si la reserva aún retiene stock válidamente."""
        return self.estado == self.Estado.ACTIVA and self.expira_en > timezone.now()
