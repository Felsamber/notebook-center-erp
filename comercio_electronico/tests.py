"""Pruebas del canal de comercio electrónico (Sprint 5).

Cubren el filtrado del catálogo público, el carrito de sesión, la creación
atómica de reservas y el mensaje claro ante stock insuficiente concurrente.
"""

from __future__ import annotations

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from inventario.models import Categoria, Marca, Producto, Reserva
from usuarios.models import Usuario

from .models import EstadoPedido, Pedido
from .services import CLAVE_CARRITO


class TiendaBaseTestCase(TestCase):
    """Catálogo mínimo con productos publicados y no publicados."""

    @classmethod
    def setUpTestData(cls) -> None:
        cls.categoria = Categoria.objects.create(nombre="Laptops")
        cls.marca = Marca.objects.create(nombre="Lenovo")
        cls.cliente = Usuario.objects.create_user(
            username="cliente-web",
            password="secreta12345",
            email="cliente@example.com",
        )
        cls.publicado = Producto.objects.create(
            sku="WEB-001",
            nombre="Lenovo ThinkPad E14",
            descripcion="Laptop de 14 pulgadas.",
            categoria=cls.categoria,
            marca=cls.marca,
            existencias=5,
            precio_costo=Decimal("3500.00"),
            precio_venta=Decimal("4200.00"),
            activo=True,
            publicado_web=True,
        )
        cls.oculto = Producto.objects.create(
            sku="WEB-002",
            nombre="Producto no publicado",
            categoria=cls.categoria,
            existencias=10,
            precio_venta=Decimal("100.00"),
            activo=True,
            publicado_web=False,
        )
        cls.inactivo = Producto.objects.create(
            sku="WEB-003",
            nombre="Producto inactivo",
            categoria=cls.categoria,
            existencias=10,
            precio_venta=Decimal("100.00"),
            activo=False,
            publicado_web=True,
        )

    def poner_en_carrito(self, carrito: dict[int, int]) -> None:
        """Escribe el carrito directamente en la sesión de la prueba."""
        session = self.client.session
        session[CLAVE_CARRITO] = {str(pid): cant for pid, cant in carrito.items()}
        session.save()


class CatalogoPublicoTests(TiendaBaseTestCase):
    def test_solo_expone_publicados_y_activos(self) -> None:
        respuesta = self.client.get(reverse("tienda:catalogo"))

        self.assertEqual(respuesta.status_code, 200)
        productos = list(respuesta.context["productos"])
        self.assertIn(self.publicado, productos)
        self.assertNotIn(self.oculto, productos)
        self.assertNotIn(self.inactivo, productos)

    def test_busqueda_por_nombre(self) -> None:
        respuesta = self.client.get(reverse("tienda:catalogo"), {"q": "ThinkPad"})

        self.assertEqual(list(respuesta.context["productos"]), [self.publicado])

    def test_layout_carga_tema_dual_y_busqueda_htmx_accesible(self) -> None:
        respuesta = self.client.get(reverse("tienda:catalogo"))

        self.assertContains(respuesta, "cdn.tailwindcss.com")
        self.assertContains(respuesta, "htmx.org@2.0.4")
        self.assertContains(respuesta, "alpinejs@3.14.9")
        self.assertContains(respuesta, "localStorage.getItem('theme')")
        self.assertContains(respuesta, "dark:bg-gradient-to-br")
        self.assertContains(respuesta, 'hx-target="#catalogo-resultados"')
        self.assertContains(respuesta, 'aria-label="Buscar productos"')

    def test_filtro_por_categoria(self) -> None:
        respuesta = self.client.get(
            reverse("tienda:catalogo"), {"categoria": self.categoria.pk}
        )

        self.assertIn(self.publicado, list(respuesta.context["productos"]))

    def test_detalle_de_producto_no_publicado_devuelve_404(self) -> None:
        respuesta = self.client.get(reverse("tienda:detalle", args=[self.oculto.pk]))

        self.assertEqual(respuesta.status_code, 404)

    def test_raiz_redirige_al_catalogo(self) -> None:
        respuesta = self.client.get("/")

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta.url, reverse("tienda:catalogo"))


class CarritoTests(TiendaBaseTestCase):
    def test_agregar_producto_publicado(self) -> None:
        respuesta = self.client.post(
            reverse("tienda:agregar", args=[self.publicado.pk]),
            {"cantidad": 2},
        )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(self.client.session[CLAVE_CARRITO], {str(self.publicado.pk): 2})

    def test_no_permite_agregar_producto_no_publicado(self) -> None:
        respuesta = self.client.post(
            reverse("tienda:agregar", args=[self.oculto.pk]),
            {"cantidad": 1},
            follow=True,
        )

        self.assertEqual(self.client.session.get(CLAVE_CARRITO, {}), {})
        mensajes = [str(m) for m in respuesta.context["messages"]]
        self.assertTrue(any("no está disponible" in m for m in mensajes))

    def test_actualizar_y_eliminar_lineas(self) -> None:
        self.poner_en_carrito({self.publicado.pk: 2})

        self.client.post(
            reverse("tienda:actualizar"),
            {"producto_id": self.publicado.pk, "cantidad": 4},
        )
        self.assertEqual(self.client.session[CLAVE_CARRITO], {str(self.publicado.pk): 4})

        self.client.post(reverse("tienda:eliminar", args=[self.publicado.pk]))
        self.assertEqual(self.client.session[CLAVE_CARRITO], {})


class CheckoutTests(TiendaBaseTestCase):
    DIRECCION = "Av. Arce 1234, Sopocachi, La Paz"

    def test_checkout_exige_autenticacion(self) -> None:
        respuesta = self.client.get(reverse("tienda:checkout"))

        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/admin/login/", respuesta.url)

    def test_checkout_crea_pedido_reserva_y_vacia_carrito(self) -> None:
        self.client.force_login(self.cliente)
        self.poner_en_carrito({self.publicado.pk: 2})

        respuesta = self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": self.DIRECCION},
        )

        self.assertRedirects(respuesta, reverse("tienda:pedido_confirmado"))
        pedido = Pedido.objects.get()
        self.assertEqual(pedido.numero, "PED-000001")
        self.assertEqual(pedido.cliente, self.cliente)
        self.assertEqual(pedido.direccion_envio, self.DIRECCION)
        self.assertEqual(pedido.estado, EstadoPedido.PENDIENTE)

        reserva = Reserva.objects.get()
        self.assertEqual(reserva.pedido, pedido)
        self.assertEqual(reserva.cliente, self.cliente)
        self.assertEqual(reserva.producto, self.publicado)
        self.assertEqual(reserva.cantidad, 2)
        self.assertEqual(reserva.estado, Reserva.Estado.ACTIVA)
        self.publicado.refresh_from_db()
        self.assertEqual(self.publicado.existencias_reservadas, 2)
        self.assertEqual(self.client.session[CLAVE_CARRITO], {})

    def test_checkout_exige_direccion_de_envio(self) -> None:
        self.client.force_login(self.cliente)
        self.poner_en_carrito({self.publicado.pk: 1})

        respuesta = self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": "   "},
            follow=True,
        )

        self.assertRedirects(respuesta, reverse("tienda:checkout"))
        self.assertFalse(Pedido.objects.exists())
        self.assertFalse(Reserva.objects.exists())
        mensajes = [str(m) for m in respuesta.context["messages"]]
        self.assertTrue(any("dirección de envío" in m.lower() for m in mensajes))

    def test_stock_insuficiente_informa_sin_retener_stock(self) -> None:
        self.client.force_login(self.cliente)
        self.poner_en_carrito({self.publicado.pk: 6})  # solo hay 5

        respuesta = self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": self.DIRECCION},
            follow=True,
        )

        self.assertRedirects(respuesta, reverse("tienda:carrito"))
        self.assertFalse(Reserva.objects.exists())
        self.assertFalse(Pedido.objects.exists())
        self.publicado.refresh_from_db()
        self.assertEqual(self.publicado.existencias_reservadas, 0)
        mensajes = [str(m) for m in respuesta.context["messages"]]
        self.assertTrue(any("insuficientes" in m.lower() for m in mensajes))

    def test_checkout_es_atomico_si_un_producto_se_agota(self) -> None:
        segundo = Producto.objects.create(
            sku="WEB-004",
            nombre="Monitor agotado",
            categoria=self.categoria,
            existencias=1,
            precio_venta=Decimal("900.00"),
            activo=True,
            publicado_web=True,
        )
        self.client.force_login(self.cliente)
        # El primero alcanza; el segundo no. Ninguna reserva debe persistir.
        self.poner_en_carrito({self.publicado.pk: 2, segundo.pk: 2})

        respuesta = self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": self.DIRECCION},
            follow=True,
        )

        self.assertRedirects(respuesta, reverse("tienda:carrito"))
        self.assertFalse(Reserva.objects.exists())
        self.assertFalse(Pedido.objects.exists())
        self.publicado.refresh_from_db()
        segundo.refresh_from_db()
        self.assertEqual(self.publicado.existencias_reservadas, 0)
        self.assertEqual(segundo.existencias_reservadas, 0)

    def test_no_reserva_productos_que_dejaron_de_publicarse(self) -> None:
        self.client.force_login(self.cliente)
        self.poner_en_carrito({self.oculto.pk: 1})

        respuesta = self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": self.DIRECCION},
            follow=True,
        )

        self.assertRedirects(respuesta, reverse("tienda:carrito"))
        self.assertFalse(Reserva.objects.exists())
        self.assertFalse(Pedido.objects.exists())
        mensajes = [str(m) for m in respuesta.context["messages"]]
        self.assertTrue(any("no está disponible" in m for m in mensajes))

    def test_checkout_sin_lineas_redirige_al_catalogo(self) -> None:
        self.client.force_login(self.cliente)

        respuesta = self.client.get(reverse("tienda:checkout"))

        self.assertRedirects(respuesta, reverse("tienda:catalogo"))

    def test_pantalla_de_confirmacion_muestra_el_pedido(self) -> None:
        self.client.force_login(self.cliente)
        self.poner_en_carrito({self.publicado.pk: 1})
        self.client.post(
            reverse("tienda:confirmar"),
            {"direccion_envio": self.DIRECCION},
        )

        respuesta = self.client.get(reverse("tienda:pedido_confirmado"))

        self.assertEqual(respuesta.status_code, 200)
        pedido = respuesta.context["pedido"]
        self.assertEqual(pedido.numero, "PED-000001")
        self.assertEqual(list(pedido.reservas.all()), list(Reserva.objects.all()))
        # La sesión consume el detalle: una segunda visita no repite el pedido.
        self.assertRedirects(
            self.client.get(reverse("tienda:pedido_confirmado")),
            reverse("tienda:catalogo"),
        )

    def test_los_pedidos_son_correlativos(self) -> None:
        self.client.force_login(self.cliente)
        for _ in range(2):
            self.poner_en_carrito({self.publicado.pk: 1})
            self.client.post(
                reverse("tienda:confirmar"),
                {"direccion_envio": self.DIRECCION},
            )

        numeros = list(Pedido.objects.order_by("pk").values_list("numero", flat=True))
        self.assertEqual(numeros, ["PED-000001", "PED-000002"])
