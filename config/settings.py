"""Configuración central del ERP Notebook Center.

Decisiones derivadas de AGENTS.md:
- PostgreSQL es la única base de datos relacional del sistema.
- `ATOMIC_REQUESTS` se mantiene desactivado: la atomicidad y los bloqueos
  (`select_for_update`) se declaran explícitamente en la capa de servicios.
- Zona horaria `America/La_Paz` para que las bitácoras registren la hora
  oficial del servidor boliviano.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Carga opcional de variables de entorno desde .env
try:
    from dotenv import load_dotenv
except ModuleNotFoundError:  # pragma: no cover
    pass
else:
    load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    """Interpreta una variable de entorno como booleano."""
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "si", "sí"}


def env_list(name: str, default: str = "") -> list[str]:
    """Interpreta una variable de entorno como lista separada por comas."""
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# ---------------------------------------------------------------------------
# Seguridad
# ---------------------------------------------------------------------------
DEBUG = env_bool("DJANGO_DEBUG", True)

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "clave-insegura-solo-para-desarrollo")
if not DEBUG and SECRET_KEY == "clave-insegura-solo-para-desarrollo":
    raise RuntimeError(
        "DJANGO_SECRET_KEY no está definida. Configure la variable de entorno "
        "antes de ejecutar el proyecto con DJANGO_DEBUG=False."
    )

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

# Detrás de Nginx con SSL, Django debe reconocer el esquema original.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31_536_000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"

# ---------------------------------------------------------------------------
# Aplicaciones
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Aplicaciones del ERP
    "core",
    "usuarios",
    "inventario",
    "facturacion",
    "compras",
    "servicio_tecnico",
    "comercio_electronico",
    "reporteria",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "comercio_electronico.context_processors.carrito",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Base de datos (PostgreSQL)
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "notebook_center"),
        "USER": os.getenv("POSTGRES_USER", "notebook_center"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
        "HOST": os.getenv("POSTGRES_HOST", "localhost"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": int(os.getenv("POSTGRES_CONN_MAX_AGE", "60")),
        # La atomicidad se controla en la capa de servicios, no por petición.
        "ATOMIC_REQUESTS": False,
        "OPTIONS": {"connect_timeout": 5},
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Autenticación y autorización por roles
# ---------------------------------------------------------------------------
AUTH_USER_MODEL = "usuarios.Usuario"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "admin:login"
LOGIN_REDIRECT_URL = "/admin/"
LOGOUT_REDIRECT_URL = "/admin/login/"

# ---------------------------------------------------------------------------
# Internacionalización
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "es-bo"
TIME_ZONE = "America/La_Paz"
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Reglas de negocio configurables
# ---------------------------------------------------------------------------
# Tiempo de vida (TTL) de una reserva web antes de liberar el stock retenido.
RESERVA_TTL_MINUTOS = int(os.getenv("RESERVA_TTL_MINUTOS", "30"))

# ---------------------------------------------------------------------------
# Facturación electrónica en línea (SIN - Bolivia)
# ---------------------------------------------------------------------------
# Estos valores son la configuración fiscal del emisor. En producción deben
# coincidir exactamente con los registrados ante Impuestos Nacionales.
FACTURACION_NIT_EMISOR = os.getenv("FACTURACION_NIT_EMISOR", "0")
FACTURACION_RAZON_SOCIAL = os.getenv("FACTURACION_RAZON_SOCIAL", "NOTEBOOK CENTER")
FACTURACION_MUNICIPIO = os.getenv("FACTURACION_MUNICIPIO", "La Paz")
FACTURACION_TELEFONO = os.getenv("FACTURACION_TELEFONO", "")
FACTURACION_DIRECCION = os.getenv("FACTURACION_DIRECCION", "")
FACTURACION_ACTIVIDAD_ECONOMICA = os.getenv("FACTURACION_ACTIVIDAD_ECONOMICA", "0")
FACTURACION_CODIGO_PRODUCTO_SIN = os.getenv("FACTURACION_CODIGO_PRODUCTO_SIN", "0")
FACTURACION_UNIDAD_MEDIDA = os.getenv("FACTURACION_UNIDAD_MEDIDA", "58")
FACTURACION_SUCURSAL = int(os.getenv("FACTURACION_SUCURSAL", "0"))
FACTURACION_PUNTO_VENTA = int(os.getenv("FACTURACION_PUNTO_VENTA", "0"))
FACTURACION_CODIGO_METODO_PAGO = os.getenv("FACTURACION_CODIGO_METODO_PAGO", "1")
FACTURACION_CODIGO_MONEDA = os.getenv("FACTURACION_CODIGO_MONEDA", "1")
FACTURACION_TIPO_CAMBIO = Decimal(os.getenv("FACTURACION_TIPO_CAMBIO", "1.00"))
FACTURACION_TASA_IVA = Decimal(os.getenv("FACTURACION_TASA_IVA", "13.00"))
FACTURACION_CODIGO_EXCEPCION = os.getenv("FACTURACION_CODIGO_EXCEPCION", "-1")
FACTURACION_CUFD = os.getenv("FACTURACION_CUFD", "")
FACTURACION_LEYENDA = os.getenv(
    "FACTURACION_LEYENDA",
    "Ley N.° 453: Tienes derecho a un trato equitativo y no discriminatorio.",
)

# Simulación del SIN mientras no exista la integración real. En producción
# estas banderas deben quedar en True/False respectivamente y sustituirse por
# el cliente SOAP/REST oficial.
FACTURACION_SIN_DISPONIBLE = env_bool("FACTURACION_SIN_DISPONIBLE", True)
FACTURACION_SIN_RECHAZAR = env_bool("FACTURACION_SIN_RECHAZAR", False)
FACTURACION_CERTIFICADO_DISPONIBLE = env_bool("FACTURACION_CERTIFICADO_DISPONIBLE", True)

# ---------------------------------------------------------------------------
# Archivos estáticos y medios
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

# ---------------------------------------------------------------------------
# Correo
# ---------------------------------------------------------------------------
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "1025"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")

# ---------------------------------------------------------------------------
# Bitácoras
# ---------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "detallado": {
            "format": "{asctime} [{levelname}] {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "consola": {
            "class": "logging.StreamHandler",
            "formatter": "detallado",
        },
    },
    "root": {"handlers": ["consola"], "level": "INFO"},
    "loggers": {
        "django.db.backends": {"level": "WARNING", "propagate": True},
    },
}
