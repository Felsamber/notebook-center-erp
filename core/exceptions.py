"""Excepciones transversales del ERP."""

from django.core.exceptions import ValidationError


class RegistroInmutable(ValidationError):
    """Se intentó modificar o eliminar un registro histórico protegido.

    AGENTS.md prohíbe el borrado físico y la edición retroactiva de ventas y
    asientos comerciales confirmados; este error protege esas bitácoras.
    """

    def __init__(self, mensaje: str) -> None:
        super().__init__(mensaje, code="registro_inmutable")
