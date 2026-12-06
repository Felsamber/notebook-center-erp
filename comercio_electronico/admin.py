"""Administración del canal de comercio electrónico.

La tienda no redefine el catálogo: los productos se gestionan desde
`inventario.Producto` (`publicado_web=True`). Aquí solo se registra la cabecera
de pedidos web en **solo lectura**; su creación ocurre exclusivamente en
`comercio_electronico.services.confirmar_compra()` y los cambios de estado se
harán desde los servicios de pago y logística de los siguientes sprints.
"""

from __future__ import annotations

from django.contrib import admin

from .models import Pedido


@admin.register(Pedido)
class PedidoAdmin(admin.ModelAdmin):
    """Pedidos web: cabecera inmutable creada por el checkout."""

    list_display = (
        "numero",
        "cliente",
        "estado",
        "creado_en",
    )
    list_filter = ("estado", "creado_en")
    search_fields = (
        "numero",
        "cliente__username",
        "cliente__email",
        "direccion_envio",
    )
    list_select_related = ("cliente",)
    date_hierarchy = "creado_en"
    readonly_fields = tuple(field.name for field in Pedido._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
