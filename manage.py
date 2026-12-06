#!/usr/bin/env python
"""Utilidad de línea de comandos de Django para tareas administrativas.

Uso:
    python manage.py makemigrations
    python manage.py migrate
    python manage.py runserver
"""

import os
import sys


def main() -> None:
    """Ejecuta las tareas administrativas de Django."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "No se pudo importar Django. Verifique que el entorno virtual esté "
            "activo y que las dependencias estén instaladas "
            "(pip install -r requirements.txt)."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
