"""Administración del módulo de compras.

La aprobación formal de una orden no se hace editando el campo `estado`: debe
pasar por `compras.services.solicitar_orden_compra()` para que quede el asiento
de auditoría. El panel ofrece la acción «Solicitar formalmente» y bloquea la
edición de las órdenes que ya salieron del borrador.
"""

from django.contrib import admin, messages

from core.exceptions import RegistroInmutable

from .exceptions import ComprasError
from .models import DetalleOrdenCompra, EstadoOrden, OrdenCompra, Proveedor
from .services import solicitar_orden_compra


@admin.register(Proveedor)
class ProveedorAdmin(admin.ModelAdmin):
    list_display = ("nombre", "nit", "contacto", "telefono", "email", "activo")
    list_filter = ("activo",)
    search_fields = ("nombre", "nit", "contacto", "email")
    readonly_fields = ("creado_en", "actualizado_en")


class DetalleOrdenCompraInline(admin.TabularInline):
    model = DetalleOrdenCompra
    extra = 0
    fields = (
        "producto",
        "cantidad_pedida",
        "cantidad_recibida",
        "precio_compra",
    )
    autocomplete_fields = ("producto",)
    readonly_fields = ("cantidad_recibida",)

    def _orden_editable(self, obj) -> bool:
        """Solo se editan las líneas mientras la orden es un borrador."""
        return obj is None or obj.estado == EstadoOrden.BORRADOR

    def has_add_permission(self, request, obj=None) -> bool:
        return self._orden_editable(obj)

    def has_change_permission(self, request, obj=None) -> bool:
        return self._orden_editable(obj)

    def has_delete_permission(self, request, obj=None) -> bool:
        return self._orden_editable(obj)


@admin.register(OrdenCompra)
class OrdenCompraAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "proveedor",
        "estado",
        "usuario",
        "recibida_en",
        "creado_en",
    )
    list_filter = ("estado", "proveedor", "creado_en")
    search_fields = ("proveedor__nombre", "proveedor__nit", "usuario__username")
    list_select_related = ("proveedor", "usuario")
    autocomplete_fields = ("proveedor", "usuario")
    date_hierarchy = "creado_en"
    inlines = (DetalleOrdenCompraInline,)
    actions = ("solicitar_formalmente",)

    def get_readonly_fields(self, request, obj=None):
        """El estado solo cambia por el servicio, nunca desde el formulario."""
        base = ("estado", "creado_en", "actualizado_en", "recibida_en")
        if obj is not None and obj.estado != EstadoOrden.BORRADOR:
            return tuple(field.name for field in OrdenCompra._meta.fields)
        return base

    def has_change_permission(self, request, obj=None) -> bool:
        """Una orden fuera del borrador se consulta, pero no se edita."""
        if obj is not None and obj.estado != EstadoOrden.BORRADOR:
            return False
        return super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None) -> bool:
        if obj is not None and obj.estado != EstadoOrden.BORRADOR:
            return False
        return super().has_delete_permission(request, obj)

    @admin.action(description="Solicitar formalmente las órdenes seleccionadas")
    def solicitar_formalmente(self, request, queryset):
        """Aprueba las órdenes seleccionadas usando la capa de servicios."""
        ip_address = request.META.get("REMOTE_ADDR")
        exitosas = 0
        errores: list[str] = []

        for orden in queryset:
            try:
                solicitar_orden_compra(
                    orden.pk,
                    usuario_autorizador=request.user,
                    ip_address=ip_address,
                )
            except (ComprasError, RegistroInmutable) as exc:
                errores.append(" ".join(str(mensaje) for mensaje in exc.messages))
            else:
                exitosas += 1

        if exitosas:
            self.message_user(
                request,
                f"{exitosas} orden(es) aprobada(s) y solicitada(s) formalmente.",
                messages.SUCCESS,
            )
        if errores:
            self.message_user(
                request,
                "No se pudieron solicitar: " + " | ".join(errores),
                messages.ERROR,
            )
