"""Cambio de plan de un tenant -> re-entrega de los modelos que el plan abre.

`Tenant.plan` cambia por `activate_license`, el admin o un `save()` cualquiera;
todos pasan por aquí. La lógica está en `sync.services.redeliver_unlocked_models`.
Un `Tenant.objects.filter(...).update(plan=...)` no emite señales y no
re-entrega: cámbialo con `save()`.
"""

from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from core.models import Tenant
from sync.services import redeliver_unlocked_models


@receiver(pre_save, sender=Tenant, dispatch_uid="sync_remember_previous_plan")
def remember_previous_plan(sender, instance, raw=False, update_fields=None, **kwargs):
    """Lee el plan guardado antes de que el `save()` lo reemplace. Solo cuando
    el guardado puede cambiarlo: un alta, una carga de fixtures o un
    `save(update_fields=[...])` sin `plan` no cuestan la consulta."""
    instance._sync_previous_plan = None
    if raw or instance._state.adding:
        return
    if update_fields is not None and "plan" not in update_fields:
        return
    instance._sync_previous_plan = (
        Tenant.objects.filter(pk=instance.pk).values_list("plan", flat=True).first()
    )


@receiver(post_save, sender=Tenant, dispatch_uid="sync_redeliver_on_plan_change")
def redeliver_on_plan_change(sender, instance, created=False, raw=False, **kwargs):
    previous = getattr(instance, "_sync_previous_plan", None)
    instance._sync_previous_plan = None
    if created or raw or previous is None or previous == instance.plan:
        return
    redeliver_unlocked_models(instance, previous)
