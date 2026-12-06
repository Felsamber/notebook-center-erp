"""Libera las reservas temporales de stock cuyo TTL venció sin pago.

Tarea programada del canal web. Debe ejecutarse periódicamente desde cron o un
*systemd timer* en el servidor Linux (Nginx + Gunicorn); nunca desde una vista.

Uso::

    python manage.py liberar_expirados
    python manage.py liberar_expirados --dry-run
    python manage.py liberar_expirados --limite 200 -v 2

Garantías de robustez:

* Busca únicamente reservas en estado ``ACTIVA`` con ``expira_en <= now()``.
* Invoca ``inventario.services.liberar_reserva_expirada()`` por cada una. Ese
  servicio abre su propia transacción y bloquea producto y reserva, por lo que
  un registro inconsistente no detiene el resto del lote.
* Es idempotente: si dos ejecuciones se solapan, la segunda encuentra la reserva
  ya resuelta y no vuelve a tocar el inventario.
* Termina con código distinto de cero si alguna reserva falló, para que el
  monitor de cron/systemd lo detecte.
"""

from __future__ import annotations

import logging

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from inventario.models import Reserva
from inventario.services import liberar_reserva_expirada

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Libera las reservas de stock vencidas (TTL) que siguen pendientes de "
        "pago y devuelve las unidades al inventario disponible."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Muestra qué reservas se liberarían sin modificar la base de datos.",
        )
        parser.add_argument(
            "--limite",
            type=int,
            default=500,
            help="Máximo de reservas a procesar en esta ejecución (por defecto 500).",
        )

    def handle(self, *args, **options) -> None:
        limite: int = options["limite"]
        if limite <= 0:
            raise CommandError("El argumento --limite debe ser mayor que cero.")

        ahora = timezone.now()
        ids = list(
            Reserva.objects.filter(
                estado=Reserva.Estado.ACTIVA,
                expira_en__lte=ahora,
            )
            .order_by("expira_en")
            .values_list("pk", flat=True)[:limite]
        )

        if not ids:
            self.stdout.write(
                self.style.SUCCESS("No hay reservas vencidas pendientes de liberar.")
            )
            return

        if options["dry_run"]:
            self.stdout.write(
                self.style.WARNING(
                    f"[dry-run] {len(ids)} reserva(s) vencida(s) se liberarían "
                    f"(límite {limite}). No se modificó la base de datos."
                )
            )
            if options["verbosity"] >= 2:
                for reserva in Reserva.objects.filter(pk__in=ids).select_related(
                    "producto", "cliente"
                ):
                    self.stdout.write(
                        f"  · Reserva #{reserva.pk} · {reserva.producto.sku} · "
                        f"{reserva.cantidad} u. · venció {reserva.expira_en:%Y-%m-%d %H:%M}"
                    )
            return

        liberadas = 0
        omitidas = 0
        fallidas: list[tuple[int, str]] = []

        for reserva_id in ids:
            try:
                reserva = liberar_reserva_expirada(reserva_id)
            except Exception as exc:  # noqa: BLE001 - un lote no debe abortar por una fila
                logger.exception("No se pudo liberar la reserva #%s", reserva_id)
                fallidas.append((reserva_id, str(exc)))
                self.stderr.write(
                    self.style.ERROR(f"Reserva #{reserva_id}: no se pudo liberar ({exc}).")
                )
                continue

            # El servicio es idempotente: si otra ejecución o una confirmación de
            # pago ya resolvió la reserva, no se contabiliza como liberada.
            if reserva.estado in (Reserva.Estado.EXPIRADA, Reserva.Estado.LIBERADA):
                liberadas += 1
                if options["verbosity"] >= 2:
                    self.stdout.write(
                        f"Reserva #{reserva.pk} liberada · {reserva.producto.sku} · "
                        f"{reserva.cantidad} u. · estado {reserva.estado}."
                    )
            else:
                omitidas += 1

        resumen = (
            f"Reservas liberadas: {liberadas}. Omitidas: {omitidas}. "
            f"Fallidas: {len(fallidas)}."
        )
        if fallidas:
            raise CommandError(
                f"{resumen} Revise el log del servidor para el detalle de los errores."
            )
        self.stdout.write(self.style.SUCCESS(resumen))
