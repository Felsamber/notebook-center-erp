"""Administración de la bitácora de auditoría (solo lectura)."""

from django.contrib import admin

from .models import BitacoraAuditoria


@admin.register(BitacoraAuditoria)
class BitacoraAuditoriaAdmin(admin.ModelAdmin):
    list_display = (
        "creado_en",
        "modulo",
        "accion",
        "entidad",
        "entidad_id",
        "usuario",
        "ip_address",
    )
    list_filter = ("modulo", "accion", "entidad", "creado_en")
    search_fields = ("entidad_id", "descripcion", "usuario__username")
    list_select_related = ("usuario",)
    date_hierarchy = "creado_en"
    readonly_fields = tuple(
        field.name for field in BitacoraAuditoria._meta.fields
    )

    def has_add_permission(self, request) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False
