from datetime import timedelta

from django.db.models import F, Sum
from django.utils import timezone

from animals.models import Animal
from facilities.services import scope_to_permitted_facilities
from health.models import VaccineRecord
from inventory.models import Supply
from production.models import ProductionBatch


def get_dashboard_metrics(tenant: object, facility: object = None, user=None) -> dict:
    """
    Métricas del panel. Sin `facility` devuelve el consolidado del tenant, que
    es el comportamiento por defecto; con `facility` cada métrica se acota a esa
    sede. Los registros sin sede asignada solo aparecen en el consolidado.
    """
    today = timezone.localdate()
    first_this_month = today.replace(day=1)
    last_month_end = first_this_month - timedelta(days=1)
    first_last_month = last_month_end.replace(day=1)

    return {
        "animals_active": _count_active_animals(tenant, facility, user),
        "animals_this_month": _count_animals_this_month(
            tenant, first_this_month, facility, user
        ),
        "supplies_low_stock": _count_low_stock(tenant, facility, user),
        "vaccines_expired": _count_expired_vaccines(tenant, today, facility, user),
        "vaccines_due_soon": _count_vaccines_due_soon(tenant, today, facility, user),
        "production_this_month": _production_by_type(
            tenant, first_this_month, today, facility, user
        ),
        "production_last_month": _production_by_type(
            tenant, first_last_month, last_month_end, facility, user
        ),
    }


def _scope(qs, facility, field="facility", user=None):
    qs = scope_to_permitted_facilities(qs, user, field=field)
    return qs if facility is None else qs.filter(**{field: facility})


def _count_active_animals(tenant, facility=None, user=None) -> int:
    return _scope(
        Animal.objects.filter(tenant=tenant).exclude(
            health_status=Animal.HealthStatus.FALLECIDO
        ),
        facility,
        user=user,
    ).count()


def _count_animals_this_month(tenant, first_this_month, facility=None, user=None) -> int:
    return _scope(
        Animal.objects.filter(
            tenant=tenant,
            created_at__date__gte=first_this_month,
        ),
        facility,
        user=user,
    ).count()


def _count_low_stock(tenant, facility=None, user=None) -> int:
    return _scope(
        Supply.objects.filter(
            tenant=tenant,
            quantity__lt=F("min_quantity"),
        ),
        facility,
        user=user,
    ).count()


def _count_expired_vaccines(tenant, today, facility=None, user=None) -> int:
    # La vacuna no tiene sede propia: la hereda del animal al que se aplicó, su
    # única fuente de verdad. Duplicar el dato dejaría que la vacuna dijera una
    # sede y el animal otra.
    return _scope(
        VaccineRecord.objects.filter(
            tenant=tenant,
            expires_at__lt=today,
        ),
        facility,
        field="animal__facility",
        user=user,
    ).count()


def _count_vaccines_due_soon(tenant, today, facility=None, user=None) -> int:
    return _scope(
        VaccineRecord.objects.filter(
            tenant=tenant,
            expires_at__gte=today,
            expires_at__lte=today + timedelta(days=30),
        ),
        facility,
        field="animal__facility",
        user=user,
    ).count()


def _production_by_type(tenant, date_gte, date_lte, facility=None, user=None) -> dict:
    rows = (
        _scope(
            ProductionBatch.objects.filter(
                tenant=tenant, date__gte=date_gte, date__lte=date_lte
            ),
            facility,
            user=user,
        )
        .values("product_type")
        .annotate(total=Sum("quantity"))
    )
    return {row["product_type"]: float(row["total"]) for row in rows}
