"""Modelos del módulo de facturación electrónica en línea (SIN - Bolivia).

Este módulo **no contiene lógica de negocio**: solo declara la estructura
fiscal, las instantáneas comerciales y las invariantes de base de datos. La
orquestación (confirmar stock, generar XML, firmar, enviar al SIN y decidir la
contingencia) vive en `facturacion.services`.

Decisiones relevantes:

* **Factura como instantánea inmutable.** Al emitirse, la factura copia los
  datos del emisor, del cliente, del producto y los importes. Si mañana cambia
  el precio del producto o la razón social del emisor, el documento histórico
  no se altera. `save()` rechaza cambios en esos campos y `delete()` está
  bloqueado.
* **Una factura por reserva.** `reserva` es `OneToOneField`: la base de datos
  impide facturar dos veces la misma venta.
* **Contingencia fuera de línea.** Si el SIN no responde, la factura se guarda
  en estado `CONTINGENCIA_FUERA_DE_LINEA` vinculada a un `EventoContingencia`
  que registra el inicio y el fin del corte (RND N.° 102100000011).
* **Correlativo transaccional.** `SecuenciaFactura` se bloquea con
  `select_for_update()` desde el servicio para que dos cajas no repitan número.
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


class EstadoFactura(models.TextChoices):
    """Estado fiscal en el que se encuentra una factura."""

    EMITIDA = "EMITIDA", "Emitida en línea"
    CONTINGENCIA_FUERA_DE_LINEA = (
        "CONTINGENCIA_FUERA_DE_LINEA",
        "Contingencia fuera de línea",
    )
    ANULADA = "ANULADA", "Anulada"


class ModalidadFactura(models.TextChoices):
    """Modalidad de facturación según el catálogo del SIN."""

    ELECTRONICA_EN_LINEA = "ELECTRONICA_EN_LINEA", "Electrónica en línea"
    COMPUTARIZADA_EN_LINEA = "COMPUTARIZADA_EN_LINEA", "Computarizada en línea"
    PREVALORADA = "PREVALORADA", "Prevalorada"


class EventoContingencia(TimeStampedModel):
    """Periodo durante el cual el punto de venta operó sin conexión al SIN.

    La RND N.° 102100000011 exige registrar el inicio y el fin del evento de
    corte para reenviar después, en bloque, las facturas emitidas fuera de
    línea. Mientras exista un evento abierto, las nuevas facturas de
    contingencia se agrupan en él.

    Solo puede existir **un evento abierto** a la vez: se garantiza con un
    índice único parcial sobre `abierto=True`.
    """

    iniciado_en = models.DateTimeField(
        "iniciado en",
        default=timezone.now,
        db_index=True,
        help_text="Marca de tiempo del servidor al detectar el corte con el SIN.",
    )
    finalizado_en = models.DateTimeField(
        "finalizado en",
        null=True,
        blank=True,
        db_index=True,
        help_text="Marca de tiempo del servidor cuando se restableció la conexión.",
    )
    abierto = models.BooleanField(
        "evento abierto",
        default=True,
        db_index=True,
        help_text="Verdadero mientras el punto de venta siga en contingencia.",
    )
    motivo = models.CharField(
        "motivo",
        max_length=255,
        help_text="Descripción del fallo o corte que originó la contingencia.",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="usuario que detectó el corte",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="eventos_contingencia",
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
    )

    class Meta:
        verbose_name = "evento de contingencia"
        verbose_name_plural = "eventos de contingencia"
        ordering = ["-iniciado_en", "-id"]
        indexes = [
            models.Index(fields=["abierto", "-iniciado_en"], name="ix_evento_abierto_fecha"),
        ]
        constraints = [
            # Un solo evento abierto en todo el sistema.
            models.UniqueConstraint(
                fields=["abierto"],
                condition=Q(abierto=True),
                name="uq_facturacion_evento_abierto",
                violation_error_message="Ya existe un evento de contingencia abierto.",
            ),
            # El cierre no puede ser anterior al inicio.
            models.CheckConstraint(
                condition=Q(finalizado_en__isnull=True)
                | Q(finalizado_en__gte=F("iniciado_en")),
                name="ck_facturacion_evento_fin_posterior",
                violation_error_message=(
                    "El fin del evento de contingencia no puede ser anterior a su inicio."
                ),
            ),
            # `abierto` y `finalizado_en` deben contar la misma historia.
            models.CheckConstraint(
                condition=(
                    Q(abierto=True, finalizado_en__isnull=True)
                    | Q(abierto=False, finalizado_en__isnull=False)
                ),
                name="ck_facturacion_evento_cierre_coherente",
                violation_error_message=(
                    "Un evento abierto no puede tener fecha de fin y uno cerrado debe tenerla."
                ),
            ),
        ]

    def __str__(self) -> str:
        estado = "abierto" if self.abierto else "cerrado"
        return f"Contingencia #{self.pk} · {estado} · {self.iniciado_en:%Y-%m-%d %H:%M}"

    def save(self, *args, **kwargs):
        """Protege el inicio y el motivo; solo permite cerrar el evento."""
        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            if (
                self.iniciado_en != anterior.iniciado_en
                or self.motivo != anterior.motivo
                or self.usuario_id != anterior.usuario_id
                or self.ip_address != anterior.ip_address
            ):
                raise RegistroInmutable(
                    "El inicio y el motivo de un evento de contingencia no pueden "
                    "modificarse; solo se permite registrar su cierre."
                )
        return super().save(*args, **kwargs)


class SecuenciaFactura(models.Model):
    """Contador correlativo de facturas por sucursal y punto de venta.

    El servicio toma la fila con `select_for_update()` y la incrementa dentro
    de la misma transacción que crea la factura. Así dos cajas concurrentes no
    obtienen el mismo número.
    """

    sucursal = models.PositiveSmallIntegerField("código de sucursal", default=0)
    punto_venta = models.PositiveSmallIntegerField("código de punto de venta", default=0)
    tipo_documento = models.CharField("tipo de documento", max_length=20, default="FACTURA")
    ultimo_numero = models.PositiveIntegerField("último número emitido", default=0)

    class Meta:
        verbose_name = "secuencia de facturación"
        verbose_name_plural = "secuencias de facturación"
        ordering = ["sucursal", "punto_venta", "tipo_documento"]
        constraints = [
            models.UniqueConstraint(
                fields=["sucursal", "punto_venta", "tipo_documento"],
                name="uq_facturacion_secuencia_canal",
                violation_error_message="Ya existe una secuencia para ese canal de facturación.",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.tipo_documento} · sucursal {self.sucursal} · "
            f"punto {self.punto_venta} · último {self.ultimo_numero}"
        )


class FacturaQuerySet(models.QuerySet):
    """Bloquea la edición y el borrado masivos de facturas históricas."""

    def update(self, **kwargs):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las facturas son documentos históricos inmutables: use los servicios "
            "de facturación para registrar una anulación o un reenvío."
        )

    def delete(self):  # noqa: D102 - mensaje explícito
        raise RegistroInmutable(
            "Las facturas no se eliminan físicamente; deben anularse mediante un "
            "documento complementario."
        )


class Factura(TimeStampedModel):
    """Factura electrónica en línea emitida a partir de una reserva confirmada.

    Contiene una **instantánea** de los datos comerciales y fiscales. Los campos
    de identidad (número, CUF, cliente, importes y XML) son inmutables una vez
    creada la fila; solo se admite cambiar el estado, el código de recepción del
    SIN y la referencia al evento de contingencia.
    """

    #: Campos que no pueden modificarse después de crear la factura.
    CAMPOS_INMUTABLES = (
        "reserva_id",
        "numero",
        "cuf",
        "cufd",
        "fecha_emision",
        "modalidad",
        "sucursal",
        "punto_venta",
        "nit_emisor",
        "razon_social_emisor",
        "nit_cliente",
        "razon_social_cliente",
        "codigo_tipo_documento_cliente",
        "complemento_cliente",
        "email_cliente",
        "producto_sku",
        "producto_nombre",
        "cantidad",
        "precio_unitario",
        "descuento",
        "importe_total",
        "importe_base_credito_fiscal",
        "importe_iva",
        "tasa_iva",
        "xml_generado",
        "hash_xml",
        "emitida_por_id",
    )

    reserva = models.OneToOneField(
        "inventario.Reserva",
        verbose_name="reserva de origen",
        on_delete=models.PROTECT,
        related_name="factura",
        help_text="Venta consolidada que da origen al documento fiscal.",
    )

    numero = models.PositiveIntegerField(
        "número de factura",
        validators=[MinValueValidator(1)],
    )
    cuf = models.CharField(
        "CUF",
        max_length=64,
        unique=True,
        help_text="Código Único de Factura. En esta etapa es un valor provisional.",
    )
    cufd = models.CharField(
        "CUFD",
        max_length=64,
        blank=True,
        help_text="Código Único de Facturación Diaria entregado por el SIN.",
    )
    codigo_recepcion = models.CharField(
        "código de recepción del SIN",
        max_length=64,
        blank=True,
    )
    estado = models.CharField(
        "estado",
        max_length=40,
        choices=EstadoFactura.choices,
        default=EstadoFactura.EMITIDA,
        db_index=True,
    )
    fecha_emision = models.DateTimeField(
        "fecha de emisión",
        default=timezone.now,
        db_index=True,
    )
    modalidad = models.CharField(
        "modalidad",
        max_length=30,
        choices=ModalidadFactura.choices,
        default=ModalidadFactura.ELECTRONICA_EN_LINEA,
    )
    sucursal = models.PositiveSmallIntegerField("código de sucursal", default=0)
    punto_venta = models.PositiveSmallIntegerField("código de punto de venta", default=0)

    # --- Instantánea del emisor -------------------------------------------
    nit_emisor = models.CharField("NIT del emisor", max_length=20)
    razon_social_emisor = models.CharField("razón social del emisor", max_length=200)

    # --- Instantánea del cliente ------------------------------------------
    nit_cliente = models.CharField("NIT/documento del cliente", max_length=20)
    razon_social_cliente = models.CharField("razón social del cliente", max_length=200)
    codigo_tipo_documento_cliente = models.CharField(
        "código de tipo de documento",
        max_length=2,
        help_text="Catálogo del SIN: 1=NIT, 2=CI, 3=CEX, 4=PAS, 5=OD.",
    )
    complemento_cliente = models.CharField(
        "complemento del documento",
        max_length=2,
        blank=True,
    )
    email_cliente = models.EmailField("correo del cliente", blank=True)

    # --- Instantánea del detalle ------------------------------------------
    producto_sku = models.CharField("SKU del producto", max_length=64)
    producto_nombre = models.CharField("descripción del producto", max_length=200)
    cantidad = models.PositiveIntegerField(
        "cantidad",
        validators=[MinValueValidator(1)],
    )
    precio_unitario = models.DecimalField(
        "precio unitario",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    descuento = models.DecimalField(
        "descuento",
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    importe_total = models.DecimalField(
        "importe total",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    importe_base_credito_fiscal = models.DecimalField(
        "importe base crédito fiscal",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    importe_iva = models.DecimalField(
        "importe IVA",
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    tasa_iva = models.DecimalField(
        "tasa de IVA (%)",
        max_digits=5,
        decimal_places=2,
        default=Decimal("13.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )

    # --- Artefactos fiscales ----------------------------------------------
    xml_generado = models.TextField(
        "XML fiscal",
        help_text="Documento XML firmado (o provisional) enviado al SIN.",
    )
    hash_xml = models.CharField("hash SHA-256 del XML", max_length=64)
    evento_contingencia = models.ForeignKey(
        EventoContingencia,
        verbose_name="evento de contingencia",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="facturas",
    )
    contingencia_iniciada_en = models.DateTimeField(
        "contingencia iniciada en",
        null=True,
        blank=True,
        help_text="Copia de la marca de inicio del evento para consultas rápidas.",
    )

    # --- Auditoría ---------------------------------------------------------
    emitida_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="emitida por",
        on_delete=models.PROTECT,
        related_name="facturas_emitidas",
    )
    ip_address = models.GenericIPAddressField(
        "dirección IP",
        null=True,
        blank=True,
        unpack_ipv4=True,
    )
    observacion = models.TextField("observación", blank=True)

    objects = FacturaQuerySet.as_manager()

    class Meta:
        verbose_name = "factura"
        verbose_name_plural = "facturas"
        ordering = ["-fecha_emision", "-numero"]
        indexes = [
            models.Index(fields=["estado", "-fecha_emision"], name="ix_factura_estado_fecha"),
            models.Index(fields=["nit_cliente"], name="ix_factura_nit_cliente"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["sucursal", "punto_venta", "numero"],
                name="uq_facturacion_factura_correlativo",
                violation_error_message=(
                    "Ya existe una factura con ese número en la misma sucursal y punto de venta."
                ),
            ),
            models.CheckConstraint(
                condition=Q(cantidad__gte=1),
                name="ck_facturacion_factura_cantidad_positiva",
                violation_error_message="Una factura debe detallar al menos una unidad.",
            ),
            models.CheckConstraint(
                condition=Q(importe_total__gte=0),
                name="ck_facturacion_factura_total_no_negativo",
                violation_error_message="El importe total de la factura no puede ser negativo.",
            ),
            models.CheckConstraint(
                condition=Q(importe_iva__gte=0),
                name="ck_facturacion_factura_iva_no_negativo",
                violation_error_message="El IVA de la factura no puede ser negativo.",
            ),
            models.CheckConstraint(
                condition=Q(importe_base_credito_fiscal__gte=0),
                name="ck_facturacion_factura_base_no_negativa",
                violation_error_message="La base crédito fiscal no puede ser negativa.",
            ),
            # Una factura en contingencia debe estar vinculada a su evento y a su inicio.
            models.CheckConstraint(
                condition=(
                    ~Q(estado=EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA)
                    | (
                        Q(evento_contingencia__isnull=False)
                        & Q(contingencia_iniciada_en__isnull=False)
                    )
                ),
                name="ck_facturacion_contingencia_con_evento",
                violation_error_message=(
                    "Una factura en contingencia debe registrar el evento y la marca de inicio."
                ),
            ),
        ]

    def __str__(self) -> str:
        return f"Factura #{self.numero} · {self.razon_social_cliente} · {self.importe_total}"

    @property
    def en_contingencia(self) -> bool:
        """Indica si la factura espera reenvío al SIN."""
        return self.estado == EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA

    def save(self, *args, **kwargs):
        """Permite crear y cambiar solo estado/auditoría; bloquea el resto."""
        if not self._state.adding:
            anterior = type(self).objects.get(pk=self.pk)
            for campo in self.CAMPOS_INMUTABLES:
                if getattr(self, campo) != getattr(anterior, campo):
                    raise RegistroInmutable(
                        "Una factura emitida no puede modificarse en sus datos "
                        f"fiscales o comerciales (campo «{campo}»). Registre una "
                        "anulación o un documento complementario."
                    )
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        """Bloquea el borrado físico del documento fiscal."""
        raise RegistroInmutable(
            "Las facturas no se eliminan físicamente; deben anularse con un "
            "documento complementario."
        )
