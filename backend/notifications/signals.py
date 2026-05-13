from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from .models import Notification, notify_admins
from .middleware import get_current_user


def _actor():
    return get_current_user()


def _flag_soft_delete(sender, instance, **kwargs):
    instance._was_just_soft_deleted = False
    if not instance.pk or instance._state.adding:
        return
    try:
        prev_deleted_at = sender.objects.only("deleted_at").get(pk=instance.pk).deleted_at
    except sender.DoesNotExist:
        return
    if prev_deleted_at is None and instance.deleted_at is not None:
        instance._was_just_soft_deleted = True


# ── Animals ──
from animals.models import Animal

pre_save.connect(_flag_soft_delete, sender=Animal)


@receiver(post_save, sender=Animal)
def animal_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if getattr(instance, "_was_just_soft_deleted", False):
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.ANIMAL_DELETED,
            message=f'{actor.full_name} eliminó el animal {instance.name} ({instance.code})',
            metadata={'model': 'animal', 'name': instance.name},
        )
        return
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

pre_save.connect(_flag_soft_delete, sender=Supply)


@receiver(post_save, sender=Supply)
def supply_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if getattr(instance, "_was_just_soft_deleted", False):
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.SUPPLY_DELETED,
            message=f'{actor.full_name} eliminó el insumo {instance.name}',
            metadata={'model': 'supply', 'name': instance.name},
        )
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

pre_save.connect(_flag_soft_delete, sender=Tool)


@receiver(post_save, sender=Tool)
def tool_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if getattr(instance, "_was_just_soft_deleted", False):
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.TOOL_DELETED,
            message=f'{actor.full_name} eliminó la herramienta {instance.name}',
            metadata={'model': 'tool', 'name': instance.name},
        )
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

pre_save.connect(_flag_soft_delete, sender=ProductionBatch)


@receiver(post_save, sender=ProductionBatch)
def batch_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if getattr(instance, "_was_just_soft_deleted", False):
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.BATCH_DELETED,
            message=f'{actor.full_name} eliminó el lote {instance.batch_code}',
            metadata={'model': 'batch', 'code': instance.batch_code},
        )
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

pre_save.connect(_flag_soft_delete, sender=VaccineRecord)


@receiver(post_save, sender=VaccineRecord)
def vaccine_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    if getattr(instance, "_was_just_soft_deleted", False):
        notify_admins(
            tenant=instance.tenant, actor=actor,
            ntype=Notification.Type.VACCINE_DELETED,
            message=f'{actor.full_name} eliminó la vacunación {instance.vaccine_name}',
            metadata={'model': 'vaccine', 'name': instance.vaccine_name},
        )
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
