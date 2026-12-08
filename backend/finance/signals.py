"""
Alerta de rentabilidad: al guardar un ProductionBatch se recalcula su LoteCost;
si el costo pasa a superar el ingreso proyectado (is_over_budget de False a True),
se notifica a los admins. Sigue el patrón de notifications/signals.py.

Purchase no dispara esta alerta: las compras alimentan supply_expenses a nivel de
período (statement), no el costo de un lote individual, así que no cambian ningún
LoteCost.is_over_budget.
"""

from django.db.models.signals import post_save
from django.dispatch import receiver

from finance.models import FinancialStatement, Worker
from finance.services import generate_lote_cost, tenant_plan_level
from notifications.middleware import get_current_user
from notifications.models import Notification, notify_admins
from production.models import ProductionBatch

_ALERT_LEVELS = (
    FinancialStatement.PlanLevel.PROFESIONAL,
    FinancialStatement.PlanLevel.ENTERPRISE,
)


@receiver(post_save, sender="accounts.User", dispatch_uid="finance_sync_worker_profile")
def sync_worker_profile(sender, instance, raw=False, **kwargs):
    """Cada cuenta de una finca tiene una ficha única en Personal.

    Personal conserva sus datos operativos (sede, pago y notas), mientras que
    los datos de identidad y el estado siguen la cuenta de Usuarios.
    """
    if raw or instance.tenant_id is None:
        return

    defaults = {
        "tenant_id": instance.tenant_id,
        "name": instance.full_name,
        "document": instance.documento,
        "phone": instance.phone,
        "is_active": instance.is_active,
    }
    worker, created = Worker.objects.get_or_create(user_id=instance.pk, defaults=defaults)
    if created:
        return

    changed = []
    for field, value in defaults.items():
        if getattr(worker, field) != value:
            setattr(worker, field, value)
            changed.append(field)
    if changed:
        worker.save(update_fields=changed)


@receiver(post_save, sender=ProductionBatch)
def recalc_lote_cost_on_batch_save(sender, instance, **kwargs):
    if instance.deleted_at is not None:
        return

    cost, previous_over = generate_lote_cost(instance)

    # La alerta es una función Profesional+; no se notifica a tenants Semilla.
    if (
        cost.is_over_budget
        and not previous_over
        and tenant_plan_level(instance.tenant) in _ALERT_LEVELS
    ):
        notify_admins(
            tenant=instance.tenant,
            actor=get_current_user(),
            ntype=Notification.Type.LOTE_SOBRECOSTO,
            titulo=f"Lote con sobrecosto: {instance.batch_code}",
            message=(
                f"El lote {instance.batch_code} tiene un costo "
                f"({cost.total_cost}) mayor al ingreso proyectado "
                f"({cost.revenue})."
            ),
            metadata={
                "model": "lote_cost",
                "batch_id": str(instance.id),
                "batch_code": instance.batch_code,
                "total_cost": str(cost.total_cost),
                "revenue": str(cost.revenue),
                "margin": str(cost.margin),
            },
            referencia_id=instance.id,
            facility_id=instance.facility_id,
        )


@receiver(post_save, sender="finance.Sale")
@receiver(post_save, sender="finance.Expense")
def recalc_lote_cost_on_money_record(sender, instance, **kwargs):
    """A sale changes a batch's revenue and a linked expense its cost: refresh
    the batch's `LoteCost`. Moving the record to another batch leaves the old
    batch's figures stale until that batch is saved again."""
    if instance.batch_id is None:
        return
    batch = ProductionBatch.objects.filter(pk=instance.batch_id).first()
    if batch is not None and batch.deleted_at is None:
        generate_lote_cost(batch)
        # A sale (or its soft delete) changes what is left of the batch.
        if sender.__name__ == "Sale":
            from production.services import refresh_batch_status

            refresh_batch_status(batch)
