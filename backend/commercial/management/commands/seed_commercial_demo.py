"""Fictitious tenants for a local Lúmina OS integration (local and dev only).

Creates organizations on every plan and billing state, their people, approved
and declined payments and backdated audit activity, then the daily activity
snapshots, so `/internal/commercial/v1` serves realistic data. Reruns keep the
same data: a tenant that already exists is left alone.
"""

import random
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from accounts.models import User
from billing.models import Payment
from billing.services import PAID_PERIOD_DAYS
from billing.wompi_service import PLAN_AMOUNTS_CENTS
from commercial.services.activity import reporting_today, snapshot_day
from core.models import AuditEvent, Tenant

NAME = "Demo comercial {:03d}"
STATES = ("trial", "active", "active", "active", "past_due", "cancelled")
PLANS = ("semilla", "semilla", "profesional", "enterprise")
ACTIONS = ("LOGIN", "CREATE", "UPDATE", "CREATE", "UPDATE", "DELETE")


class Command(BaseCommand):
    help = "Create fictitious tenants with billing and activity for the internal commercial API."

    def add_arguments(self, parser):
        parser.add_argument("--tenants", type=int, default=40)
        parser.add_argument("--days", type=int, default=90)
        parser.add_argument("--seed", type=int, default=2027)

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_commercial_demo only runs with DEBUG (local and dev).")
        # Fixed seed: the same fictitious data on every machine, not security.
        rng = random.Random(options["seed"])  # noqa: S311  # nosec B311
        days = options["days"]
        created = 0
        for index in range(1, options["tenants"] + 1):
            draw = {
                "age": rng.randint(1, days),
                "state": rng.choice(STATES),
                "plan": rng.choice(PLANS),
                "people": rng.randint(1, 4),
                "busy": rng.random(),
                "seed": rng.random(),
            }
            name = NAME.format(index)
            if Tenant.objects.filter(name=name).exists():
                continue
            self._create(index, name, draw, days)
            created += 1
        today = reporting_today()
        for offset in range(days, 0, -1):
            snapshot_day(today - timedelta(days=offset))
        self.stdout.write(
            f"{created} demo tenants created; activity snapshots for the last {days} days refreshed."
        )

    @transaction.atomic
    def _create(self, index: int, name: str, draw: dict, days: int) -> None:
        now = timezone.now()
        born = now - timedelta(days=draw["age"])
        tenant = Tenant.objects.create(name=name, plan=draw["plan"])
        Tenant.objects.filter(pk=tenant.pk).update(
            created_at=born, trial_ends_at=born + timedelta(days=14)
        )
        tenant.refresh_from_db()
        people = [
            User.objects.create_user(
                email=f"demo{index:03d}-{n}@demo.example.com",
                password=None,
                tenant=tenant,
                role=User.Role.ADMIN if n == 1 else User.Role.OPERATOR,
            )
            for n in range(1, draw["people"] + 1)
        ]
        User.objects.filter(tenant=tenant).update(created_at=born)
        state = draw["state"] if draw["age"] > 14 else "trial"
        if state != "trial":
            self._bill(tenant, born, now)
            tenant.billing_status = "active"
            tenant.save(update_fields=["billing_status"])
        if state == "past_due":
            self._payment(tenant, now.date(), Payment.Status.DECLINED)
            tenant.billing_status = "past_due"
            tenant.save(update_fields=["billing_status"])
        elif state == "cancelled":
            tenant.cancellation_requested_at = now - timedelta(days=3)
            tenant.cancellation_effective_at = now.date()
            tenant.billing_status = "cancelled"
            tenant.save()
        self._activity(tenant, people, born, now, draw)

    def _payment(self, tenant: Tenant, start, status: str) -> None:
        Payment.objects.create(
            tenant=tenant,
            amount_in_cents=PLAN_AMOUNTS_CENTS[tenant.plan],
            status=status,
            wompi_reference=f"demo-{uuid.uuid4().hex[:20]}",
            period_start=start,
            period_end=start + timedelta(days=PAID_PERIOD_DAYS),
        )

    def _bill(self, tenant: Tenant, born, now) -> None:
        start = (born + timedelta(days=14)).date()
        while start <= now.date():
            self._payment(tenant, start, Payment.Status.APPROVED)
            start += timedelta(days=PAID_PERIOD_DAYS)

    def _activity(self, tenant: Tenant, people: list, born, now, draw: dict) -> None:
        rng = random.Random(draw["seed"])  # noqa: S311  # nosec B311
        stamps = []
        day = born
        while day < now:
            for person in people:
                if rng.random() < draw["busy"]:
                    event = AuditEvent(
                        user=person, tenant=tenant, action=rng.choice(ACTIONS), model_name="Demo"
                    )
                    stamps.append((event, day + timedelta(hours=rng.randint(6, 18))))
            day += timedelta(days=1)
        AuditEvent.objects.bulk_create([event for event, _ in stamps])
        # The audit trail is append-only through the ORM; the demo backdates
        # its own rows with a parameterized statement.
        pk = AuditEvent._meta.pk
        moment = AuditEvent._meta.get_field("created_at")
        with connection.cursor() as cursor:
            cursor.executemany(
                "UPDATE audit_events SET created_at = %s WHERE id = %s",
                [
                    (
                        moment.get_db_prep_value(at, connection),
                        pk.get_db_prep_value(event.pk, connection),
                    )
                    for event, at in stamps
                ],
            )
