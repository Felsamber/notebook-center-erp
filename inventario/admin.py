"""Administración del módulo de inventario.

Las existencias se muestran en modo lectura: cualquier variación debe pasar
por `inventario.services`, nunca por edición directa en el panel.
"""

from django.contrib import admin

from .models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
    Reserva,
)


@admin.register(Categoria)
class CategoriaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "padre", "activo", "creado_en")
    list_filter = ("activo", "padre")
    search_fields = ("nombre",)
    readonly_fields = ("creado_en", "actualizado_en")


@admin.register(Marca)
class MarcaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "sitio_web", "activo")
    list_filter = ("activo",)
    search_fields = ("nombre",)
    readonly_fields = ("creado_en", "actualizado_en")


@admin.register(Almacen)
class AlmacenAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "es_principal", "activo")
    list_filter = ("es_principal", "activo")
    search_fields = ("codigo", "nombre")
    readonly_fields = ("creado_en", "actualizado_en")


@admin.register(Producto)
class ProductoAdmin(admin.ModelAdmin):
    list_display = (
        "sku",
        "nombre",
        "categoria",
        "marca",
        "es_serializado",
        "existencias",
        "existencias_reservadas",
        "precio_venta",
        "activo",
        "publicado_web",
    )
    list_filter = ("activo", "publicado_web", "es_serializado", "categoria", "marca")
    search_fields = ("sku", "nombre", "descripcion")
    autocomplete_fields = ("categoria", "marca")
    readonly_fields = ("existencias", "existencias_reservadas", "creado_en", "actualizado_en")
    fieldsets = (
        ("Identificación", {"fields": ("sku", "nombre", "descripcion", "categoria", "marca")}),
        ("Control de inventario", {"fields": ("es_serializado", "existencias", "existencias_reservadas", "stock_minimo")}),
        ("Precios", {"fields": ("precio_costo", "precio_venta")}),
        ("Canales", {"fields": ("activo", "publicado_web")}),
        ("Auditoría", {"fields": ("creado_en", "actualizado_en")}),
    )


@admin.register(ItemSerializado)
class ItemSerializadoAdmin(admin.ModelAdmin):
    list_display = ("numero_serie", "producto", "estado", "almacen", "fecha_ingreso")
    list_filter = ("estado", "almacen", "producto__categoria")
    search_fields = ("numero_serie", "producto__sku", "producto__nombre")
    list_select_related = ("producto", "almacen")
    readonly_fields = ("creado_en", "actualizado_en")
    date_hierarchy = "fecha_ingreso"


@admin.register(MovimientoInventario)
class MovimientoInventarioAdmin(admin.ModelAdmin):
    """Kardex de solo lectura: los asientos no se editan ni se borran."""

    list_display = (
        "creado_en",
        "producto",
        "tipo",
        "delta",
        "stock_anterior",
        "stock_resultante",
        "usuario",
    )
    list_filter = ("tipo", "creado_en")
    search_fields = ("producto__sku", "producto__nombre", "referencia")
    list_select_related = ("producto", "usuario")
    date_hierarchy = "creado_en"
    readonly_fields = tuple(field.name for field in MovimientoInventario._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


@admin.register(Reserva)
class ReservaAdmin(admin.ModelAdmin):
    """Reservas web: se crean y liberan exclusivamente desde los servicios."""

    list_display = (
        "id",
        "producto",
        "cliente",
        "cantidad",
        "estado",
        "expira_en",
        "resuelta_en",
        "creado_en",
    )
    list_filter = ("estado", "expira_en", "producto__categoria")
    search_fields = ("producto__sku", "producto__nombre", "cliente__username")
    list_select_related = ("producto", "cliente")
    filter_horizontal = ("items_serializados",)
    readonly_fields = ("creado_en", "actualizado_en", "resuelta_en")
    date_hierarchy = "creado_en"

    def has_add_permission(self, request) -> bool:
        return False
