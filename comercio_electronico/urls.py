"""Rutas de la tienda pública."""

from __future__ import annotations

from django.urls import path

from . import views

app_name = "tienda"

urlpatterns = [
    path("", views.catalogo, name="catalogo"),
    path("producto/<int:producto_id>/", views.detalle_producto, name="detalle"),
    path("carrito/", views.ver_carrito, name="carrito"),
    path("carrito/agregar/<int:producto_id>/", views.agregar_al_carrito, name="agregar"),
    path("carrito/actualizar/", views.actualizar_carrito, name="actualizar"),
    path("carrito/eliminar/<int:producto_id>/", views.eliminar_del_carrito, name="eliminar"),
    path("checkout/", views.checkout, name="checkout"),
    path("checkout/confirmar/", views.confirmar_checkout, name="confirmar"),
    path("pedido/confirmado/", views.pedido_confirmado, name="pedido_confirmado"),
]
