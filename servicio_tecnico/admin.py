"""Administración del módulo de servicio técnico y garantías.

Las órdenes y los consumos se crean exclusivamente desde
`servicio_tecnico.services`; en el panel se muestran en **solo lectura**. Las
garantías pueden registrarse desde el panel mientras no exista el servicio de
venta que las genere automáticamente, pero una vez creadas quedan protegidas
por las guardas del modelo.
"""

from django.contrib import admin

from .models import ConsumoRepuesto, Garantia, OrdenServicio


@admin.register(Garantia)
class GarantiaAdmin(admin.ModelAdmin):
    """Garantías: alta controlada y edición posterior bloqueada."""

    list_display = (
        "id",
        "item_serializado",
        "factura",
        "fecha_inicio",
        "fecha_fin",
        "estado",
    )
    list_filter = ("estado", "fecha_inicio", "fecha_fin")
    search_fields = (
        "item_serializado__numero_serie",
        "factura__numero",
        "factura__razon_social_cliente",
    )
    list_select_related = ("item_serializado", "factura")
    date_hierarchy = "fecha_inicio"

    def get_readonly_fields(self, request, obj=None):
        if obj is None:
            return ("creado_en", "actualizado_en")
        return tuple(field.name for field in Garantia._meta.fields)

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(OrdenServicio)
class OrdenServicioAdmin(admin.ModelAdmin):
    """Órdenes de servicio: se abren y avanzan solo desde los servicios."""

    list_display = (
        "numero",
        "item_serializado",
        "cliente",
        "tecnico",
        "estado",
        "garantia",
        "fecha_recepcion",
    )
    list_filter = ("estado", "fecha_recepcion", "garantia__estado")
    search_fields = (
        "numero",
        "item_serializado__numero_serie",
        "cliente__username",
        "falla_reportada",
    )
    list_select_related = ("item_serializado", "cliente", "tecnico", "garantia")
    date_hierarchy = "fecha_recepcion"
    readonly_fields = tuple(field.name for field in OrdenServicio._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(ConsumoRepuesto)
class ConsumoRepuestoAdmin(admin.ModelAdmin):
    """Consumos de repuestos: asientos históricos de solo lectura."""

    list_display = (
        "orden_servicio",
        "producto",
        "cantidad",
        "costo_unitario",
        "movimiento_inventario",
        "registrado_por",
        "creado_en",
    )
    list_filter = ("creado_en", "producto__categoria")
    search_fields = (
        "orden_servicio__numero",
        "producto__sku",
        "producto__nombre",
    )
    list_select_related = (
        "orden_servicio",
        "producto",
        "movimiento_inventario",
        "registrado_por",
    )
    date_hierarchy = "creado_en"
    readonly_fields = tuple(field.name for field in ConsumoRepuesto._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
