from datetime import timedelta

from django.db.models import F, Sum
from django.utils import timezone

from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply
from production.models import ProductionBatch


def get_dashboard_metrics(tenant: object) -> dict:
    today = timezone.localdate()
    first_this_month = today.replace(day=1)
    last_month_end = first_this_month - timedelta(days=1)
    first_last_month = last_month_end.replace(day=1)

    return {
        "animals_active": _count_active_animals(tenant),
        "animals_this_month": _count_animals_this_month(tenant, first_this_month),
        "supplies_low_stock": _count_low_stock(tenant),
        "vaccines_expired": _count_expired_vaccines(tenant, today),
        "vaccines_due_soon": _count_vaccines_due_soon(tenant, today),
        "production_this_month": _production_by_type(tenant, first_this_month, today),
        "production_last_month": _production_by_type(
            tenant, first_last_month, last_month_end
        ),
    }


def _count_active_animals(tenant) -> int:
    return (
        Animal.objects.filter(tenant=tenant)
        .exclude(health_status=Animal.HealthStatus.FALLECIDO)
        .count()
    )


def _count_animals_this_month(tenant, first_this_month) -> int:
    return Animal.objects.filter(
        tenant=tenant,
        created_at__date__gte=first_this_month,
    ).count()


def _count_low_stock(tenant) -> int:
    return Supply.objects.filter(
        tenant=tenant,
        quantity__lt=F("min_quantity"),
    ).count()


def _count_expired_vaccines(tenant, today) -> int:
    return VaccineRecord.objects.filter(
        tenant=tenant,
        expires_at__lt=today,
    ).count()


def _count_vaccines_due_soon(tenant, today) -> int:
    return VaccineRecord.objects.filter(
        tenant=tenant,
        expires_at__gte=today,
        expires_at__lte=today + timedelta(days=30),
    ).count()


def _production_by_type(tenant, date_gte, date_lte) -> dict:
    rows = (
        ProductionBatch.objects.filter(
            tenant=tenant, date__gte=date_gte, date__lte=date_lte
        )
        .values("product_type")
        .annotate(total=Sum("quantity"))
    )
    return {row["product_type"]: float(row["total"]) for row in rows}
