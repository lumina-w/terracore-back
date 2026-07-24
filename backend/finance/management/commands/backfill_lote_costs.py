"""Genera el LoteCost de los lotes que aún no lo tienen.

Los lotes creados desde el Paso 7 obtienen su LoteCost por la señal post_save de
ProductionBatch. Este command cubre los lotes previos a esa señal, y sirve de
red de seguridad si alguna señal se perdió. Antes esto vivía dentro del GET de
LoteCostViewSet, lo que hacía que una lectura escribiera O(lotes) filas.

Uso:
    python manage.py backfill_lote_costs            # todos los tenants
    python manage.py backfill_lote_costs --tenant <uuid>
    python manage.py backfill_lote_costs --dry-run
"""

from django.core.management.base import BaseCommand
from production.models import ProductionBatch

from finance.services import generate_lote_cost


class Command(BaseCommand):
    help = "Genera el LoteCost faltante de los lotes de producción."

    def add_arguments(self, parser):
        parser.add_argument(
            "--tenant",
            dest="tenant_id",
            default=None,
            help="Limita el backfill a un tenant (UUID).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Solo cuenta cuántos lotes se generarían, sin escribir.",
        )

    def handle(self, *args, **options):
        # Sin filtro de tenant a propósito: es una tarea operativa global, no una
        # request de usuario, así que no pasa por el TenantManager.
        missing = ProductionBatch.objects.filter(
            cost_detail__isnull=True, deleted_at__isnull=True
        )
        if options["tenant_id"]:
            missing = missing.filter(tenant_id=options["tenant_id"])

        total = missing.count()
        if options["dry_run"]:
            self.stdout.write(f"[dry-run] {total} lote(s) sin LoteCost.")
            return

        done = 0
        for batch in missing.iterator():
            generate_lote_cost(batch)
            done += 1

        self.stdout.write(
            self.style.SUCCESS(f"LoteCost generado para {done} lote(s).")
        )
