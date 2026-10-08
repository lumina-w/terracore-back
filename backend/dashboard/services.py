from datetime import timedelta

from django.db.models import F, Sum
from django.utils import timezone

from animals.models import Animal
from facilities.services import scope_to_permitted_facilities
from health.services import get_filtered_vaccine_records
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
        "animals_this_month": _count_animals_this_month(tenant, first_this_month, facility, user),
        "supplies_low_stock": _count_low_stock(tenant, facility, user),
        "vaccines_expired": _count_expired_vaccines(tenant, facility, user),
        "vaccines_due_soon": _count_vaccines_due_soon(tenant, facility, user),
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


def _live(model, tenant):
    """Registros vigentes del tenant: un borrado suave no cuenta en ninguna métrica."""
    return model.objects.filter(tenant=tenant, deleted_at__isnull=True)


def _count_active_animals(tenant, facility=None, user=None) -> int:
    return _scope(
        # Un animal que ya salió del hato (vendido, muerto u otro) no es un animal activo.
        _live(Animal, tenant)
        .exclude(health_status=Animal.HealthStatus.FALLECIDO)
        .filter(exit_reason__isnull=True),
        facility,
        user=user,
    ).count()


def _count_animals_this_month(tenant, first_this_month, facility=None, user=None) -> int:
    return _scope(
        _live(Animal, tenant).filter(created_at__date__gte=first_this_month),
        facility,
        user=user,
    ).count()


def _count_low_stock(tenant, facility=None, user=None) -> int:
    return _scope(
        _live(Supply, tenant).filter(quantity__lt=F("min_quantity")),
        facility,
        user=user,
    ).count()


def _vaccines(tenant, flag, facility=None, user=None):
    """Vacunas del filtro `?<flag>=true` del listado de `/health/vaccines/`.

    Vencidas y por vencer se definen una sola vez, en
    `health.services.get_filtered_vaccine_records`: una próxima dosis ya aplicada
    (`next_dose_applied`) no cuenta en ninguna de las dos, y el número del panel tiene que
    coincidir con las filas que el listado devuelve con ese mismo filtro. Ese
    helper ya acota por tenant, borrado suave y sedes permitidas del usuario.
    La vacuna no tiene sede propia: la hereda del animal al que se aplicó, su
    única fuente de verdad. Duplicar el dato dejaría que la vacuna dijera una
    sede y el animal otra.
    """
    qs = get_filtered_vaccine_records(tenant, {flag: "true"}, user=user)
    return qs if facility is None else qs.filter(animal__facility=facility)


def _count_expired_vaccines(tenant, facility=None, user=None) -> int:
    return _vaccines(tenant, "expired", facility, user).count()


def _count_vaccines_due_soon(tenant, facility=None, user=None) -> int:
    return _vaccines(tenant, "due_soon", facility, user).count()


def _production_by_type(tenant, date_gte, date_lte, facility=None, user=None) -> dict:
    rows = (
        _scope(
            _live(ProductionBatch, tenant).filter(date__gte=date_gte, date__lte=date_lte),
            facility,
            user=user,
        )
        .values("product_type")
        .annotate(total=Sum("quantity"))
    )
    return {row["product_type"]: float(row["total"]) for row in rows}
