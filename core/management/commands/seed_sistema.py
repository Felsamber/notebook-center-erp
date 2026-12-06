"""Puebla de forma idempotente los datos iniciales de Notebook Center.

Uso:
    python manage.py seed_sistema

Las cuentas nuevas reciben contraseñas aleatorias únicas generadas durante la
ejecución. Se muestran una sola vez en la salida del comando; entréguelas al
Propietario por un canal seguro y solicite su cambio después del primer acceso.
Las cuentas existentes conservan contraseña, rol y demás datos de acceso.

Los productos serializados se ingresan exclusivamente mediante
`inventario.services.registrar_ingreso_compra`, de modo que cada unidad inicial
tenga su ítem serializado y un movimiento inmutable del kardex asociado.
"""

from __future__ import annotations

import os
import secrets
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management import BaseCommand, CommandError
from django.db import transaction

from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    Producto,
)
from inventario.services import registrar_ingreso_compra


NOMBRE_ALMACEN = {
    "codigo": os.getenv("SEED_ALMACEN_CODIGO", "ALM-DEMO"),
    "nombre": os.getenv(
        "SEED_ALMACEN_NOMBRE", "Almacén Central de Demostración"
    ),
    "direccion": os.getenv(
        "SEED_ALMACEN_DIRECCION", "Dirección ficticia de demostración, La Paz"
    ),
}

MARCAS = (
    "Lenovo",
    "HP",
    "Dell",
    "Asus",
    "Microsoft",
    "MSI",
    "Acer",
    "Alienware",
)

CATEGORIAS = (
    "Computadoras Portátiles",
    "Componentes de Hardware",
    "Consumibles",
)

TRABAJADORES = (
    {
        "username": os.getenv("SEED_PROPIETARIO_USERNAME", "propietario.demo"),
        "first_name": os.getenv("SEED_PROPIETARIO_NOMBRE", "Propietario"),
        "last_name": os.getenv("SEED_PROPIETARIO_APELLIDO", "Demostración"),
        "rol": "PROPIETARIO",
        "cargo": "Propietario de demostración",
    },
    {
        "username": "ventas1",
        "first_name": "Ventas",
        "last_name": "1",
        "rol": "VENTAS",
        "cargo": "Asesor de ventas",
    },
    {
        "username": "ventas2",
        "first_name": "Ventas",
        "last_name": "2",
        "rol": "VENTAS",
        "cargo": "Asesor de ventas",
    },
    {
        "username": "almacen1",
        "first_name": "Almacén",
        "last_name": "1",
        "rol": "ALMACEN",
        "cargo": "Operador de almacén",
    },
    {
        "username": "almacen2",
        "first_name": "Almacén",
        "last_name": "2",
        "rol": "ALMACEN",
        "cargo": "Operador de almacén",
    },
    {
        "username": "tecnico1",
        "first_name": "Laboratorio",
        "last_name": "1",
        "rol": "LABORATORIO",
        "cargo": "Técnico de laboratorio",
    },
    {
        "username": "tecnico2",
        "first_name": "Laboratorio",
        "last_name": "2",
        "rol": "LABORATORIO",
        "cargo": "Técnico de laboratorio",
    },
)

PRODUCTOS_INICIALES = (
    {
        "sku": "LAP-LEN-001",
        "nombre": "Laptop Lenovo ThinkPad E14",
        "marca": "Lenovo",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "3500.00",
        "precio_venta": "4500.00",
        "prefijo_serie": "SN-LEN",
    },
    {
        "sku": "LAP-HP-001",
        "nombre": "Laptop HP Pavilion 15",
        "marca": "HP",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "3200.00",
        "precio_venta": "4200.00",
        "prefijo_serie": "SN-HP",
    },
    {
        "sku": "LAP-DEL-001",
        "nombre": "Laptop Dell Inspiron 15",
        "marca": "Dell",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "3900.00",
        "precio_venta": "5100.00",
        "prefijo_serie": "SN-DEL",
    },
    {
        "sku": "GAM-ASUS-SCAR-001",
        "nombre": "ASUS ROG Strix SCAR 18 RTX 5090",
        "marca": "Asus",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "52559.88",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial Amazon: "
            "USD 4,499.99. Consulta 2026-12-05; conversión referencial "
            "Bs 11.68/USD según BCB. No incluye importación, envío, impuestos "
            "ni gastos locales. Costo de adquisición local pendiente. "
            "Fuente: https://www.amazon.com/dp/B0DW1WX8H2 ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
    {
        "sku": "GAM-LEN-LEGION-001",
        "nombre": "Lenovo Legion Pro 7i Gen 10 RTX 5090",
        "marca": "Lenovo",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "39711.88",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial eBay: "
            "USD 3,399.99. Consulta 2026-12-05; conversión referencial "
            "Bs 11.68/USD según BCB. No incluye importación, envío, impuestos "
            "ni gastos locales. Costo de adquisición local pendiente. "
            "Fuente: https://www.ebay.com/itm/317669802681 ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
    {
        "sku": "GAM-MSI-RAIDER-001",
        "nombre": "MSI Raider 18 HX AI RTX 5090",
        "marca": "MSI",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "52559.88",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial Amazon: "
            "USD 4,499.99. Consulta 2026-12-05; conversión referencial "
            "Bs 11.68/USD según BCB. No incluye importación, envío, impuestos "
            "ni gastos locales. Costo de adquisición local pendiente. "
            "Fuente: https://www.amazon.com/dp/B0GXQC5LKH ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
    {
        "sku": "GAM-ACER-PREDATOR-001",
        "nombre": "Acer Predator Helios 18 AI RTX 5090",
        "marca": "Acer",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "34737.84",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial eBay "
            "reacondicionado certificado: USD 2,974.13. Consulta 2026-12-05; "
            "conversión referencial Bs 11.68/USD según BCB. La condición "
            "reacondicionada no es directamente comparable con un equipo nuevo. "
            "No incluye importación, envío, impuestos ni gastos locales. "
            "Costo de adquisición local pendiente. "
            "Fuente: https://www.ebay.com/itm/267555311714 ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
    {
        "sku": "GAM-DELL-ALIENWARE-001",
        "nombre": "Dell Alienware 18 Area-51 RTX 5090",
        "marca": "Alienware",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "58353.16",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial eBay "
            "nuevo en caja: USD 4,995.99. Consulta 2026-12-05; conversión "
            "referencial Bs 11.68/USD según BCB. No incluye importación, envío, "
            "impuestos ni gastos locales. Costo de adquisición local pendiente. "
            "Fuente: https://www.ebay.com/itm/277463786729 ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
    {
        "sku": "GAM-HP-OMEN-MAX-001",
        "nombre": "HP OMEN MAX 16 RTX 5090",
        "marca": "HP",
        "categoria": "Computadoras Portátiles",
        "precio_costo": "0.00",
        "precio_venta": "41463.42",
        "existencias_iniciales": 0,
        "descripcion": (
            "Equipo gamer de gama alta, RTX 5090. Precio referencial eBay: "
            "USD 3,549.95. Consulta 2026-12-05; conversión referencial "
            "Bs 11.68/USD según BCB. No incluye importación, envío, impuestos "
            "ni gastos locales. Costo de adquisición local pendiente. "
            "Fuente: https://www.ebay.com/itm/127343818889 ; "
            "tipo de cambio: https://www.bcb.gob.bo/?q=cotizaciones_tc"
        ),
    },
)

CANTIDAD_INICIAL_POR_PRODUCTO = 10


class Command(BaseCommand):
    """Crea almacén, catálogo, cuentas iniciales y existencias serializadas."""

    help = "Puebla de forma idempotente los datos iniciales de Notebook Center."

    def handle(self, *args: Any, **options: Any) -> None:
        User = get_user_model()
        if not hasattr(User, "Rol"):
            raise CommandError(
                "El modelo de usuario configurado no declara los roles del ERP."
            )

        usuarios_nuevos: list[tuple[str, str, str]] = []
        resumen = {
            "almacen_creado": False,
            "marcas_creadas": 0,
            "categorias_creadas": 0,
            "usuarios_creados": 0,
            "productos_creados": 0,
            "unidades_ingresadas": 0,
        }

        with transaction.atomic():
            almacen = self._obtener_almacen(resumen)
            marcas = self._obtener_marcas(resumen)
            categorias = self._obtener_categorias(resumen)
            usuarios, credenciales = self._obtener_usuarios(User, resumen)
            usuarios_nuevos.extend(credenciales)
            propietario = usuarios[
                TRABAJADORES[0]["username"]
            ]

            resumen["unidades_ingresadas"] = self._obtener_productos(
                almacen=almacen,
                propietario=propietario,
                marcas=marcas,
                categorias=categorias,
                resumen=resumen,
            )

        self.stdout.write(self.style.SUCCESS("Datos iniciales de Notebook Center verificados."))
        self.stdout.write(
            "Almacén: {almacen}; marcas nuevas: {marcas}; categorías nuevas: "
            "{categorias}; usuarios nuevos: {usuarios}; productos nuevos: "
            "{productos}; unidades ingresadas: {unidades}".format(
                almacen=NOMBRE_ALMACEN["codigo"],
                marcas=resumen["marcas_creadas"],
                categorias=resumen["categorias_creadas"],
                usuarios=resumen["usuarios_creados"],
                productos=resumen["productos_creados"],
                unidades=resumen["unidades_ingresadas"],
            )
        )
        if usuarios_nuevos:
            self.stdout.write(
                self.style.WARNING(
                    "Contraseñas temporales de cuentas creadas en esta ejecución "
                    "(guárdelas de forma segura; no se volverán a mostrar):"
                )
            )
            for username, password, cargo in usuarios_nuevos:
                self.stdout.write(f"{username} ({cargo}): {password}")

    def _obtener_almacen(self, resumen: dict[str, Any]) -> Almacen:
        codigo = NOMBRE_ALMACEN["codigo"]
        almacen_existente = Almacen.objects.filter(codigo=codigo).first()
        principal_existente = Almacen.objects.filter(es_principal=True).first()
        codigo_actualizado = False

        if almacen_existente is None and principal_existente is not None:
            # Si el único almacén principal ya existe con un código anterior,
            # lo adoptamos para no crear una segunda sede lógica ni invalidar
            # sus FK desde ítems serializados y movimientos históricos.
            almacen = principal_existente
            almacen.codigo = codigo
            creado = False
            codigo_actualizado = True
        else:
            almacen, creado = Almacen.objects.get_or_create(
                codigo=codigo,
                defaults={
                    "nombre": NOMBRE_ALMACEN["nombre"],
                    "direccion": NOMBRE_ALMACEN["direccion"],
                    "es_principal": True,
                },
            )

        # Si el código del seed ya existía pero no era principal, se
        # transfiere el indicador dentro de la transacción global del seed.
        if principal_existente and principal_existente.pk != almacen.pk:
            principal_existente.es_principal = False
            principal_existente.save(
                update_fields=["es_principal", "actualizado_en"]
            )

        resumen["almacen_creado"] = creado

        # Este código identifica el almacén de demostración del seed. Si ya
        # existía, se normalizan sus datos descriptivos sin duplicar la fila.
        campos_actualizados = ["codigo"] if codigo_actualizado else []
        for campo in ("nombre", "direccion", "es_principal"):
            valor = (
                True
                if campo == "es_principal"
                else NOMBRE_ALMACEN[campo]
            )
            if getattr(almacen, campo) != valor:
                setattr(almacen, campo, valor)
                campos_actualizados.append(campo)
        if campos_actualizados:
            almacen.save(
                update_fields=[*campos_actualizados, "actualizado_en"]
            )
        return almacen

    def _obtener_marcas(self, resumen: dict[str, Any]) -> dict[str, Marca]:
        marcas: dict[str, Marca] = {}
        for nombre in MARCAS:
            marca, creado = Marca.objects.get_or_create(nombre=nombre)
            marcas[nombre] = marca
            resumen["marcas_creadas"] += int(creado)
        return marcas

    def _obtener_categorias(self, resumen: dict[str, Any]) -> dict[str, Categoria]:
        categorias: dict[str, Categoria] = {}
        for nombre in CATEGORIAS:
            categoria, creado = Categoria.objects.get_or_create(nombre=nombre)
            categorias[nombre] = categoria
            resumen["categorias_creadas"] += int(creado)
        return categorias

    def _obtener_usuarios(
        self, User, resumen: dict[str, Any]
    ) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
        usuarios: dict[str, Any] = {}
        credenciales: list[tuple[str, str, str]] = []

        for datos in TRABAJADORES:
            rol = getattr(User.Rol, datos["rol"], None)
            if rol is None:
                raise CommandError(
                    f"El modelo de usuario no tiene el rol {datos['rol']}."
                )
            usuario, creado = User.objects.get_or_create(
                username=datos["username"],
                defaults={
                    "first_name": datos["first_name"],
                    "last_name": datos["last_name"],
                    "rol": rol,
                    "is_active": True,
                    "is_staff": True,
                },
            )
            if usuario.rol != rol:
                raise CommandError(
                    f"La cuenta existente {usuario.username} tiene rol "
                    f"{usuario.rol}, se esperaba {rol}. Se conserva sin cambios."
                )

            if creado:
                password = secrets.token_urlsafe(24)
                try:
                    validate_password(password, user=usuario)
                except ValidationError as exc:
                    raise CommandError(
                        f"No se pudo validar la contraseña generada para "
                        f"{usuario.username}: {exc}"
                    ) from exc
                usuario.set_password(password)
                usuario.save(update_fields=["password"])
                credenciales.append(
                    (usuario.username, password, datos["cargo"])
                )
                resumen["usuarios_creados"] += 1

            usuarios[datos["username"]] = usuario

        return usuarios, credenciales

    def _obtener_productos(
        self,
        *,
        almacen: Almacen,
        propietario,
        marcas: dict[str, Marca],
        categorias: dict[str, Categoria],
        resumen: dict[str, Any],
    ) -> int:
        unidades_ingresadas = 0
        for datos in PRODUCTOS_INICIALES:
            marca = marcas[datos["marca"]]
            categoria = categorias[datos["categoria"]]
            producto, creado = Producto.objects.get_or_create(
                sku=datos["sku"],
                defaults={
                    "nombre": datos["nombre"],
                    "descripcion": datos.get("descripcion", ""),
                    "marca": marca,
                    "categoria": categoria,
                    "es_serializado": True,
                    "existencias": 0,
                    "precio_costo": datos["precio_costo"],
                    "precio_venta": datos["precio_venta"],
                    "activo": True,
                    "publicado_web": True,
                },
            )
            resumen["productos_creados"] += int(creado)
            # Serializa ejecuciones simultáneas del comando y vuelve a leer
            # stock/configuración después de adquirir el lock del producto.
            producto = Producto.objects.select_for_update().get(pk=producto.pk)

            if (
                not producto.es_serializado
                or producto.marca_id != marca.pk
                or producto.categoria_id != categoria.pk
                or not producto.activo
                or not producto.publicado_web
            ):
                raise CommandError(
                    f"El SKU {producto.sku} ya existe con una configuración "
                    "incompatible o no está publicado/activo; no se modificó."
                )

            cantidad_inicial = datos.get(
                "existencias_iniciales", CANTIDAD_INICIAL_POR_PRODUCTO
            )
            series = [
                f"{datos['prefijo_serie']}-{numero:03d}"
                for numero in range(1, cantidad_inicial + 1)
            ]
            # Los modelos gamer se incorporan al catálogo sin inventar unidades
            # disponibles: solo se crean series cuando se registra stock real.
            if not series:
                continue

            items_existentes = {
                item.numero_serie: item
                for item in ItemSerializado.objects.filter(numero_serie__in=series)
            }
            for serie, item in items_existentes.items():
                if item.producto_id != producto.pk or item.almacen_id != almacen.pk:
                    raise CommandError(
                        f"El número de serie {serie} ya está asociado a otro "
                        "producto o almacén."
                    )

            series_faltantes = [
                serie for serie in series if serie not in items_existentes
            ]
            if not series_faltantes:
                continue

            unidades_producto = ItemSerializado.objects.filter(
                producto=producto
            ).count()
            if unidades_producto + len(series_faltantes) > cantidad_inicial:
                raise CommandError(
                    f"El producto {producto.sku} ya tiene más unidades serializadas "
                    "que el lote inicial definido."
                )
            if producto.existencias != unidades_producto:
                raise CommandError(
                    f"Stock inconsistente en {producto.sku}: existen "
                    f"{producto.existencias} unidades físicas y {unidades_producto} "
                    "ítems serializados. Revise el inventario antes de sembrar."
                )

            resultado = registrar_ingreso_compra(
                producto_id=producto.pk,
                almacen_id=almacen.pk,
                cantidad=len(series_faltantes),
                usuario=propietario,
                referencia=f"SEED-SISTEMA-{producto.sku}",
                lista_series=series_faltantes,
                costo_unitario=producto.precio_costo,
                observacion=(
                    "Ingreso inicial de datos de demostración; "
                    "validar costo y existencias con datos reales antes de operar."
                ),
            )
            unidades_ingresadas += resultado.movimiento.delta

        return unidades_ingresadas
