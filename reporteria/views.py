"""Vistas de gestión con autorización por rol."""

from __future__ import annotations

from datetime import date
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from usuarios.models import Usuario

from .services import obtener_tablero_gestion


def propietario_o_admin_required(view_func):
    """Permite el acceso solo al Propietario, administradores o superusuarios.

    El decorador protege el endpoint HTTP; no se aplica al servicio para poder
    reutilizar agregaciones desde tareas internas autorizadas por separado.
    """

    @wraps(view_func)
    def wrapped(request: HttpRequest, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        roles_autorizados = {
            Usuario.Rol.PROPIETARIO,
            Usuario.Rol.ADMINISTRADOR,
        }
        if not getattr(user, "is_active", False) or (
            not user.is_superuser and getattr(user, "rol", None) not in roles_autorizados
        ):
            raise PermissionDenied("No tiene autorización para consultar reportería.")
        return view_func(request, *args, **kwargs)

    return wrapped


def _leer_fecha(valor: str | None, predeterminada: date) -> date:
    if not valor:
        return predeterminada
    try:
        return date.fromisoformat(valor)
    except (TypeError, ValueError) as exc:
        raise ValueError("Ingrese las fechas en formato AAAA-MM-DD.") from exc


@propietario_o_admin_required
def tablero_gestion(request: HttpRequest) -> HttpResponse:
    """Presenta métricas bajo demanda; el rango predeterminado es hoy."""
    hoy = timezone.localdate()
    error = None
    try:
        inicio = _leer_fecha(request.GET.get("fecha_inicio"), hoy)
        fin = _leer_fecha(request.GET.get("fecha_fin"), hoy)
        tablero = obtener_tablero_gestion(inicio, fin)
    except ValueError as exc:
        inicio = request.GET.get("fecha_inicio", hoy.isoformat())
        fin = request.GET.get("fecha_fin", hoy.isoformat())
        tablero = None
        error = str(exc)
    return render(
        request,
        "reporteria/tablero_gestion.html",
        {
            "tablero": tablero,
            "fecha_inicio": inicio,
            "fecha_fin": fin,
            "error": error,
        },
    )
