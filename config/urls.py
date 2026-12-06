"""Enrutamiento raíz del proyecto.

Las rutas de cada módulo se incluirán cuando se implementen sus vistas
(Sprint correspondiente). En el Sprint 1 solo se expone el panel de Django.
"""

from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("tienda/", include("comercio_electronico.urls")),
    path("gestion/", include("reporteria.urls")),
    path("", RedirectView.as_view(pattern_name="tienda:catalogo", permanent=False)),
]

admin.site.site_header = "ERP Notebook Center"
admin.site.site_title = "ERP Notebook Center"
admin.site.index_title = "Administración del sistema"
