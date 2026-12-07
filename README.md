# Sistema web de planificación de recursos empresariales con módulo de comercio electrónico

## Caso: Notebook Center

- **Autor:** Univ. Felsamber Medina Quispe
- **Programa:** Licenciatura en Ingeniería de Sistemas
- **Repositorio público:** [Felsamber/notebook-center-erp](https://github.com/Felsamber/notebook-center-erp).
- **Descripción:** prototipo web que integra procesos de ventas, inventario, compras y servicio técnico con un canal de comercio electrónico sobre una fuente de datos común.
- **Tecnologías:** Python, Django, PostgreSQL, HTML, Tailwind CSS, HTMX y Alpine.js.

## Problema, objetivo y beneficiarios

Notebook Center gestiona procesos comerciales, inventario y servicio técnico
mediante registros manuales y dispersos que no se actualizan cuando ocurre la
operación. Esto dificulta conocer las existencias, reponer productos a tiempo,
reconstruir el historial de los equipos y disponer de información para decidir.

**Objetivo general:** desarrollar un sistema ERP web con canal de comercio
electrónico para Notebook Center, mediante un modelo de datos relacional
normalizado, una arquitectura en capas con capa de servicios y control
transaccional de existencias, integrando ventas, inventario, compras, servicio
técnico y venta en línea.

Los beneficiarios directos previstos son el propietario y los seis trabajadores
de la empresa: ventas, almacén y laboratorio técnico. Los clientes son
beneficiarios indirectos por la consulta de disponibilidad y la trazabilidad de
las reparaciones.

## Idea de solución y componentes

La propuesta registra cada operación una sola vez en una aplicación web. El
panel de gestión y la tienda electrónica utilizan la misma base PostgreSQL y
los servicios transaccionales del ERP. Sus componentes principales son:

- **Inventario y almacenes:** catálogo, existencias, unidades serializadas y
  kardex inmutable.
- **Ventas y facturación:** consolidación de reservas y generación del
  comprobante fiscal conforme al alcance actual del prototipo.
- **Compras:** proveedores, órdenes y recepción de mercadería.
- **Servicio técnico y garantías:** órdenes vinculadas al equipo serializado y a
  su venta de origen.
- **Comercio electrónico:** catálogo, carrito y pedido con reserva temporal de
  existencias.
- **Reportería y administración:** indicadores de gestión y administración
  restringida por rol.

## Demostración del prototipo

La tienda está disponible en `/tienda/` después de iniciar el servidor. Para
preparar los datos de demostración en una base local vacía:

```bash
python manage.py migrate
python manage.py seed_sistema
python manage.py runserver
```

`seed_sistema` usa datos ficticios por defecto. Crea tres productos base con 10
unidades serializadas cada uno y seis modelos gamer de catálogo con stock cero,
pues no se ha confirmado su existencia física. Las cuentas nuevas reciben
contraseñas aleatorias que el comando muestra una sola vez; deben guardarse de
forma segura. Los datos institucionales reales solo deben configurarse en el
`.env` local con autorización y nunca publicarse.

**Escenario: pedido web de una unidad**

1. Abrir `http://127.0.0.1:8000/tienda/` y agregar una unidad de
   `LAP-LEN-001` al carrito.
2. Iniciar sesión con una cuenta de demostración generada por el seed, continuar
   al checkout e ingresar una dirección de entrega de prueba.
3. Confirmar el pedido.

**Resultado esperado en una base recién sembrada:** se crea un pedido en estado
`PENDIENTE` y una reserva `ACTIVA` por una unidad; las existencias físicas de
`LAP-LEN-001` permanecen en 10 y las reservadas aumentan de 0 a 1. No se emite
factura en este paso. La reserva expira según el TTL configurado.

No hay una aplicación Django desplegada en un servidor público. Para la
demostración, ejecutar los pasos anteriores localmente desde el repositorio
público.

## Resultados esperados y evaluación futura

Las metas siguientes son **criterios propuestos**, no resultados ya medidos:

| Indicador | Meta de evaluación |
|---|---:|
| Tiempo para registrar una venta | Menos de 1 minuto |
| Exactitud del inventario | Igual o superior al 95 % |
| Ventas registradas el mismo día | 100 % |
| Disponibilidad de reportes | En todo momento |
| Trazabilidad de órdenes de servicio | 100 % |
| Canales de venta operativos | Presencial y en línea |
| Sobreventa de unidades serializadas | 0 casos por período |

El diseño metodológico contempla una línea base manual del **24 de mayo al 18
de junio de 2027**, estabilización entre el **21 de junio y el 2 de julio**, y
medición posterior del **5 al 30 de julio de 2027**. Estas mediciones aún no se
han realizado; no se presentan resultados ni se atribuyen cambios al sistema.

## Alcance y limitaciones del prototipo

- El envío al SIN, la firma digital y algunos datos fiscales son simulados o
  provisionales; no representan una integración fiscal productiva.
- La confirmación del pago es manual y no se integra una pasarela bancaria.
- Los costos de adquisición de los modelos gamer están pendientes de cotización
  real. Sus precios de venta son referencias de marketplace convertidas a Bs;
  no incluyen importación, envío, impuestos ni margen comercial.
- El seed usa números de serie de demostración. No deben confundirse con
  inventario físico real.
- La evaluación con usuarios, la línea base, la medición posterior y la
  validación definitiva están pendientes según el cronograma metodológico.

## Estructura

```
ERP_code/
├── config/                 # Configuración, URLs, WSGI/ASGI
│   ├── settings.py         # PostgreSQL, es-BO, America/La_Paz, seguridad
│   └── urls.py             # Panel /admin/ y tienda pública /tienda/
├── core/                   # Piezas transversales
│   ├── models.py           # TimeStampedModel + BitacoraAuditoria (append-only)
│   ├── exceptions.py       # RegistroInmutable
│   └── admin.py            # Bitácora de auditoría en solo lectura
├── usuarios/               # Usuario personalizado con roles del negocio
│   └── models.py           # PROPIETARIO, ADMIN, GERENTE, VENTAS, ALMACEN, LABORATORIO
├── inventario/             # Módulo del Sprint 1
│   ├── models.py           # Categoria, Marca, Almacen, Producto,
│   │                       # ItemSerializado, MovimientoInventario (kardex),
│   │                       # Reserva (retención temporal con TTL), costo unitario
│   ├── services.py         # Única vía de mutación de stock y reservas
│   ├── exceptions.py       # Errores de dominio del inventario
│   ├── admin.py            # Panel con stock, kardex y reservas de solo lectura
│   ├── management/commands/liberar_expirados.py  # Tarea programada del TTL
│   │                       # (liberar_reservas.py se conserva como alias)
│   └── tests.py            # Pruebas de invariantes y servicios
├── facturacion/            # Módulo del Sprint 2
│   ├── models.py           # Factura, EventoContingencia, SecuenciaFactura
│   ├── services.py         # Orquestación venta → XML → firma → SIN
│   ├── exceptions.py       # Errores fiscales (firma, SIN, rechazo)
│   ├── admin.py            # Facturas y eventos en solo lectura
│   └── tests.py            # Emisión, contingencia, reversión e inmutabilidad
├── compras/                # Módulo del Sprint 3
│   ├── models.py           # Proveedor, OrdenCompra, DetalleOrdenCompra
│   ├── services.py         # Aprobación formal + recepción unificada
│   ├── exceptions.py       # Errores de estados, aprobación y recepción
│   ├── admin.py            # Acción de solicitud y órdenes en solo lectura
│   └── tests.py            # Aprobación, bitácora, recepción e invariantes
├── servicio_tecnico/       # Módulo del Sprint 4
│   ├── models.py           # Garantia, OrdenServicio, ConsumoRepuesto,
│   │                       # SecuenciaOrdenServicio
│   ├── services.py         # Apertura atómica + consumo de repuestos
│   ├── exceptions.py       # Errores de equipo, garantía y consumo
│   ├── admin.py            # Órdenes, garantías y consumos en solo lectura
│   └── tests.py            # Cobertura, correlativo y kardex de repuestos
├── comercio_electronico/   # Módulo del Sprint 5
│   ├── models.py           # Pedido web (cabecera) y secuencia correlativa
│   ├── services.py         # Catálogo, carrito y checkout sobre inventario
│   ├── views.py            # Catálogo público, carrito y confirmación
│   ├── exceptions.py       # Carrito vacío, producto no disponible y pedido inválido
│   ├── urls.py             # Rutas de /tienda/
│   ├── admin.py            # Pedidos web en solo lectura
│   └── tests.py            # Filtrado, carrito, atomicidad y stock agotado
├── templates/base_tienda.html # Layout de la tienda, tema dual y navegación
├── reporteria/             # Tablero de gestión Sprint 6
│   ├── services.py         # Agregaciones financieras, inventario y taller
│   ├── views.py            # Acceso restringido a Propietario/Administración
│   ├── urls.py             # Ruta /gestion/
│   └── tests.py            # Métricas y autorización por rol
├── templates/tienda/       # Plantillas de la tienda pública
├── static/tienda/          # Hoja de estilos de la tienda
├── manage.py
├── requirements.txt
└── .env.example
```

## Puesta en marcha

```bash
python -m venv .venv
.venv\Scripts\activate          # Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # Linux: cp .env.example .env
```

Cree la base de datos en PostgreSQL y ajuste `.env`. Luego:

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

## Decisiones de diseño relevantes

| Regla de `AGENTS.md` | Implementación |
|---|---|
| Service Layer obligatorio | `inventario/services.py` es el único lugar que modifica `existencias` y reservas. `views.py` aún no existe y el admin muestra el stock en solo lectura. |
| Última unidad / concurrencia | `transaction.atomic()` + `select_for_update()` sobre la fila del producto antes de leer y escribir. |
| Existencias nunca negativas | `CheckConstraint ck_inventario_producto_existencias_no_negativas` en PostgreSQL (segunda barrera, independiente del código). |
| Reserva temporal (TTL) | `Reserva` retiene unidades en `existencias_reservadas` (y ítems `RESERVADO` si hay series). `liberar_reserva_expirada()` revierte el TTL de forma idempotente. Vigencia configurable con `RESERVA_TTL_MINUTOS` (30 por defecto). |
| Confirmación de pago | `confirmar_reserva()` consume la retención, descuenta el stock físico con asiento `SALIDA_VENTA` y marca los ítems como `VENDIDO`. Idempotente y protegido contra reservas vencidas. |
| Trazabilidad unitaria | `ItemSerializado.numero_serie` con `unique=True` y estados controlados por `CheckConstraint`. |
| Inmutabilidad | `MovimientoInventario` bloquea `save()` sobre registros existentes, `delete()` y `QuerySet.delete()/update()`. |
| Bitácoras obligatorias | Cada asiento guarda usuario, fecha/hora del servidor (`auto_now_add`) e IP del operador. |
| Emisión fiscal desacoplada | `facturacion.services.orquestar_venta_facturada()` confirma la reserva, genera el XML, firma y envía al SIN. Inventario no importa nada de facturación. |
| Contingencia fuera de línea | Si el SIN no responde, la factura queda en `CONTINGENCIA_FUERA_DE_LINEA` con un `EventoContingencia` (inicio/fin) y la venta sigue operando. |
| Recepción de compras unificada | `compras.services.registrar_recepcion_orden()` no escribe stock: itera los detalles y delega en `inventario.services.registrar_ingreso_compra()` dentro de una sola transacción. |

### ¿Por qué el kardex guarda `stock_anterior` y `stock_resultante`?

Además de la variación (`delta`), la base de datos exige
`stock_resultante = stock_anterior + delta`. Así, un error de cálculo en el
futuro no puede producir un historial aritméticamente inconsistente: PostgreSQL
rechaza el asiento.

## Liberación automática de reservas vencidas (TTL)

El comando canónico es `liberar_expirados` (Sprint 5); `liberar_reservas` se
conserva como alias retrocompatible. Busca reservas `ACTIVA` con
`expira_en <= timezone.now()` e invoca `liberar_reserva_expirada()` por cada una,
siempre en su propia transacción:

```bash
python manage.py liberar_expirados            # libera todas las vencidas
python manage.py liberar_expirados --dry-run  # simula, no modifica nada
python manage.py liberar_expirados --limite 200 -v 2
```

Programación sugerida con **cron** (cada 5 minutos):

```cron
*/5 * * * * cd /var/www/erp && /var/www/erp/.venv/bin/python manage.py liberar_expirados --limite 500 >> /var/log/erp/reservas.log 2>&1
```

Alternativa con **systemd timer**:

```ini
# /etc/systemd/system/erp-reservas.service
[Unit]
Description=Liberar reservas web vencidas del ERP

[Service]
Type=oneshot
WorkingDirectory=/var/www/erp
ExecStart=/var/www/erp/.venv/bin/python manage.py liberar_expirados --limite 500
User=www-data
```

```ini
# /etc/systemd/system/erp-reservas.timer
[Unit]
Description=Ejecutar liberación de reservas cada 5 minutos

[Timer]
OnCalendar=*:0/5
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl enable --now erp-reservas.timer
```

El comando devuelve código de salida distinto de cero si alguna reserva falla,
de modo que el monitor de cron/systemd pueda alertar al administrador.

## Facturación electrónica en línea (Sprint 2)

La emisión vive en `facturacion.services.orquestar_venta_facturada()`:

```python
from facturacion.services import orquestar_venta_facturada

factura = orquestar_venta_facturada(
    reserva_id=reserva.pk,
    usuario_vendedor=usuario,
    datos_cliente_sin={
        "nit": "123456789",
        "razon_social": "Cliente S.R.L.",
        "codigo_tipo_documento": "NIT",
        "email": "cliente@example.com",
    },
    ip_address="192.168.1.10",
)
```

El servicio:

1. Confirma el pago con `inventario.services.confirmar_reserva()` y descuenta el stock.
2. Construye una instantánea comercial (`VentaFiscal`) y el XML de la modalidad
   Electrónica en Línea (Ley N.° 843 / RND N.° 102100000011).
3. Firma el XML y lo envía al SIN.
4. Si el SIN responde, guarda la factura en estado `EMITIDA`.
5. Si el SIN no responde, guarda la factura en
   `CONTINGENCIA_FUERA_DE_LINEA`, vinculada a un `EventoContingencia` con su
   marca de inicio, y el punto de venta continúa operando.
6. Si el SIN rechaza el documento o falla la firma, revierte la venta completa:
   no se consolida stock ni se guarda una factura inválida.

`finalizar_evento_contingencia()` registra el fin del corte. El reenvío masivo
de las facturas pendientes queda para el siguiente incremento.

### Alcance y placeholders fiscales

El CUF, la firma XMLDSig y el envío al SIN están **simulados** y aislados en
`_generar_cuf()`, `_firmar_xml()` y `_enviar_al_sin()`. Antes de producción se
deben sustituir por el algoritmo oficial del SIN, un certificado `.p12` y el
cliente SOAP/REST correspondiente. Los datos del emisor se configuran en `.env`
(sección `FACTURACION_*`).

## Compras y proveedores (Sprint 3)

El flujo tiene dos actos administrativos: la **aprobación formal** del pedido y
la **recepción** de la mercadería. Ninguno de los dos se ejecuta editando el
campo `estado` desde el panel: ambos pasan por `compras.services`.

### Aprobación formal (BORRADOR → SOLICITADA)

```python
from compras.services import solicitar_orden_compra

orden = solicitar_orden_compra(
    orden_id=orden.pk,
    usuario_autorizador=gerente,
    ip_address="192.168.1.10",
)
```

El servicio:

1. Abre `transaction.atomic()` y bloquea la orden con `select_for_update()`.
2. Exige un usuario activo con rol **Gerencia** o **Administración** (los
   superusuarios también están habilitados) y valida la IP del operador.
3. Rechaza órdenes que no estén en `BORRADOR`, proveedores inactivos, órdenes
   sin líneas, productos inactivos, líneas con unidades ya recibidas y precios
   de compra en cero.
4. Cambia el estado a `SOLICITADA` y congela el proveedor, el responsable y la
   observación; solo quedan habilitadas las transiciones de estado del flujo.
5. Inserta un asiento en `core.BitacoraAuditoria` con la marca de tiempo exacta
   del servidor, el usuario responsable, la IP, los estados anterior y nuevo y
   un `detalle` JSON con proveedor, líneas, subtotales y total estimado.

La bitácora es de solo anexado: `save()`, `delete()`, `QuerySet.update()` y
`QuerySet.delete()` están bloqueados. Una corrección se documenta con un nuevo
asiento, nunca alterando el anterior.

### Recepción de mercadería (SOLICITADA → RECIBIDA)

La recepción vive en `compras.services.registrar_recepcion_orden()`:

```python
from compras.services import registrar_recepcion_orden

orden = registrar_recepcion_orden(
    orden_id=orden.pk,
    almacen_id=almacen.pk,
    usuario_operador=usuario_almacen,
    series_por_producto={
        producto_serializado.pk: ["SN-2026-0001", "SN-2026-0002"],
    },
)
```

El servicio:

1. Abre `transaction.atomic()` y bloquea la orden con `select_for_update()`.
2. Solo admite órdenes `SOLICITADA`; rechaza borradores, canceladas,
   inexistentes o sin detalles. Si ya estaba `RECIBIDA`, devuelve la orden sin
   tocar el stock (idempotencia).
3. Bloquea los detalles y los procesa ordenados por `producto_id` para respetar
   el orden global de bloqueo y evitar interbloqueos.
4. Por cada línea pendiente invoca
   `inventario.services.registrar_ingreso_compra()`, que incrementa existencias,
   escribe el asiento inmutable del kardex y crea los `ItemSerializado`.
5. Actualiza `cantidad_recibida`, marca la orden como `RECIBIDA` con
   `recibida_en` y confirma la transacción. Si cualquier línea falla, se
   revierte todo: stock, kardex, series y cantidades.

### Entidades y reglas

| Entidad | Reglas principales |
|---|---|
| `Proveedor` | NIT único y solo numérico; nombre único sin distinguir mayúsculas; `activo` para dar de baja sin borrar. |
| `OrdenCompra` | Estado `BORRADOR → SOLICITADA → RECIBIDA`, con `CANCELADA` terminal. La aprobación es obligatoria antes de recibir. Guarda el usuario responsable y `recibida_en`. Una orden que dejó el borrador no se edita ni se elimina. |
| `DetalleOrdenCompra` | Un producto por orden. `0 ≤ cantidad_recibida ≤ cantidad_pedida`. Tras la aprobación solo avanza `cantidad_recibida`; producto, cantidad pedida y precio quedan congelados. |
| `BitacoraAuditoria` | Registro transversal append-only con usuario, IP y timestamp del servidor. Solo lectura desde el admin. |

Las restricciones se validan tanto en el servicio como en PostgreSQL
(`CheckConstraint` y `UniqueConstraint`), por lo que un `INSERT` manual o una
carga masiva tampoco pueden descuadrar la orden ni saltarse la aprobación.

## Servicio técnico y garantías (Sprint 4)

Una orden de servicio solo puede abrirse sobre un equipo **vendido al cliente**
y vinculado a su factura de origen. El flujo no permite registrar una orden
aislada ni una garantía sin venta asociada.

### Venta de origen y cobertura

La venta de origen es la `facturacion.Factura` que consolidó el pago. La
`Garantia` vincula el `inventario.ItemSerializado` con esa factura y conserva
`fecha_inicio`, `fecha_fin` y un estado (`ACTIVA`, `VENCIDA`, `INVALIDADA`). La
base de datos impide dos garantías activas para el mismo equipo y dos garantías
del mismo equipo para la misma venta.

### Apertura de la orden

```python
from servicio_tecnico.services import abrir_orden_servicio

orden = abrir_orden_servicio(
    item_serializado_id=item.pk,
    cliente_id=cliente.pk,
    usuario_tecnico=tecnico,       # rol Laboratorio, Gerencia o Administración
    falla_reportada="El equipo no enciende.",
    ip_address="192.168.1.10",
)
```

El servicio:

1. Valida al técnico, la falla reportada y la IP del operador.
2. Abre `transaction.atomic()` y bloquea el equipo con
   `select_for_update(of=("self",))`.
3. Exige que el equipo esté `VENDIDO` y que no tenga otra orden abierta.
4. Busca la factura que vendió esa unidad concreta al cliente; si no existe,
   rechaza la apertura.
5. Calcula la cobertura: asocia la garantía `ACTIVA` solo si la fecha actual
   está dentro de `[fecha_inicio, fecha_fin]`. Si encontró una garantía activa
   ya vencida, la marca como `VENCIDA`.
6. Cambia el equipo a `EN_SERVICIO`, genera el correlativo `OS-000001` con
   `SecuenciaOrdenServicio` bloqueada y crea la orden en estado `RECEPCION`.
7. Registra en `core.BitacoraAuditoria` el usuario, la IP, la venta de origen,
   la garantía aplicada y la falla reportada.

La orden congela el equipo, el cliente, el técnico, la garantía, la falla y la
fecha de recepción. Solo avanzan el estado (`RECEPCION → DIAGNOSTICO →
EN_REPARACION → LISTO_PARA_ENTREGA → ENTREGADO`), el diagnóstico, la observación
y la fecha de entrega. No se elimina físicamente.

### Consumo de repuestos

```python
from servicio_tecnico.services import registrar_consumo_repuesto

consumo = registrar_consumo_repuesto(
    orden_servicio_id=orden.pk,
    producto_id=repuesto.pk,
    cantidad=2,
    usuario_tecnico=tecnico,
    ip_address="192.168.1.10",
)
```

El servicio bloquea la orden, valida que no esté entregada y que el usuario sea
el técnico asignado (o un usuario de supervisión), y delega la salida de stock a
`inventario.services.registrar_salida()` con el tipo
`MovimientoInventario.Tipo.SALIDA_SERVICIO`. Así el kardex sigue siendo la única
fuente de verdad del inventario. El `ConsumoRepuesto` guarda el movimiento, el
costo unitario del momento y la auditoría; es inmutable y no se elimina.

### Entrega del equipo reparado

```python
from servicio_tecnico.services import entregar_equipo_reparado

orden = entregar_equipo_reparado(
    orden_id=orden.pk,
    usuario_tecnico=tecnico,
    ip_address="192.168.1.10",
)
```

`entregar_equipo_reparado()` cierra el ciclo del taller dentro de una única
transacción:

1. Valida el rol del usuario con las mismas reglas que el consumo de repuestos.
2. Bloquea la orden (`select_for_update()`) y exige que esté en
   `LISTO_PARA_ENTREGA`; una orden ya entregada lanza `OrdenServicioCerrada`.
3. Bloquea el `ItemSerializado` y comprueba que siga en `EN_SERVICIO`.
4. Marca la orden como `ENTREGADO` con `fecha_entrega` y devuelve el equipo a
   `VENDIDO`.
5. Registra en `core.BitacoraAuditoria` el usuario, la IP, el cambio de estado y
   el detalle del equipo.
6. Si falla cualquier paso, la transacción revierte la orden y el estado del
   equipo en conjunto.

### Entidades y reglas

| Entidad | Reglas principales |
|---|---|
| `Garantia` | FK al equipo serializado y a la `Factura` de origen. `fecha_fin ≥ fecha_inicio`. Una sola garantía activa por equipo y una por equipo/venta. La venta y las fechas no se editan; solo se pierde cobertura (`ACTIVA → VENCIDA/INVALIDADA`). |
| `OrdenServicio` | Número correlativo único `OS-000000`. Estado lineal con entrega terminal. Equipo, cliente, técnico, garantía y falla congelados al abrir. `ENTREGADO` exige `fecha_entrega`. Sin borrado físico. |
| `ConsumoRepuesto` | Un repuesto por orden. Cantidad ≥ 1. Referencia obligatoria al movimiento del kardex. Asiento inmutable. |
| `SecuenciaOrdenServicio` | Contador bloqueado con `select_for_update()` para que dos recepciones concurrentes no repitan número. |

## Comercio electrónico (Sprint 5)

La tienda no es un sistema separado: consume el mismo catálogo PostgreSQL y la
misma capa de servicios de `inventario`. El único modelo propio es `Pedido`, una
cabecera que agrupa las reservas de una misma compra web; el stock y las reglas
de disponibilidad siguen viviendo en `inventario`.

### Catálogo público

`GET /tienda/` muestra únicamente productos con `publicado_web=True` y
`activo=True`. El filtro se aplica en `comercio_electronico.services.productos_publicados()`,
no en la plantilla, y admite búsqueda por nombre y categoría. La ficha
`/tienda/producto/<id>/` devuelve 404 para productos no publicados o inactivos.

### Carrito de sesión

El carrito vive en la sesión (`tienda_carrito`) como `{producto_id: cantidad}` y
no retiene stock mientras el cliente navega. Agregar, actualizar o quitar líneas
solo modifica esa estructura; la validación real de disponibilidad ocurre en el
checkout.

### Pedido web

`comercio_electronico.models.Pedido` es la cabecera del canal web:

| Campo | Regla |
|---|---|
| `numero` | Correlativo `PED-000001` generado por `SecuenciaPedido` bajo `select_for_update()`. |
| `cliente` | FK al usuario autenticado (`PROTECT`). |
| `direccion_envio` | Obligatoria para confirmar el pedido. |
| `estado` | `PENDIENTE → PAGADO → ENVIADO → ENTREGADO`. Todo pedido nace `PENDIENTE`. |
| `observacion` | Texto libre para notas operativas. |

Cada `inventario.Reserva` apunta al pedido mediante `pedido` (`ForeignKey`,
nullable para reservas de mostrador). La reserva conserva el TTL y el stock; el
pedido solo agrupa y aporta la dirección de envío y el estado comercial.

### Checkout atómico

`POST /tienda/checkout/confirmar/` exige un usuario autenticado y llama a
`comercio_electronico.services.confirmar_compra()`:

```python
from comercio_electronico.services import confirmar_compra

pedido = confirmar_compra(
    request.session["tienda_carrito"],
    cliente_id=request.user.pk,
    direccion_envio="Av. Arce 1234, Sopocachi, La Paz",
    ttl_minutos=30,
)
```

1. Abre `transaction.atomic()` y valida la dirección de envío y el carrito.
2. Genera el número de pedido y crea la cabecera `Pedido` en estado `PENDIENTE`.
3. Por cada línea invoca `inventario.services.crear_reserva_temporal()`, que
   bloquea el producto con `select_for_update()` y valida el stock libre
   (`existencias - existencias_reservadas`) en ese instante.
4. Si una línea agota el stock, `StockInsuficienteError` se propaga y PostgreSQL
   revierte **la cabecera y todas** las reservas del pedido: no queda ni un
   pedido vacío ni stock retenido a medias.
5. La vista captura `StockInsuficienteError` y muestra en el frontend el mensaje
   del servicio, con producto, unidades solicitadas y disponibles.
6. Al confirmar, vacía el carrito y presenta el pedido con sus reservas y su
   fecha de expiración. El pedido queda **pendiente de pago**; la factura se
   emite recién cuando ventas verifica el cobro (AGENTS.md).

### Rutas de la tienda

| Ruta | Acción |
|---|---|
| `GET /tienda/` | Catálogo publicado y activo. |
| `GET /tienda/producto/<id>/` | Ficha del producto. |
| `GET /tienda/carrito/` | Resumen y disponibilidad actual. |
| `POST /tienda/carrito/agregar/<id>/` | Agrega unidades al carrito. |
| `POST /tienda/carrito/actualizar/` | Cambia la cantidad de una línea. |
| `POST /tienda/carrito/eliminar/<id>/` | Quita una línea. |
| `GET /tienda/checkout/` | Resumen previo a confirmar y dirección de envío. |
| `POST /tienda/checkout/confirmar/` | Crea el pedido y sus reservas atómicamente. |
| `GET /tienda/pedido/confirmado/` | Pedido, reservas creadas y su TTL. |

### Frontend público (Sprint A)

`templates/base_tienda.html` define el layout responsive de la tienda, el tema
claro/oscuro persistido en el navegador y navegación accesible. Tailwind, HTMX y
Alpine se cargan desde sus CDN para el prototipo. La búsqueda y el filtro de
categorías actualizan `#catalogo-resultados` con HTMX; sin JavaScript, el
formulario conserva el envío GET normal.

Para producción, reemplazar el CDN de Tailwind por una compilación estática
versionada y definir las políticas CSP/CDN del despliegue.

## Reportería de gestión y administración de usuarios (Sprint 6)

El tablero se consulta bajo demanda en `GET /gestion/`, con `fecha_inicio` y
`fecha_fin` inclusivas (`AAAA-MM-DD`). El acceso se limita al rol `PROPIETARIO`,
`ADMINISTRADOR` o superusuarios; los demás usuarios autenticados reciben 403.
El catálogo de roles se administra desde el panel Django de usuarios.

La administración de usuarios también está limitada a Propietario,
Administrador o superusuario. Propietario puede asignar roles operativos y
Administrador, pero no crear otro Propietario; Administrador no puede asignar
roles privilegiados ni modificar cuentas privilegiadas. Los roles del ERP no
pueden conceder superusuario, grupos o permisos Django. `is_staff` controla
únicamente el ingreso al admin; el borrado de cuentas está deshabilitado y se
registran en bitácora la creación y los cambios de rol/activación.

`reporteria.services.obtener_tablero_gestion()` agrega:

- Ventas netas (base imponible sin IVA) desde facturas consolidadas
  `EMITIDA` o `CONTINGENCIA_FUERA_DE_LINEA`; excluye facturas `ANULADA`.
- Unidades de venta y snapshots de existencias desde el kardex inmutable
  `MovimientoInventario`, para rotación física por categoría y marca. Se usa
  unidades vendidas / promedio simple del stock de apertura y cierre, con la
  clasificación actual del producto.
- Tiempo medio de reparaciones entregadas: el modelo actual no tiene
  `resuelta_en`; se usa `fecha_entrega - creado_en` y se filtra por fecha de
  entrega.

**Límite de precisión contable:** `MovimientoInventario.costo_unitario` y
`ItemSerializado.costo_adquisicion` permiten conservar el costo histórico sin
recurrir al `Producto.precio_costo` mutable. Las recepciones de órdenes de compra
ahora guardan el precio unitario pactado; la facturación acepta el costo unitario
de venta cuando el método de valoración haya sido definido y verificado. Los
registros anteriores quedan con costo nulo para cargarlos posteriormente con
datos reales mediante una migración de datos controlada. Si faltan costos o las
unidades del kardex no concilian con las facturas, el tablero informa el costo
parcial, lista las diferencias y deja el costo total y el margen como no
disponibles; no inventa una utilidad.
El margen mostrado es utilidad **bruta** (ventas netas menos costo directo de
mercancía), no utilidad neta: el sistema todavía no registra gastos operativos
ni financieros. El endpoint es de lectura y no crea tablas ni agregados
duplicados.

## Pruebas

```bash
python manage.py test
```

La suite verifica que la base de datos rechace stock negativo, reservas mayores
al stock, números de serie duplicados y asientos de kardex inconsistentes.
También cubre la emisión fiscal, el cálculo de IVA, la contingencia, la
reversión ante rechazo y la inmutabilidad de facturas. Para compras comprueba
la aprobación formal, la autorización por roles, la bitácora con IP y usuario,
la atomicidad ante fallos de auditoría, la recepción total y parcial, la
idempotencia, la creación de unidades serializadas, la reversión completa ante
series inválidas y las restricciones de cantidades y estados. Para servicio
técnico valida la apertura sobre equipos vendidos, el rechazo de equipos no
vendidos o de otro cliente, el cálculo de garantía vigente/vencida, la
generación secuencial de números de orden, la inmutabilidad de la orden, el
consumo de repuestos con asiento `SALIDA_SERVICIO`, la reversión de stock y la
entrega del equipo con retorno a `VENDIDO` y bitácora. Para comercio electrónico
comprueba que el catálogo oculte productos no publicados o inactivos, el carrito
de sesión, el requisito de autenticación, la creación del pedido y sus reservas,
la numeración correlativa `PED-000001`, la dirección de envío obligatoria, la
atomicidad completa cuando un producto se agota y el mensaje claro ante stock
insuficiente.
Para Sprint 6 comprueba permisos y elevación de roles, auditoría de cambios de
usuario, ventas anuladas y en contingencia, costos serializados y faltantes,
conciliación de kardex, rango inclusivo, rotación y duración media de reparaciones.

## Siguientes sprints

1. Servicios de gestión de garantías: alta automática al confirmar el pago y
   anulación con documento complementario.
2. Servicios de estado del pedido web: marcar `PENDIENTE → PAGADO` al verificar
   el cobro, disparar la factura electrónica, consolidar las reservas y avanzar
   a `ENVIADO`/`ENTREGADO` con bitácora.
3. Reenvío masivo de facturas en contingencia y anulación con documento complementario.
4. Servicios de avance de la orden de servicio (diagnóstico y reparación) y
   presupuesto de reparación; la entrega con retorno del equipo a `VENDIDO` ya
   está implementada.
5. Recepciones parciales con acta y cancelación formal de órdenes con bitácora.
6. Registro y autenticación de clientes de la tienda, para que el checkout no
   dependa del panel administrativo.
