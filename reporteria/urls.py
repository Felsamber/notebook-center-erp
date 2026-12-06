"""Rutas protegidas de reportería."""

from django.urls import path

from . import views

app_name = "reporteria"

urlpatterns = [
    path("", views.tablero_gestion, name="tablero_gestion"),
]
