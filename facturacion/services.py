"""Capa de servicios de facturación electrónica en línea (SIN - Bolivia).

Este módulo es el **único punto autorizado** para emitir facturas. Las vistas
y formularios (aún no implementados) solo validan la entrada, invocan
`orquestar_venta_facturada()` y muestran el resultado.

Flujo implementado (AGENTS.md, «Desvinculación de pasarela y emisión de
facturas»):

1. Se confirma el pago de la reserva y se descuenta el stock físico mediante
   `inventario.services.confirmar_reserva()`. Inventario no conoce al SIN.
2. Se construye una instantánea comercial (`VentaFiscal`) y el XML de la
   modalidad **Electrónica en Línea** (Ley N.° 843 y RND N.° 102100000011).
3. Se firma el XML. Sin firma no hay documento fiscal válido y toda la
   operación se revierte.
4. Se envía al SIN. Si el servicio no responde, la factura se persiste en
   estado `CONTINGENCIA_FUERA_DE_LINEA`, vinculada a un evento con su marca de
   inicio, y el punto de venta puede seguir operando.
5. Si el SIN rechaza el documento, se revierte la venta completa: no se
   consolida stock ni se guarda una factura inválida.

Advertencias de alcance
-----------------------
* El envío al SIN, la firma XMLDSig y el CUF son **simulados/provisionales**.
  Están aislados en `_enviar_al_sin`, `_firmar_xml` y `_generar_cuf` para
  reemplazarlos por la integración real sin tocar la orquestación.
* La llamada al SIN ocurre dentro de la transacción para mantener la
  atomicidad del Sprint. En producción conviene un patrón *outbox* o mover la
  llamada de red fuera del bloqueo de la secuencia.
"""

from __future__ import annotations

import hashlib
import logging
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.utils import timezone

from inventario.exceptions import ProductoNoEncontrado, ReservaNoEncontrada
from inventario.models import ItemSerializado, Producto, Reserva
from inventario.services import confirmar_reserva

from .exceptions import (
    DatosClienteInvalidos,
    ErrorFirmaDigital,
    ErrorGeneracionXML,
    FacturaRechazadaError,
    FacturacionError,
    FacturaYaEmitida,
    SINServicioNoDisponible,
)
from .models import (
    EstadoFactura,
    EventoContingencia,
    Factura,
    ModalidadFactura,
    SecuenciaFactura,
)

logger = logging.getLogger(__name__)

__all__ = [
    "DatosClienteFiscal",
    "RespuestaSIN",
    "VentaFiscal",
    "finalizar_evento_contingencia",
    "orquestar_venta_facturada",
]

#: Precisión monetaria del sistema (bolivianos con dos decimales).
CENTAVO = Decimal("0.01")

#: Tasa de IVA vigente en Bolivia (Ley N.° 843).
IVA_POR_DEFECTO = Decimal("13.00")

#: Longitud del Código Único de Factura según la RND N.° 102100000011.
LONGITUD_CUF = 49

#: Códigos del catálogo de tipos de documento de identidad del SIN.
_CODIGOS_TIPO_DOCUMENTO = {
    "1": "1",  # NIT
    "NIT": "1",
    "2": "2",  # Cédula de identidad
    "CI": "2",
    "3": "3",  # Cédula de extranjería
    "CEX": "3",
    "4": "4",  # Pasaporte
    "PAS": "4",
    "5": "5",  # Otro documento
    "OD": "5",
}

_TIPO_DOCUMENTO_POR_DEFECTO = "1"


# ---------------------------------------------------------------------------
# Contratos de entrada y salida
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DatosClienteFiscal:
    """Datos del cliente ya normalizados y validados para el SIN."""

    nit: str
    razon_social: str
    codigo_tipo_documento: str = _TIPO_DOCUMENTO_POR_DEFECTO
    complemento: str = ""
    email: str = ""


@dataclass(frozen=True, slots=True)
class VentaFiscal:
    """Instantánea comercial que se convierte en factura y en XML.

    Se construye una sola vez, dentro de la transacción, para que el XML y la
    fila de `Factura` describan exactamente la misma operación.
    """

    reserva_id: int
    numero_factura: int
    cuf: str
    cufd: str
    fecha_emision: datetime
    sucursal: int
    punto_venta: int
    modalidad: str
    producto_sku: str
    producto_nombre: str
    cantidad: int
    precio_unitario: Decimal
    descuento: Decimal
    importe_total: Decimal
    importe_base_credito_fiscal: Decimal
    importe_iva: Decimal
    tasa_iva: Decimal
    cliente: DatosClienteFiscal
    series: tuple[str, ...]
    usuario_id: int


@dataclass(frozen=True, slots=True)
class RespuestaSIN:
    """Respuesta simulada del Servicio de Impuestos Nacionales."""

    aceptada: bool
    codigo_recepcion: str = ""
    mensaje: str = ""


# ---------------------------------------------------------------------------
# Utilidades internas
# ---------------------------------------------------------------------------
def _config(nombre: str, defecto: Any) -> Any:
    """Lee una configuración fiscal con un valor por defecto explícito."""
    return getattr(settings, nombre, defecto)


def _entero_config(nombre: str, defecto: int) -> int:
    return int(_config(nombre, defecto))


def _decimal_config(nombre: str, defecto: Decimal) -> Decimal:
    return Decimal(str(_config(nombre, defecto)))


def _normalizar_datos_cliente(
    datos: Mapping[str, Any] | None,
) -> DatosClienteFiscal:
    """Valida y normaliza el diccionario `datos_cliente_sin`.

    Claves admitidas:

    * ``nit`` (obligatoria): solo dígitos, máximo 15. ``"0"`` representa al
      consumidor final.
    * ``razon_social``: obligatoria salvo cuando el NIT es ``"0"``.
    * ``codigo_tipo_documento``: ``1``/``NIT``, ``2``/``CI``, ``3``/``CEX``,
      ``4``/``PAS`` o ``5``/``OD``. Por defecto ``1``.
    * ``complemento``: opcional, hasta dos caracteres alfanuméricos.
    * ``email``: opcional, se valida su formato.
    """
    if not isinstance(datos, Mapping):
        raise DatosClienteInvalidos(
            "se esperaba un diccionario con las claves «nit» y «razon_social»"
        )

    nit = str(datos.get("nit", "") or "").strip()
    if not nit:
        raise DatosClienteInvalidos("el NIT o documento de identidad es obligatorio")
    if not nit.isdigit() or len(nit) > 15:
        raise DatosClienteInvalidos(
            "el NIT debe contener solo dígitos y tener como máximo 15 caracteres"
        )

    razon_social = str(datos.get("razon_social", "") or "").strip()
    if not razon_social:
        if nit == "0":
            razon_social = "CONSUMIDOR FINAL"
        else:
            raise DatosClienteInvalidos(
                "la razón social es obligatoria cuando el NIT no es «0»"
            )
    if len(razon_social) > 200:
        raise DatosClienteInvalidos("la razón social supera los 200 caracteres")

    tipo_crudo = str(
        datos.get("codigo_tipo_documento", _TIPO_DOCUMENTO_POR_DEFECTO) or ""
    ).strip().upper()
    codigo_tipo = _CODIGOS_TIPO_DOCUMENTO.get(tipo_crudo)
    if codigo_tipo is None:
        raise DatosClienteInvalidos(
            "el tipo de documento debe ser 1 (NIT), 2 (CI), 3 (CEX), 4 (PAS) o 5 (OD)"
        )

    complemento = str(datos.get("complemento", "") or "").strip().upper()
    if len(complemento) > 2:
        raise DatosClienteInvalidos(
            "el complemento del documento admite como máximo 2 caracteres"
        )
    if complemento and not complemento.isalnum():
        raise DatosClienteInvalidos(
            "el complemento del documento solo admite letras y números"
        )

    email = str(datos.get("email", "") or "").strip()
    if email:
        try:
            validate_email(email)
        except DjangoValidationError as exc:
            raise DatosClienteInvalidos(
                "el correo electrónico del cliente no es válido"
            ) from exc

    return DatosClienteFiscal(
        nit=nit,
        razon_social=razon_social,
        codigo_tipo_documento=codigo_tipo,
        complemento=complemento,
        email=email,
    )


def _validar_usuario(usuario: Any) -> int:
    """Comprueba que el emisor sea un usuario real y devuelve su PK."""
    usuario_id = getattr(usuario, "pk", None)
    if not usuario_id:
        raise FacturacionError(
            "La emisión de una factura requiere un usuario de ventas autenticado.",
            code="usuario_requerido",
        )
    if not get_user_model().objects.filter(pk=usuario_id).exists():
        raise FacturacionError(
            f"No existe el usuario con identificador {usuario_id}.",
            code="usuario_no_encontrado",
        )
    return int(usuario_id)


def _calcular_importes(
    precio_unitario: Decimal,
    cantidad: int,
    tasa_iva: Decimal,
) -> tuple[Decimal, Decimal, Decimal]:
    """Calcula total, base crédito fiscal e IVA con el precio IVA incluido.

    En Bolivia el precio de venta al público incluye el 13 % de IVA. Por eso la
    base imponible se obtiene dividiendo el total entre ``1 + tasa/100`` y el
    IVA es la diferencia, de modo que ``base + IVA = total`` siempre se cumpla.
    """
    total = (precio_unitario * cantidad).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    factor = Decimal("1") + (tasa_iva / Decimal("100"))
    base = (total / factor).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    iva = (total - base).quantize(CENTAVO, rounding=ROUND_HALF_UP)
    return total, base, iva


def _generar_cuf(
    *,
    nit_emisor: str,
    fecha_emision: datetime,
    sucursal: int,
    punto_venta: int,
    numero_factura: int,
    importe_total: Decimal,
) -> str:
    """Genera un CUF **provisional** de 49 dígitos.

    El CUF oficial se compone de campos codificados y un dígito verificador
    módulo 11, y requiere parámetros que entrega el SIN. Mientras no exista la
    integración real, se usa un hash determinista con la misma longitud para
    que la base de datos pueda exigir unicidad. **No es un CUF válido ante el
    SIN.**
    """
    semilla = "|".join(
        [
            nit_emisor,
            fecha_emision.isoformat(),
            str(sucursal),
            str(punto_venta),
            str(numero_factura),
            f"{importe_total:.2f}",
        ]
    )
    digest = hashlib.sha256(semilla.encode("utf-8")).hexdigest()
    numero = int(digest, 16) % (10**LONGITUD_CUF)
    return str(numero).zfill(LONGITUD_CUF)


def _siguiente_numero_factura(
    *,
    sucursal: int,
    punto_venta: int,
    tipo_documento: str = "FACTURA",
) -> int:
    """Incrementa y devuelve el correlativo del canal, con bloqueo de fila."""
    try:
        # Savepoint propio: si dos cajas crean la secuencia a la vez, la
        # restricción única decide y el perdedor reintenta con `get`.
        with transaction.atomic():
            secuencia, _ = SecuenciaFactura.objects.get_or_create(
                sucursal=sucursal,
                punto_venta=punto_venta,
                tipo_documento=tipo_documento,
            )
    except IntegrityError:
        secuencia = SecuenciaFactura.objects.get(
            sucursal=sucursal,
            punto_venta=punto_venta,
            tipo_documento=tipo_documento,
        )

    secuencia = SecuenciaFactura.objects.select_for_update().get(pk=secuencia.pk)
    secuencia.ultimo_numero += 1
    secuencia.save(update_fields=["ultimo_numero"])
    return secuencia.ultimo_numero


def _obtener_o_crear_evento_contingencia(
    *,
    motivo: str,
    usuario_id: int,
    ip_address: str | None,
) -> EventoContingencia:
    """Devuelve el evento abierto o crea uno nuevo si no existe."""
    evento = (
        EventoContingencia.objects.select_for_update()
        .filter(abierto=True)
        .order_by("-iniciado_en")
        .first()
    )
    if evento is not None:
        return evento

    try:
        with transaction.atomic():
            return EventoContingencia.objects.create(
                iniciado_en=timezone.now(),
                abierto=True,
                motivo=(motivo or "sin conectividad con el SIN")[:255],
                usuario_id=usuario_id,
                ip_address=ip_address,
            )
    except IntegrityError:
        # Otra caja abrió el evento entre la lectura y la inserción.
        return EventoContingencia.objects.select_for_update().get(abierto=True)


# ---------------------------------------------------------------------------
# XML fiscal (Ley N.° 843 / RND N.° 102100000011)
# ---------------------------------------------------------------------------
def _texto_decimal(valor: Decimal) -> str:
    return f"{valor:.2f}"


def _formato_fecha(fecha: datetime) -> str:
    """Formatea la fecha como ``AAAA-MM-DDThh:mm:ss.sss-04:00``."""
    local = timezone.localtime(fecha)
    base = local.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
    offset = local.strftime("%z") or "-0400"
    return f"{base}{offset[:3]}:{offset[3:]}"


def _agregar(padre: ET.Element, etiqueta: str, valor: Any = "") -> ET.Element:
    hijo = ET.SubElement(padre, etiqueta)
    hijo.text = "" if valor is None else str(valor)
    return hijo


def _generar_xml_factura(venta: VentaFiscal) -> str:
    """Construye el XML de una factura electrónica en línea.

    La estructura sigue la modalidad **Electrónica en Línea** de la RND
    N.° 102100000011: cabecera con identificación del emisor, CUF/CUFD, datos
    del cliente, importes y leyenda; y uno o más nodos ``detalle`` con el
    producto, la cantidad, el precio y, cuando corresponde, el número de serie.

    Es un **placeholder estructurado**: los códigos de producto del SIN, el
    CUFD y la firma digital se completarán al conectar el servicio real.
    """
    try:
        raiz = ET.Element("facturaComputarizadaEnLinea")
        raiz.set("xmlns:xsi", "http://www.w3.org/2001/XMLSchema-instance")
        raiz.set(
            "xsi:noNamespaceSchemaLocation",
            "facturaComputarizadaEnLinea.xsd",
        )

        cabecera = ET.SubElement(raiz, "cabecera")
        _agregar(cabecera, "nitEmisor", _config("FACTURACION_NIT_EMISOR", "0"))
        _agregar(
            cabecera,
            "razonSocialEmisor",
            _config("FACTURACION_RAZON_SOCIAL", "NOTEBOOK CENTER"),
        )
        _agregar(cabecera, "municipio", _config("FACTURACION_MUNICIPIO", "La Paz"))
        _agregar(cabecera, "telefono", _config("FACTURACION_TELEFONO", ""))
        _agregar(cabecera, "numeroFactura", venta.numero_factura)
        _agregar(cabecera, "cuf", venta.cuf)
        _agregar(cabecera, "cufd", venta.cufd)
        _agregar(cabecera, "codigoSucursal", venta.sucursal)
        _agregar(cabecera, "direccion", _config("FACTURACION_DIRECCION", ""))
        _agregar(cabecera, "codigoPuntoVenta", venta.punto_venta)
        _agregar(cabecera, "fechaEmision", _formato_fecha(venta.fecha_emision))
        _agregar(cabecera, "nombreRazonSocial", venta.cliente.razon_social)
        _agregar(
            cabecera,
            "codigoTipoDocumentoIdentidad",
            venta.cliente.codigo_tipo_documento,
        )
        _agregar(cabecera, "numeroDocumento", venta.cliente.nit)
        _agregar(cabecera, "complemento", venta.cliente.complemento)
        _agregar(cabecera, "codigoCliente", venta.cliente.nit)
        _agregar(
            cabecera,
            "codigoMetodoPago",
            _config("FACTURACION_CODIGO_METODO_PAGO", "1"),
        )
        _agregar(cabecera, "numeroTarjeta", "")
        _agregar(cabecera, "montoTotal", _texto_decimal(venta.importe_total))
        _agregar(
            cabecera,
            "montoTotalSujetoIva",
            _texto_decimal(venta.importe_base_credito_fiscal),
        )
        _agregar(cabecera, "codigoMoneda", _config("FACTURACION_CODIGO_MONEDA", "1"))
        _agregar(cabecera, "tipoCambio", _config("FACTURACION_TIPO_CAMBIO", "1.00"))
        _agregar(cabecera, "montoTotalMoneda", _texto_decimal(venta.importe_total))
        _agregar(cabecera, "montoGiftCard", "0.00")
        _agregar(cabecera, "descuentoAdicional", _texto_decimal(venta.descuento))
        _agregar(
            cabecera,
            "codigoExcepcion",
            _config("FACTURACION_CODIGO_EXCEPCION", "-1"),
        )
        _agregar(cabecera, "caf", "")
        _agregar(
            cabecera,
            "leyenda",
            _config(
                "FACTURACION_LEYENDA",
                "Ley N.° 453: Tienes derecho a un trato equitativo y no discriminatorio.",
            ),
        )
        _agregar(cabecera, "usuario", venta.usuario_id)

        detalle = ET.SubElement(raiz, "detalle")
        _agregar(
            detalle,
            "actividadEconomica",
            _config("FACTURACION_ACTIVIDAD_ECONOMICA", "0"),
        )
        _agregar(
            detalle,
            "codigoProductoSin",
            _config("FACTURACION_CODIGO_PRODUCTO_SIN", "0"),
        )
        _agregar(detalle, "codigoProducto", venta.producto_sku)
        _agregar(detalle, "descripcion", venta.producto_nombre)
        _agregar(detalle, "cantidad", venta.cantidad)
        _agregar(
            detalle,
            "unidadMedida",
            _config("FACTURACION_UNIDAD_MEDIDA", "58"),
        )
        _agregar(detalle, "precioUnitario", _texto_decimal(venta.precio_unitario))
        _agregar(detalle, "montoDescuento", _texto_decimal(venta.descuento))
        _agregar(
            detalle,
            "subTotal",
            _texto_decimal(venta.importe_total - venta.descuento),
        )
        for serie in venta.series:
            _agregar(detalle, "numeroSerie", serie)

        cuerpo = ET.tostring(raiz, encoding="unicode")
        return '<?xml version="1.0" encoding="UTF-8"?>' + cuerpo
    except (TypeError, ValueError) as exc:
        raise ErrorGeneracionXML(
            f"No se pudo construir el XML fiscal: {exc}"
        ) from exc


def _firmar_xml(xml: str) -> str:
    """Firma el XML con el certificado digital del emisor.

    **Placeholder.** La firma real es un XMLDSig *enveloped* con el
    certificado ``.p12`` del contribuyente. Aquí solo se comprueba que el
    certificado esté configurado y se inserta un comentario con el digest
    SHA-256; **no es una firma válida ante el SIN**. Reemplazar esta función
    por la implementación con ``signxml``/``cryptography`` antes de producción.
    """
    if not bool(_config("FACTURACION_CERTIFICADO_DISPONIBLE", True)):
        raise ErrorFirmaDigital(
            "no hay certificado digital configurado para el emisor"
        )

    digest = hashlib.sha256(xml.encode("utf-8")).hexdigest()
    comentario = (
        "<!-- FIRMA_PROVISIONAL: reemplazar por XMLDSig con certificado .p12 "
        f"antes de produccion; digest_sha256={digest} -->"
    )
    cierre = "</facturaComputarizadaEnLinea>"
    if cierre not in xml:
        raise ErrorFirmaDigital("el XML no contiene el nodo raíz esperado")
    return xml.replace(cierre, comentario + cierre)


def _enviar_al_sin(xml_firmado: str, venta: VentaFiscal) -> RespuestaSIN:
    """Envía el XML al SIN y devuelve su respuesta.

    **Simulación controlada por configuración.** En producción esta función
    debe hablar con el servicio SOAP/REST del SIN, usando el CUFD vigente y el
    certificado del emisor. Para las pruebas:

    * ``FACTURACION_SIN_DISPONIBLE=False`` simula un corte de conectividad y
      activa la contingencia fuera de línea.
    * ``FACTURACION_SIN_RECHAZAR=True`` simula un rechazo de validación.
    """
    if not bool(_config("FACTURACION_SIN_DISPONIBLE", True)):
        raise SINServicioNoDisponible("modo simulado: el servicio no responde")

    if bool(_config("FACTURACION_SIN_RECHAZAR", False)):
        return RespuestaSIN(
            aceptada=False,
            mensaje="rechazo simulado: los datos del documento no son válidos",
        )

    digest = hashlib.sha256(xml_firmado.encode("utf-8")).hexdigest()
    return RespuestaSIN(
        aceptada=True,
        codigo_recepcion=f"SIM-{digest[:16].upper()}",
        mensaje=f"recepción simulada conforme para la factura {venta.numero_factura}",
    )


# ---------------------------------------------------------------------------
# Persistencia de la factura
# ---------------------------------------------------------------------------
def _persistir_factura(
    *,
    venta: VentaFiscal,
    xml_firmado: str,
    estado: str,
    ip_address: str | None,
    evento: EventoContingencia | None = None,
    codigo_recepcion: str = "",
) -> Factura:
    """Crea la fila inmutable de la factura a partir de la instantánea."""
    return Factura.objects.create(
        reserva_id=venta.reserva_id,
        numero=venta.numero_factura,
        cuf=venta.cuf,
        cufd=venta.cufd,
        codigo_recepcion=codigo_recepcion,
        estado=estado,
        fecha_emision=venta.fecha_emision,
        modalidad=venta.modalidad,
        sucursal=venta.sucursal,
        punto_venta=venta.punto_venta,
        nit_emisor=str(_config("FACTURACION_NIT_EMISOR", "0")),
        razon_social_emisor=str(
            _config("FACTURACION_RAZON_SOCIAL", "NOTEBOOK CENTER")
        ),
        nit_cliente=venta.cliente.nit,
        razon_social_cliente=venta.cliente.razon_social,
        codigo_tipo_documento_cliente=venta.cliente.codigo_tipo_documento,
        complemento_cliente=venta.cliente.complemento,
        email_cliente=venta.cliente.email,
        producto_sku=venta.producto_sku,
        producto_nombre=venta.producto_nombre,
        cantidad=venta.cantidad,
        precio_unitario=venta.precio_unitario,
        descuento=venta.descuento,
        importe_total=venta.importe_total,
        importe_base_credito_fiscal=venta.importe_base_credito_fiscal,
        importe_iva=venta.importe_iva,
        tasa_iva=venta.tasa_iva,
        xml_generado=xml_firmado,
        hash_xml=hashlib.sha256(xml_firmado.encode("utf-8")).hexdigest(),
        evento_contingencia=evento,
        contingencia_iniciada_en=evento.iniciado_en if evento else None,
        emitida_por_id=venta.usuario_id,
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# Servicio principal
# ---------------------------------------------------------------------------
def orquestar_venta_facturada(
    reserva_id: int,
    usuario_vendedor: Any,
    datos_cliente_sin: Mapping[str, Any] | None,
    *,
    ip_address: str | None = None,
    costo_unitario: Decimal | str | int | None = None,
) -> Factura:
    """Consolida la venta y emite su factura electrónica en línea.

    Args:
        reserva_id: Reserva cuyo pago fue verificado por el área de ventas.
        usuario_vendedor: Usuario autenticado que emite la factura (auditoría).
        datos_cliente_sin: Diccionario con los datos fiscales del cliente. Ver
            `_normalizar_datos_cliente` para las claves admitidas.
        ip_address: IP del operador, para la bitácora obligatoria.
        costo_unitario: Costo unitario histórico aplicado a la salida. Se deja
            nulo si aún no se ha definido/verificado el método de valoración.

    Returns:
        La `Factura` creada. Su estado será `EMITIDA` si el SIN respondió, o
        `CONTINGENCIA_FUERA_DE_LINEA` si el servicio no estaba disponible.

    Raises:
        DatosClienteInvalidos: Faltan datos fiscales o no son válidos.
        ReservaNoEncontrada: La reserva no existe.
        ReservaVencida: El TTL expiró antes de confirmar el pago.
        ReservaInvalida: La reserva ya fue liberada/cancelada.
        FacturaYaEmitida: La reserva ya tiene una factura.
        ErrorFirmaDigital: No hay certificado o la firma falló.
        FacturaRechazadaError: El SIN rechazó el documento; se revierte todo.
    """
    datos = _normalizar_datos_cliente(datos_cliente_sin)
    usuario_id = _validar_usuario(usuario_vendedor)

    sucursal = _entero_config("FACTURACION_SUCURSAL", 0)
    punto_venta = _entero_config("FACTURACION_PUNTO_VENTA", 0)
    tasa_iva = _decimal_config("FACTURACION_TASA_IVA", IVA_POR_DEFECTO)
    cufd = str(_config("FACTURACION_CUFD", "") or "")
    modalidad = ModalidadFactura.ELECTRONICA_EN_LINEA

    with transaction.atomic():
        # Lectura sin bloqueo solo para conocer el producto y respetar el orden
        # global de bloqueo: Producto → Reserva → SecuenciaFactura → Evento.
        producto_id = (
            Reserva.objects.filter(pk=reserva_id)
            .values_list("producto_id", flat=True)
            .first()
        )
        if producto_id is None:
            raise ReservaNoEncontrada(reserva_id)

        try:
            Producto.objects.select_for_update().get(pk=producto_id)
        except Producto.DoesNotExist as exc:  # defensa ante datos corruptos
            raise ProductoNoEncontrado(producto_id) from exc

        # Se comprueba después de bloquear el producto: dos cajas que intenten
        # facturar la misma reserva se serializan y la segunda ve la factura.
        factura_existente = Factura.objects.filter(reserva_id=reserva_id).first()
        if factura_existente is not None:
            raise FacturaYaEmitida(factura_existente.numero)

        # Inventario consolida el pago y descuenta el stock físico. El módulo
        # de almacenes no conoce al SIN: la integración fiscal queda aquí.
        reserva = confirmar_reserva(
            reserva_id,
            usuario=usuario_vendedor,
            referencia="Factura electrónica en línea",
            ip_address=ip_address,
            costo_unitario=costo_unitario,
        )
        producto = Producto.objects.get(pk=producto_id)  # fila aún bloqueada

        numero = _siguiente_numero_factura(
            sucursal=sucursal,
            punto_venta=punto_venta,
        )
        fecha_emision = timezone.now()
        importe_total, base, iva = _calcular_importes(
            producto.precio_venta,
            reserva.cantidad,
            tasa_iva,
        )
        cuf = _generar_cuf(
            nit_emisor=str(_config("FACTURACION_NIT_EMISOR", "0")),
            fecha_emision=fecha_emision,
            sucursal=sucursal,
            punto_venta=punto_venta,
            numero_factura=numero,
            importe_total=importe_total,
        )

        series: tuple[str, ...] = ()
        if producto.es_serializado:
            series = tuple(
                reserva.items_serializados.filter(
                    estado=ItemSerializado.Estado.VENDIDO
                )
                .order_by("numero_serie")
                .values_list("numero_serie", flat=True)
            )

        venta = VentaFiscal(
            reserva_id=reserva.pk,
            numero_factura=numero,
            cuf=cuf,
            cufd=cufd,
            fecha_emision=fecha_emision,
            sucursal=sucursal,
            punto_venta=punto_venta,
            modalidad=modalidad,
            producto_sku=producto.sku,
            producto_nombre=producto.nombre,
            cantidad=reserva.cantidad,
            precio_unitario=producto.precio_venta,
            descuento=Decimal("0.00"),
            importe_total=importe_total,
            importe_base_credito_fiscal=base,
            importe_iva=iva,
            tasa_iva=tasa_iva,
            cliente=datos,
            series=series,
            usuario_id=usuario_id,
        )

        xml = _generar_xml_factura(venta)
        xml_firmado = _firmar_xml(xml)

        try:
            respuesta = _enviar_al_sin(xml_firmado, venta)
        except SINServicioNoDisponible as exc:
            # Contingencia: la venta ya está consolidada y la factura se
            # guarda localmente para su reenvío posterior. No se revierte.
            evento = _obtener_o_crear_evento_contingencia(
                motivo=str(exc),
                usuario_id=usuario_id,
                ip_address=ip_address,
            )
            factura = _persistir_factura(
                venta=venta,
                xml_firmado=xml_firmado,
                estado=EstadoFactura.CONTINGENCIA_FUERA_DE_LINEA,
                ip_address=ip_address,
                evento=evento,
            )
            logger.warning(
                "Factura #%s en contingencia fuera de línea: reserva=%s evento=%s "
                "producto=%s cantidad=%d total=%s",
                factura.pk,
                reserva.pk,
                evento.pk,
                producto.sku,
                reserva.cantidad,
                factura.importe_total,
            )
        else:
            if not respuesta.aceptada:
                # Un rechazo invalida el documento: se revierte stock y factura.
                raise FacturaRechazadaError(
                    respuesta.mensaje or "el SIN no informó el motivo del rechazo"
                )

            factura = _persistir_factura(
                venta=venta,
                xml_firmado=xml_firmado,
                estado=EstadoFactura.EMITIDA,
                ip_address=ip_address,
                codigo_recepcion=respuesta.codigo_recepcion,
            )
            logger.info(
                "Factura #%s emitida: reserva=%s producto=%s cantidad=%d total=%s "
                "base=%s iva=%s cuf=%s recepcion=%s usuario=%s",
                factura.pk,
                reserva.pk,
                producto.sku,
                reserva.cantidad,
                factura.importe_total,
                factura.importe_base_credito_fiscal,
                factura.importe_iva,
                factura.cuf,
                factura.codigo_recepcion,
                usuario_id,
            )

    return factura


def finalizar_evento_contingencia(
    evento_id: int,
    *,
    usuario: Any = None,
    ip_address: str | None = None,
) -> EventoContingencia:
    """Cierra el evento de contingencia cuando se restablece la conexión.

    No reenvía las facturas: deja el evento con su marca de fin para que el
    proceso de reenvío masivo (siguiente incremento) las procese. Es
    idempotente: cerrar un evento ya cerrado devuelve el registro sin cambios.

    Raises:
        FacturacionError: El evento no existe.
    """
    with transaction.atomic():
        try:
            evento = EventoContingencia.objects.select_for_update().get(pk=evento_id)
        except EventoContingencia.DoesNotExist as exc:
            raise FacturacionError(
                f"No existe el evento de contingencia #{evento_id}.",
                code="evento_no_encontrado",
            ) from exc

        if not evento.abierto:
            return evento

        evento.finalizado_en = timezone.now()
        evento.abierto = False
        evento.save(update_fields=["finalizado_en", "abierto", "actualizado_en"])

    logger.info(
        "Evento de contingencia #%s cerrado: inicio=%s fin=%s usuario=%s ip=%s",
        evento.pk,
        evento.iniciado_en.isoformat(),
        evento.finalizado_en.isoformat(),
        getattr(usuario, "pk", None),
        ip_address,
    )
    return evento
