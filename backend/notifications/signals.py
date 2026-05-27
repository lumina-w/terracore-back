from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from .models import Notification, notify_admins
from .middleware import get_current_user


def _actor():
    return get_current_user()


# ── Animals ──
from animals.models import Animal

@receiver(pre_save, sender=Animal)
def animal_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._old_health_status = None
        return
    try:
        instance._old_health_status = (
            Animal.objects.values_list('health_status', flat=True).get(pk=instance.pk)
        )
    except Animal.DoesNotExist:
        instance._old_health_status = None

@receiver(post_save, sender=Animal)
def animal_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return

    if not created and instance.health_status == Animal.HealthStatus.ENFERMO:
        old = getattr(instance, '_old_health_status', None)
        if old != Animal.HealthStatus.ENFERMO:
            notify_admins(
                tenant=instance.tenant, actor=actor,
                ntype=Notification.Type.ANIMAL_ENFERMO,
                titulo=f'Animal enfermo: {instance.name}',
                message=f'{actor.full_name} marcó al animal {instance.name} ({instance.code}) como enfermo',
                metadata={'model': 'animal', 'id': str(instance.id), 'name': instance.name},
                referencia_id=instance.id,
            )

    ntype = Notification.Type.ANIMAL_CREATED if created else Notification.Type.ANIMAL_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} el animal {instance.name} ({instance.code})',
        metadata={'model': 'animal', 'id': str(instance.id), 'name': instance.name},
    )

@receiver(post_delete, sender=Animal)
def animal_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.ANIMAL_DELETED,
        message=f'{actor.full_name} eliminó el animal {instance.name} ({instance.code})',
        metadata={'model': 'animal', 'name': instance.name},
    )


# ── Supplies ──
from inventory.models import Supply

@receiver(post_save, sender=Supply)
def supply_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if not created and instance.quantity <= instance.min_quantity:
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.STOCK_LOW,
            message=f'Stock bajo: {instance.name} ({instance.code}) tiene {instance.quantity} {instance.unit} (mínimo: {instance.min_quantity})',
            metadata={'model': 'supply', 'id': str(instance.id), 'name': instance.name},
        )
        return
    ntype = Notification.Type.SUPPLY_CREATED if created else Notification.Type.SUPPLY_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} el insumo {instance.name} ({instance.code})',
        metadata={'model': 'supply', 'id': str(instance.id), 'name': instance.name},
    )

@receiver(post_delete, sender=Supply)
def supply_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.SUPPLY_DELETED,
        message=f'{actor.full_name} eliminó el insumo {instance.name}',
        metadata={'model': 'supply', 'name': instance.name},
    )


# ── Tools ──
from inventory.models import Tool

@receiver(post_save, sender=Tool)
def tool_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    ntype = Notification.Type.TOOL_CREATED if created else Notification.Type.TOOL_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} la herramienta {instance.name} ({instance.code})',
        metadata={'model': 'tool', 'id': str(instance.id), 'name': instance.name},
    )

@receiver(post_delete, sender=Tool)
def tool_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.TOOL_DELETED,
        message=f'{actor.full_name} eliminó la herramienta {instance.name}',
        metadata={'model': 'tool', 'name': instance.name},
    )


# ── Production Batches ──
from production.models import ProductionBatch

@receiver(post_save, sender=ProductionBatch)
def batch_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    ntype = Notification.Type.BATCH_CREATED if created else Notification.Type.BATCH_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} el lote {instance.batch_code}',
        metadata={'model': 'batch', 'id': str(instance.id), 'code': instance.batch_code},
    )

@receiver(post_delete, sender=ProductionBatch)
def batch_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.BATCH_DELETED,
        message=f'{actor.full_name} eliminó el lote {instance.batch_code}',
        metadata={'model': 'batch', 'code': instance.batch_code},
    )


# ── Vaccine Records ──
from health.models import VaccineRecord

@receiver(post_save, sender=VaccineRecord)
def vaccine_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    ntype = Notification.Type.VACCINE_CREATED if created else Notification.Type.VACCINE_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} la vacunación {instance.vaccine_name} ({instance.code})',
        metadata={'model': 'vaccine', 'id': str(instance.id), 'name': instance.vaccine_name},
    )

@receiver(post_delete, sender=VaccineRecord)
def vaccine_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.VACCINE_DELETED,
        message=f'{actor.full_name} eliminó la vacunación {instance.vaccine_name}',
        metadata={'model': 'vaccine', 'name': instance.vaccine_name},
    )


# ── Dosis Vacunacion ──
from health.models import DosisVacunacion

@receiver(pre_save, sender=DosisVacunacion)
def dosis_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._old_estado = None
        return
    try:
        instance._old_estado = (
            DosisVacunacion.objects.values_list('estado', flat=True).get(pk=instance.pk)
        )
    except DosisVacunacion.DoesNotExist:
        instance._old_estado = None

@receiver(post_save, sender=DosisVacunacion)
def dosis_saved(sender, instance, created, **kwargs):
    if created or instance.estado != DosisVacunacion.Estado.APLICADA:
        return
    if getattr(instance, '_old_estado', None) == DosisVacunacion.Estado.APLICADA:
        return
    actor = _actor()
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.DOSIS_COMPLETADA,
        titulo=f'Dosis aplicada: {instance.vacuna.nombre}',
        message=(
            f'Se aplicó {instance.vacuna.nombre} ({instance.tipo_dosis}) '
            f'a {instance.animal.name} ({instance.animal.code})'
        ),
        metadata={
            'dosis_id': str(instance.id),
            'animal': instance.animal.name,
            'animal_code': instance.animal.code,
            'vacuna': instance.vacuna.nombre,
            'tipo_dosis': instance.tipo_dosis,
        },
        referencia_id=instance.id,
    )
