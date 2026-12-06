"""Administración restringida y auditable de usuarios y roles."""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.core.exceptions import PermissionDenied
from django.db import transaction

from core.models import AccionAuditoria, BitacoraAuditoria
from core.utils import normalizar_ip

from .models import Usuario


_ROLES_ADMINISTRACION = {
    Usuario.Rol.PROPIETARIO,
    Usuario.Rol.ADMINISTRADOR,
}
_ROLES_PRIVILEGIADOS = {
    Usuario.Rol.PROPIETARIO,
    Usuario.Rol.ADMINISTRADOR,
}


def _puede_administrar_usuarios(usuario) -> bool:
    return bool(
        getattr(usuario, "is_active", False)
        and (
            getattr(usuario, "is_superuser", False)
            or getattr(usuario, "rol", None) in _ROLES_ADMINISTRACION
        )
    )


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):
    """Gestiona cuentas sin permitir elevaciones de rol desde personal común.

    El Propietario puede asignar roles operativos y de administración, pero no
    crear otro Propietario ni conceder superusuario. Un Administrador solo puede
    administrar cuentas operativas. Las cuentas privilegiadas solo pueden ser
    modificadas por un superusuario; el borrado físico queda deshabilitado.
    """

    list_display = (
        "username",
        "get_full_name",
        "email",
        "rol",
        "is_active",
        "is_staff",
    )
    list_filter = ("rol", "is_active", "is_staff", "is_superuser")
    search_fields = ("username", "first_name", "last_name", "email")
    ordering = ("username",)
    fieldsets = UserAdmin.fieldsets + (("Rol en el ERP", {"fields": ("rol",)}),)
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Acceso interno", {"fields": ("is_staff",)}),
        ("Rol en el ERP", {"fields": ("rol",)}),
    )

    def has_module_permission(self, request) -> bool:
        return _puede_administrar_usuarios(request.user)

    def has_view_permission(self, request, obj=None) -> bool:
        if not _puede_administrar_usuarios(request.user):
            return False
        return self._puede_gestionar_objetivo(request.user, obj)

    def has_add_permission(self, request) -> bool:
        return _puede_administrar_usuarios(request.user)

    def has_change_permission(self, request, obj=None) -> bool:
        if not _puede_administrar_usuarios(request.user):
            return False
        return self._puede_gestionar_objetivo(request.user, obj)

    def has_delete_permission(self, request, obj=None) -> bool:
        # Las cuentas se desactivan; conservarlas protege las relaciones y la
        # trazabilidad de ventas, compras, facturas y bitácoras.
        return False

    @staticmethod
    def _puede_gestionar_objetivo(actor, objetivo) -> bool:
        if objetivo is None or getattr(actor, "is_superuser", False):
            return True
        if objetivo.is_superuser:
            return False
        if actor.rol == Usuario.Rol.PROPIETARIO:
            # El propietario no se puede degradar a sí mismo ni a otro propietario.
            return objetivo.rol != Usuario.Rol.PROPIETARIO
        # Un administrador no altera cuentas de Propietario/Administrador.
        return objetivo.rol not in _ROLES_PRIVILEGIADOS

    def get_queryset(self, request):
        queryset = super().get_queryset(request)
        if getattr(request.user, "is_superuser", False):
            return queryset
        if getattr(request.user, "rol", None) == Usuario.Rol.PROPIETARIO:
            return queryset.exclude(is_superuser=True).exclude(
                rol=Usuario.Rol.PROPIETARIO
            )
        if getattr(request.user, "rol", None) == Usuario.Rol.ADMINISTRADOR:
            return queryset.exclude(is_superuser=True).exclude(
                rol__in=_ROLES_PRIVILEGIADOS
            )
        return queryset.none()

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if getattr(request.user, "is_superuser", False):
            return fieldsets

        # El rol de la aplicación no concede facultad para delegar staff,
        # superusuario, grupos o permisos Django. `is_staff` solo habilita la
        # entrada al admin; los permisos funcionales siguen dependiendo del rol.
        filtrados = []
        campos_protegidos = {
            "is_superuser",
            "groups",
            "user_permissions",
        }
        for titulo, opciones in fieldsets:
            campos = tuple(
                campo for campo in opciones.get("fields", ())
                if campo not in campos_protegidos
            )
            if campos:
                filtrados.append((titulo, {**opciones, "fields": campos}))
        return tuple(filtrados)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if "rol" not in form.base_fields:
            return form

        if getattr(request.user, "is_superuser", False):
            roles_permitidos = set(Usuario.Rol.values)
        elif request.user.rol == Usuario.Rol.PROPIETARIO:
            roles_permitidos = set(Usuario.Rol.values) - {
                Usuario.Rol.PROPIETARIO,
            }
        else:
            roles_permitidos = set(Usuario.Rol.values) - _ROLES_PRIVILEGIADOS

        if obj is not None and obj.pk == request.user.pk:
            # Evita autodegradación o autoelevación aun si el formulario cambia.
            form.base_fields["rol"].disabled = True
        form.base_fields["rol"].choices = [
            choice for choice in Usuario.Rol.choices if choice[0] in roles_permitidos
        ]
        return form

    def save_model(self, request, obj, form, change):
        actor = request.user
        if not _puede_administrar_usuarios(actor):
            raise PermissionDenied("No tiene autorización para administrar usuarios.")
        if change and not self._puede_gestionar_objetivo(actor, obj):
            raise PermissionDenied("No puede modificar esta cuenta.")

        roles_permitidos = set(Usuario.Rol.values)
        if not getattr(actor, "is_superuser", False):
            if actor.rol == Usuario.Rol.PROPIETARIO:
                roles_permitidos.discard(Usuario.Rol.PROPIETARIO)
            else:
                roles_permitidos -= _ROLES_PRIVILEGIADOS
        if obj.rol not in roles_permitidos:
            raise PermissionDenied("No puede asignar ese rol.")

        if not getattr(actor, "is_superuser", False):
            # Estos privilegios pertenecen al modelo de permisos de Django, no
            # se conceden por asignar un rol de negocio.
            if not change:
                obj.is_superuser = False
            elif obj.is_superuser:
                raise PermissionDenied("No puede conceder privilegios de superusuario.")

        anterior = None
        if change:
            anterior = Usuario.objects.get(pk=obj.pk)
        with transaction.atomic():
            super().save_model(request, obj, form, change)
            cambio_sensible = (
                not change
                or anterior.rol != obj.rol
                or anterior.is_active != obj.is_active
                or anterior.is_staff != obj.is_staff
                or anterior.is_superuser != obj.is_superuser
            )
            if cambio_sensible:
                try:
                    ip_address = normalizar_ip(request.META.get("REMOTE_ADDR"))
                except ValueError:
                    ip_address = None
                BitacoraAuditoria.objects.create(
                    usuario=actor,
                    ip_address=ip_address,
                    modulo="usuarios",
                    accion=(
                        AccionAuditoria.ACTUALIZAR
                        if change
                        else AccionAuditoria.CREAR
                    ),
                    entidad=Usuario.__name__,
                    entidad_id=str(obj.pk),
                    estado_anterior=anterior.rol if anterior else "",
                    estado_nuevo=obj.rol,
                    descripcion=(
                        f"Cuenta {obj.username} "
                        f"{'actualizada' if change else 'creada'} en administración."
                    ),
                    detalle={
                        "username": obj.username,
                        "rol_anterior": anterior.rol if anterior else None,
                        "rol_nuevo": obj.rol,
                        "activo_anterior": anterior.is_active if anterior else None,
                        "activo_nuevo": obj.is_active,
                        "staff": obj.is_staff,
                        "superusuario": obj.is_superuser,
                    },
                )
