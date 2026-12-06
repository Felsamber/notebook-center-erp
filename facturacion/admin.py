"""Administración del módulo de facturación.

Las facturas y los eventos de contingencia se muestran en **solo lectura**:
se crean exclusivamente desde `facturacion.services`, nunca editando el panel.
"""

from django.contrib import admin

from .models import EventoContingencia, Factura, SecuenciaFactura


@admin.register(Factura)
class FacturaAdmin(admin.ModelAdmin):
    """Documento fiscal inmutable: sin alta, edición ni borrado manual."""

    list_display = (
        "numero",
        "fecha_emision",
        "razon_social_cliente",
        "nit_cliente",
        "producto_sku",
        "cantidad",
        "importe_total",
        "estado",
        "codigo_recepcion",
    )
    list_filter = ("estado", "modalidad", "fecha_emision", "sucursal", "punto_venta")
    search_fields = (
        "numero",
        "cuf",
        "nit_cliente",
        "razon_social_cliente",
        "producto_sku",
        "producto_nombre",
    )
    list_select_related = ("reserva", "evento_contingencia", "emitida_por")
    date_hierarchy = "fecha_emision"
    readonly_fields = tuple(field.name for field in Factura._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(EventoContingencia)
class EventoContingenciaAdmin(admin.ModelAdmin):
    """Eventos de corte con el SIN: solo lectura; se cierran por servicio."""

    list_display = ("id", "iniciado_en", "finalizado_en", "abierto", "motivo", "usuario")
    list_filter = ("abierto", "iniciado_en")
    search_fields = ("motivo",)
    list_select_related = ("usuario",)
    date_hierarchy = "iniciado_en"
    readonly_fields = tuple(field.name for field in EventoContingencia._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(SecuenciaFactura)
class SecuenciaFacturaAdmin(admin.ModelAdmin):
    """Contadores correlativos: visibles para auditoría, no editables."""

    list_display = ("sucursal", "punto_venta", "tipo_documento", "ultimo_numero")
    list_filter = ("sucursal", "punto_venta", "tipo_documento")
    readonly_fields = ("sucursal", "punto_venta", "tipo_documento", "ultimo_numero")

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
