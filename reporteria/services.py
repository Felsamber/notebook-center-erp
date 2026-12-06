"""Consultas de reportería de gestión.

El tablero se calcula bajo demanda, leyendo facturas consolidadas, asientos
append-only del kardex, costos unitarios históricos cuando están disponibles y
órdenes de servicio. No se mantienen agregados duplicados ni se mutan registros.

Nota de valoración: cada nuevo movimiento puede registrar `costo_unitario`;
recepciones de compras y ventas facturadas lo capturan si el costo fue
proporcionado/verificado. En equipos serializados se usa el costo de adquisición
individual. Si faltan costos o el kardex no concilia con las facturas, el
tablero expone el costo parcial, marca la cobertura y deja el costo total/margen
como `None`, en vez de presentar una utilidad falsa.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import (
    Avg,
    Count,
    DecimalField,
    DurationField,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    Subquery,
    Sum,
)
from django.utils import timezone

from facturacion.models import EstadoFactura, Factura
from inventario.models import ItemSerializado, MovimientoInventario, Producto
from servicio_tecnico.models import EstadoOrdenServicio, OrdenServicio

CENTAVO = Decimal("0.01")
_CERO = Decimal("0.00")


def _limites_temporales(
    fecha_inicio: date, fecha_fin: date
) -> tuple[datetime, datetime]:
    """Convierte fechas inclusivas a un intervalo datetime semiabierto."""
    if not isinstance(fecha_inicio, date) or isinstance(fecha_inicio, datetime):
        raise ValueError("fecha_inicio debe ser una fecha (datetime.date).")
    if not isinstance(fecha_fin, date) or isinstance(fecha_fin, datetime):
        raise ValueError("fecha_fin debe ser una fecha (datetime.date).")
    if fecha_inicio > fecha_fin:
        raise ValueError("fecha_inicio no puede ser posterior a fecha_fin.")

    zona = timezone.get_current_timezone()
    inicio = timezone.make_aware(datetime.combine(fecha_inicio, time.min), zona)
    fin_exclusivo = timezone.make_aware(
        datetime.combine(fecha_fin + timedelta(days=1), time.min), zona
    )
    return inicio, fin_exclusivo


def _agregar_rotacion(
    productos: list[dict[str, Any]],
    unidades_por_producto: dict[int, int],
    clave: str,
) -> list[dict[str, Any]]:
    """Calcula rotación física (unidades vendidas / stock medio) por dimensión."""
    grupos: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "id": None,
            "nombre": "Sin marca" if clave == "marca" else "Sin categoría",
            "unidades_vendidas": 0,
            "inventario_promedio_unidades": Decimal("0"),
        }
    )
    for producto in productos:
        dimension_id = producto[f"{clave}_id"]
        dimension_nombre = producto[f"{clave}_nombre"] or (
            "Sin marca" if clave == "marca" else "Sin categoría"
        )
        llave = str(dimension_id) if dimension_id is not None else "sin_asignar"
        fila = grupos[llave]
        fila["id"] = dimension_id
        fila["nombre"] = dimension_nombre
        apertura = producto["apertura"] or 0
        cierre = producto["cierre"] or 0
        promedio = (Decimal(apertura) + Decimal(cierre)) / Decimal(2)
        fila["unidades_vendidas"] += unidades_por_producto.get(producto["id"], 0)
        fila["inventario_promedio_unidades"] += promedio

    resultado = []
    for fila in grupos.values():
        promedio = fila["inventario_promedio_unidades"]
        fila["inventario_promedio_unidades"] = promedio.quantize(CENTAVO)
        fila["rotacion"] = (
            (Decimal(fila["unidades_vendidas"]) / promedio).quantize(CENTAVO)
            if promedio
            else None
        )
        resultado.append(fila)
    return sorted(resultado, key=lambda fila: fila["nombre"].casefold())


def obtener_tablero_gestion(fecha_inicio: date, fecha_fin: date) -> dict[str, Any]:
    """Obtiene métricas consolidadas para un rango de fechas inclusivo.

    El servicio no aplica autorización HTTP: esta función se invoca desde las
    vistas protegidas de `reporteria.views`; tareas internas deben validar
    explícitamente su identidad/autorización antes de llamarla.

    Ventas excluye facturas anuladas y suma la base imponible (sin IVA) de
    facturas emitidas o en contingencia. El margen solo se informa como completo
    cuando los costos históricos se pueden respaldar y los egresos del kardex
    concilian con las cantidades facturadas.
    """
    inicio, fin_exclusivo = _limites_temporales(fecha_inicio, fecha_fin)
    estados_consolidados = (
        EstadoFactura.EMITIDA,
        EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA,
    )
    facturas = Factura.objects.filter(
        fecha_emision__gte=inicio,
        fecha_emision__lt=fin_exclusivo,
        estado__in=estados_consolidados,
    )

    # La base para crédito fiscal representa venta neta sin IVA; el importe
    # total facturado incluye el impuesto y no debe inflar ingresos/utilidad.
    ventas_netas = (
        facturas.aggregate(total=Sum("importe_base_credito_fiscal"))["total"] or _CERO
    )
    ventas_por_producto = {
        fila["reserva__producto_id"]: {
            "cantidad": fila["cantidad"],
        }
        for fila in facturas.values("reserva__producto_id")
        .annotate(cantidad=Sum("cantidad"))
    }

    # El kardex aporta las unidades efectivamente vendidas para rotación.
    # Para calcular costo, cada producto se concilia luego con sus facturas.
    ids_producto = list(ventas_por_producto)
    salidas = {
        fila["producto_id"]: -fila["unidades"]
        for fila in MovimientoInventario.objects.filter(
            tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
            creado_en__gte=inicio,
            creado_en__lt=fin_exclusivo,
        )
        .values("producto_id")
        .annotate(unidades=Sum("delta"))
    }

    productos_no_serializados = set()
    productos_serializados = set()
    metadatos = {
        producto["id"]: producto
        for producto in Producto.objects.filter(pk__in=ids_producto).values(
            "id", "sku", "nombre", "es_serializado"
        )
    }
    for producto_id, meta in metadatos.items():
        (productos_serializados if meta["es_serializado"] else productos_no_serializados).add(
            producto_id
        )

    costo_parcial = _CERO
    costos_pendientes: list[dict[str, Any]] = []

    # Unidades serializadas conservan su costo de adquisición individual.
    costos_serializados = {
        fila["producto_id"]: fila
        for fila in ItemSerializado.objects.filter(
            reservas__factura__fecha_emision__gte=inicio,
            reservas__factura__fecha_emision__lt=fin_exclusivo,
            reservas__factura__estado__in=estados_consolidados,
            producto_id__in=productos_serializados,
        )
        .values("producto_id")
        .annotate(
            costo=Sum("costo_adquisicion"),
            unidades=Count("pk"),
            sin_costo=Count("pk", filter=Q(costo_adquisicion__isnull=True)),
        )
    }
    for producto_id in productos_serializados:
        esperado = ventas_por_producto[producto_id]["cantidad"]
        datos = costos_serializados.get(producto_id, {})
        costo = datos.get("costo")
        unidades = datos.get("unidades", 0)
        if salidas.get(producto_id, 0) != esperado:
            motivo = "salidas SALIDA_VENTA no concilian con las unidades facturadas"
        elif costo is None or unidades != esperado or datos.get("sin_costo", 0):
            motivo = "costo o unidades serializadas no concilian con la factura"
        else:
            costo_parcial += costo
            continue
        if motivo:
            costos_pendientes.append(
                {
                    "producto_id": producto_id,
                    "sku": metadatos[producto_id]["sku"],
                    "motivo": motivo,
                }
            )

    # Para productos no serializados se usa el costo grabado en cada salida
    # inmutable. Un costo nulo se reporta como pendiente, nunca se sustituye por
    # el campo mutable Producto.precio_costo.
    costos_movimientos = {
        fila["producto_id"]: fila
        for fila in MovimientoInventario.objects.filter(
            producto_id__in=productos_no_serializados,
            tipo=MovimientoInventario.Tipo.SALIDA_VENTA,
            creado_en__gte=inicio,
            creado_en__lt=fin_exclusivo,
        )
        .values("producto_id")
        .annotate(
            unidades=Sum(-F("delta")),
            costo=Sum(
                ExpressionWrapper(
                    -F("delta") * F("costo_unitario"),
                    output_field=DecimalField(max_digits=24, decimal_places=2),
                )
            ),
            sin_costo=Count("pk", filter=Q(costo_unitario__isnull=True)),
        )
    }
    for producto_id in productos_no_serializados:
        cantidad_facturada = ventas_por_producto[producto_id]["cantidad"]
        cantidad_kardex = salidas.get(producto_id, 0)
        movimiento = costos_movimientos.get(producto_id)
        cantidad_costeada = movimiento["unidades"] if movimiento else 0
        if cantidad_kardex != cantidad_facturada:
            motivo = "salidas SALIDA_VENTA no concilian con las unidades facturadas"
        elif (
            movimiento is None
            or cantidad_costeada != cantidad_facturada
            or movimiento["sin_costo"]
            or movimiento["costo"] is None
        ):
            motivo = "faltan costos unitarios históricos en el kardex"
        else:
            costo_parcial += movimiento["costo"]
            continue
        costos_pendientes.append(
            {
                "producto_id": producto_id,
                "sku": metadatos[producto_id]["sku"],
                "motivo": motivo,
            }
        )

    costo_parcial = costo_parcial.quantize(CENTAVO)
    costos_completos = not costos_pendientes
    costo_total = costo_parcial if costos_completos else None
    margen = (ventas_netas - costo_total).quantize(CENTAVO) if costo_total is not None else None
    margen_porcentaje = (
        (margen / ventas_netas * Decimal("100")).quantize(CENTAVO)
        if margen is not None and ventas_netas
        else None
    )

    # Snapshot del stock al inicio y al cierre: último asiento del kardex en
    # cada límite temporal. El promedio simple apertura/cierre es comparable y
    # evita cargar al tablero una fila por movimiento.
    apertura_subquery = (
        MovimientoInventario.objects.filter(
            producto_id=OuterRef("pk"), creado_en__lt=inicio
        )
        .order_by("-creado_en", "-pk")
        .values("stock_resultante")[:1]
    )
    cierre_subquery = (
        MovimientoInventario.objects.filter(
            producto_id=OuterRef("pk"), creado_en__lt=fin_exclusivo
        )
        .order_by("-creado_en", "-pk")
        .values("stock_resultante")[:1]
    )
    productos_stock = list(
        Producto.objects.annotate(
            apertura=Subquery(apertura_subquery),
            cierre=Subquery(cierre_subquery),
        ).values(
            "id",
            "categoria_id",
            "marca_id",
            "apertura",
            "cierre",
            categoria_nombre=F("categoria__nombre"),
            marca_nombre=F("marca__nombre"),
        )
    )
    unidades_por_producto = {
        producto_id: unidades
        for producto_id, unidades in salidas.items()
    }

    reparaciones_resueltas = OrdenServicio.objects.filter(
            estado=EstadoOrdenServicio.ENTREGADO,
            fecha_entrega__gte=inicio,
            fecha_entrega__lt=fin_exclusivo,
        )
    resumen_reparaciones = reparaciones_resueltas.aggregate(
        promedio=Avg(
            ExpressionWrapper(
                F("fecha_entrega") - F("creado_en"),
                output_field=DurationField(),
            )
        ),
        cantidad=Count("pk"),
    )

    return {
        "fecha_inicio": fecha_inicio,
        "fecha_fin": fecha_fin,
        "ventas_netas": ventas_netas.quantize(CENTAVO),
        "costo_mercaderia_vendida": costo_total,
        "costo_mercaderia_vendida_parcial": costo_parcial,
        "margen_utilidad_real": margen,
        "margen_utilidad_porcentaje": margen_porcentaje,
        "alcance_margen": (
            "Utilidad bruta sobre costo directo de mercancía; no incluye gastos "
            "operativos, financieros ni tributarios no registrados como costo."
        ),
        "costos_completos": costos_completos,
        "costos_pendientes": costos_pendientes,
        "rotacion_por_categoria": _agregar_rotacion(
            productos_stock, unidades_por_producto, "categoria"
        ),
        "rotacion_por_marca": _agregar_rotacion(
            productos_stock, unidades_por_producto, "marca"
        ),
        "tiempo_promedio_resolucion": resumen_reparaciones["promedio"],
        "cantidad_reparaciones_resueltas": resumen_reparaciones["cantidad"],
        "metodo_costeo": (
            "Costo serializado individual; costo unitario histórico del movimiento "
            "SALIDA_VENTA para artículos no serializados."
        ),
        "metodo_rotacion": (
            "Unidades SALIDA_VENTA facturadas / promedio simple del stock de apertura "
            "y cierre por producto, agrupado por clasificación actual."
        ),
    }
