"""Pruebas de permisos, delegación de roles y auditoría del UserAdmin."""

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.urls import reverse

from core.models import BitacoraAuditoria

from .admin import UsuarioAdmin
from .models import Usuario


class UsuarioAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.propietario = Usuario.objects.create_user(
            username="propietario-admin",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.PROPIETARIO,
        )
        cls.administrador = Usuario.objects.create_user(
            username="administrador-admin",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.ADMINISTRADOR,
        )
        cls.ventas = Usuario.objects.create_user(
            username="ventas-admin",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        cls.otro_propietario = Usuario.objects.create_user(
            username="otro-propietario",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.PROPIETARIO,
        )

    def setUp(self):
        self.factory = RequestFactory()
        self.usuario_admin = UsuarioAdmin(Usuario, admin.site)

    def request_as(self, usuario):
        request = self.factory.get("/admin/usuarios/usuario/")
        request.user = usuario
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        return request

    def test_solo_roles_autorizados_ven_el_modulo(self):
        self.assertTrue(
            self.usuario_admin.has_module_permission(self.request_as(self.propietario))
        )
        self.assertTrue(
            self.usuario_admin.has_module_permission(self.request_as(self.administrador))
        )
        self.assertFalse(
            self.usuario_admin.has_module_permission(self.request_as(self.ventas))
        )

    def test_administrador_no_puede_asignar_roles_privilegiados(self):
        form = self.usuario_admin.get_form(self.request_as(self.administrador))
        roles = {value for value, _label in form.base_fields["rol"].choices}

        self.assertIn(Usuario.Rol.VENTAS, roles)
        self.assertNotIn(Usuario.Rol.ADMINISTRADOR, roles)
        self.assertNotIn(Usuario.Rol.PROPIETARIO, roles)

    def test_propietario_puede_asignar_admin_pero_no_otro_propietario(self):
        form = self.usuario_admin.get_form(self.request_as(self.propietario))
        roles = {value for value, _label in form.base_fields["rol"].choices}

        self.assertIn(Usuario.Rol.ADMINISTRADOR, roles)
        self.assertNotIn(Usuario.Rol.PROPIETARIO, roles)

    def test_roles_no_pueden_conceder_superusuario_ni_permisos_django(self):
        fieldsets = self.usuario_admin.get_fieldsets(self.request_as(self.propietario))
        campos = {
            campo
            for _titulo, opciones in fieldsets
            for campo in opciones.get("fields", ())
        }

        self.assertIn("is_staff", campos)
        self.assertNotIn("is_superuser", campos)
        self.assertNotIn("groups", campos)
        self.assertNotIn("user_permissions", campos)
        self.assertFalse(
            self.usuario_admin.has_delete_permission(
                self.request_as(self.propietario), self.ventas
            )
        )

    def test_administrador_no_puede_modificar_cuentas_privilegiadas(self):
        request = self.request_as(self.administrador)

        self.assertFalse(
            self.usuario_admin.has_change_permission(request, self.propietario)
        )
        self.assertFalse(
            self.usuario_admin.has_change_permission(request, self.administrador)
        )
        self.assertTrue(self.usuario_admin.has_change_permission(request, self.ventas))

    def test_usuario_inactivo_no_administra_ni_ve_usuarios(self):
        self.administrador.is_active = False

        self.assertFalse(
            self.usuario_admin.has_module_permission(
                self.request_as(self.administrador)
            )
        )
        self.assertFalse(
            self.usuario_admin.has_add_permission(
                self.request_as(self.administrador)
            )
        )

    def test_no_permite_elevar_rol_manipulando_el_post(self):
        objetivo = Usuario(username="intento-escalamiento", rol=Usuario.Rol.PROPIETARIO)

        with self.assertRaises(PermissionDenied):
            self.usuario_admin.save_model(
                self.request_as(self.administrador), objetivo, form=None, change=False
            )

        self.assertFalse(Usuario.objects.filter(username=objetivo.username).exists())

    def test_cambio_de_rol_del_propietario_queda_auditado(self):
        objetivo = Usuario.objects.create_user(
            username="cuenta-a-modificar",
            password="ClaveSegura2026.",
            rol=Usuario.Rol.VENTAS,
        )
        objetivo.rol = Usuario.Rol.ADMINISTRADOR

        self.usuario_admin.save_model(
            self.request_as(self.propietario), objetivo, form=None, change=True
        )

        registro = BitacoraAuditoria.objects.get(
            modulo="usuarios",
            entidad=Usuario.__name__,
            entidad_id=str(objetivo.pk),
        )
        self.assertEqual(registro.usuario, self.propietario)
        self.assertEqual(registro.ip_address, "127.0.0.1")
        self.assertEqual(registro.estado_anterior, Usuario.Rol.VENTAS)
        self.assertEqual(registro.estado_nuevo, Usuario.Rol.ADMINISTRADOR)

    def test_propietario_no_puede_crear_otro_propietario_por_post_manipulado(self):
        objetivo = Usuario(
            username="propietario-no-autorizado",
            rol=Usuario.Rol.PROPIETARIO,
        )

        with self.assertRaises(PermissionDenied):
            self.usuario_admin.save_model(
                self.request_as(self.propietario), objetivo, form=None, change=False
            )

        self.assertFalse(Usuario.objects.filter(username=objetivo.username).exists())


class PantallaLoginTests(TestCase):
    def test_login_admin_muestra_plantilla_saas_y_credenciales(self):
        respuesta = self.client.get(reverse("admin:login"))

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Notebook Center")
        self.assertContains(respuesta, 'name="username"')
        self.assertContains(respuesta, "rounded-xl")
        self.assertContains(respuesta, "cdn.tailwindcss.com")

    def test_login_muestra_errores_de_autenticacion_en_panel_rojo(self):
        respuesta = self.client.post(
            reverse("admin:login"),
            {"username": "usuario-inexistente", "password": "no-valida"},
        )

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "No se pudo iniciar sesión.")
        self.assertContains(respuesta, "border-red-200")
