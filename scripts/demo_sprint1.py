"""Datos de demostración del Sprint 1 (solo para desarrollo local).

Crea catálogo, almacén, usuarios de prueba y ejecuta el ciclo completo de
inventario: ingreso por compra, reserva web, confirmación de pago y liberación
por TTL. Es idempotente: si ya existen los productos, no vuelve a cargar stock.

Ejecución (PowerShell), desde la carpeta del proyecto y con el entorno activo::

    python manage.py shell -c "exec(open('scripts/demo_sprint1.py', encoding='utf-8').read())"

No usar en producción: crea usuarios y datos ficticios.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.utils import timezone

from inventario.models import (
    Almacen,
    Categoria,
    ItemSerializado,
    Marca,
    MovimientoInventario,
    Producto,
    Reserva,
)
from inventario.services import (
    confirmar_reserva,
    crear_reserva_temporal,
    liberar_reserva_expirada,
    registrar_ingreso_compra,
)

Usuario = get_user_model()


def usuario_demo(username: str, rol: str):
    """Devuelve el usuario de prueba, creándolo sin contraseña utilizable."""
    usuario, creado = Usuario.objects.get_or_create(
        username=username,
        defaults={"rol": rol, "first_name": username, "last_name": "(demo)"},
    )
    if creado:
        usuario.set_unusable_password()
        usuario.save(update_fields=["password"])
    return usuario


print("== Preparando catálogo y almacén ==")
categoria, _ = Categoria.objects.get_or_create(nombre="Laptops")
marca, _ = Marca.objects.get_or_create(nombre="Lenovo")
almacen, _ = Almacen.objects.get_or_create(
    codigo="ALM-01",
    defaults={"nombre": "Almacén central", "es_principal": True},
)
vendedor = usuario_demo("vendedor.demo", Usuario.Rol.VENTAS)
cliente = usuario_demo("cliente.demo", Usuario.Rol.VENTAS)

print("== Producto no serializado ==")
producto, creado = Producto.objects.get_or_create(
    sku="LAP-001",
    defaults={
        "nombre": "Lenovo ThinkPad E14",
        "categoria": categoria,
        "marca": marca,
        "stock_minimo": 2,
        "precio_costo": Decimal("3500.00"),
        "precio_venta": Decimal("4200.00"),
    },
)
if creado:
    registrar_ingreso_compra(
        producto.pk, almacen.pk, 10, vendedor, "FAC-DEMO-001"
    )
    print("  Ingreso de 10 unidades registrado.")

print("== Producto serializado ==")
serializado, creado = Producto.objects.get_or_create(
    sku="LAP-SER-001",
    defaults={
        "nombre": "Lenovo Legion 5",
        "categoria": categoria,
        "marca": marca,
        "es_serializado": True,
        "stock_minimo": 1,
        "precio_costo": Decimal("6000.00"),
        "precio_venta": Decimal("7200.00"),
    },
)
if creado:
    registrar_ingreso_compra(
        serializado.pk,
        almacen.pk,
        3,
        vendedor,
        "FAC-DEMO-002",
        ["SN-DEMO-001", "SN-DEMO-002", "SN-DEMO-003"],
    )
    print("  Ingreso de 3 equipos con número de serie registrado.")

print("== Ciclo de reservas ==")
if not Reserva.objects.exists():
    # 1) Reserva que se paga y consolida la venta.
    pagada = crear_reserva_temporal(producto.pk, 2, cliente.pk)
    confirmar_reserva(pagada.pk, usuario=vendedor, referencia="PAGO-DEMO-001")
    print(f"  Reserva #{pagada.pk} confirmada (venta consolidada).")

    # 2) Reserva que vence y el proceso de TTL libera.
    vencida = crear_reserva_temporal(producto.pk, 1, cliente.pk)
    Reserva.objects.filter(pk=vencida.pk).update(
        expira_en=timezone.now() - timedelta(minutes=1)
    )
    liberar_reserva_expirada(vencida.pk)
    print(f"  Reserva #{vencida.pk} expirada y liberada.")

    # 3) Reserva serializada que queda activa (pendiente de pago).
    activa = crear_reserva_temporal(serializado.pk, 1, cliente.pk)
    print(f"  Reserva #{activa.pk} serializada activa hasta {activa.expira_en:%H:%M}.")
else:
    print("  Ya existen reservas; no se generan nuevas.")

print("\n== Estado actual ==")
for p in Producto.objects.order_by("sku"):
    print(
        f"  {p.sku:<12} {p.nombre:<22} existencias={p.existencias:<3} "
        f"reservadas={p.existencias_reservadas:<3} disponibles={p.disponibles:<3} "
        f"serializado={'sí' if p.es_serializado else 'no'}"
    )

for item in ItemSerializado.objects.order_by("numero_serie"):
    print(f"  Serie {item.numero_serie}: {item.get_estado_display()}")

print(f"\n  Reservas: {Reserva.objects.count()}")
for r in Reserva.objects.order_by("pk"):
    print(
        f"    #{r.pk} {r.producto.sku} x{r.cantidad} → {r.get_estado_display()} "
        f"(expira {r.expira_en:%Y-%m-%d %H:%M})"
    )

print(f"  Movimientos de kardex: {MovimientoInventario.objects.count()}")
print("\nListo. Ingrese a http://127.0.0.1:8000/admin/ para ver el panel.")
