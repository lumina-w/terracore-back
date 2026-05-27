from django.db.models.signals import post_save, post_delete, pre_save
from django.dispatch import receiver
from .models import Notification, notify_admins
from .middleware import get_current_user


def _actor():
    return get_current_user()


def _animal_meta(instance):
    return {
        'model': 'animal',
        'id': str(instance.id),
        'nombre': instance.name,
        'codigo': instance.code,
        'tipo': instance.type,
        'raza': instance.breed,
        'peso_kg': str(instance.weight_kg),
        'estado_salud': instance.health_status,
        'ubicacion': instance.location,
        'fecha_nacimiento': str(instance.birth_date),
        'precio_compra': str(instance.purchase_price),
        'nota': instance.note or '',
    }


def _supply_meta(instance):
    return {
        'model': 'supply',
        'id': str(instance.id),
        'nombre': instance.name,
        'codigo': instance.code,
        'categoria': instance.category,
        'cantidad': str(instance.quantity),
        'cantidad_minima': str(instance.min_quantity),
        'unidad': instance.unit,
        'proveedor': instance.supplier or '',
        'costo_unitario': str(instance.unit_cost) if instance.unit_cost is not None else None,
        'ultima_compra': str(instance.last_purchase) if instance.last_purchase else None,
    }


def _tool_meta(instance):
    return {
        'model': 'tool',
        'id': str(instance.id),
        'nombre': instance.name,
        'codigo': instance.code,
        'condicion': instance.condition,
        'ultimo_mantenimiento': str(instance.last_maintenance) if instance.last_maintenance else None,
        'costo_adquisicion': str(instance.purchase_cost) if instance.purchase_cost is not None else None,
        'costo_mantenimiento': str(instance.maintenance_cost) if instance.maintenance_cost is not None else None,
        'notas': instance.notes or '',
    }


def _batch_meta(instance):
    return {
        'model': 'batch',
        'id': str(instance.id),
        'codigo_lote': instance.batch_code,
        'fecha': str(instance.date),
        'tipo_producto': instance.product_type,
        'cantidad': str(instance.quantity),
        'unidad': instance.unit,
        'horas_trabajadas': str(instance.hours_worked) if instance.hours_worked is not None else None,
        'costo': str(instance.cost) if instance.cost is not None else None,
        'precio_venta': str(instance.sale_price) if instance.sale_price is not None else None,
        'notas': instance.notes or '',
    }


def _vaccine_record_meta(instance):
    return {
        'model': 'vaccine_record',
        'id': str(instance.id),
        'vacuna': instance.vaccine_name,
        'codigo': instance.code,
        'animal': instance.animal.name,
        'animal_codigo': instance.animal.code,
        'fecha_aplicacion': str(instance.applied_at),
        'fecha_vencimiento': str(instance.expires_at),
        'dosis': str(instance.dose) if instance.dose is not None else None,
        'unidad': instance.unit,
        'resultado': instance.result,
        'costo_tratamiento': str(instance.treatment_cost) if instance.treatment_cost is not None else None,
    }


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
                metadata=_animal_meta(instance),
                referencia_id=instance.id,
            )

    ntype = Notification.Type.ANIMAL_CREATED if created else Notification.Type.ANIMAL_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} el animal {instance.name} ({instance.code})',
        metadata=_animal_meta(instance),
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
        metadata=_animal_meta(instance),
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
            titulo=f'Stock bajo: {instance.name}',
            message=f'Stock bajo: {instance.name} ({instance.code}) tiene {instance.quantity} {instance.unit} (mínimo: {instance.min_quantity})',
            metadata=_supply_meta(instance),
        )
        return
    ntype = Notification.Type.SUPPLY_CREATED if created else Notification.Type.SUPPLY_UPDATED
    verb  = 'registró' if created else 'actualizó'
    notify_admins(
        tenant=instance.tenant, actor=actor, ntype=ntype,
        message=f'{actor.full_name} {verb} el insumo {instance.name} ({instance.code})',
        metadata=_supply_meta(instance),
    )

@receiver(post_delete, sender=Supply)
def supply_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.SUPPLY_DELETED,
        message=f'{actor.full_name} eliminó el insumo {instance.name} ({instance.code})',
        metadata=_supply_meta(instance),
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
        metadata=_tool_meta(instance),
    )

@receiver(post_delete, sender=Tool)
def tool_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.TOOL_DELETED,
        message=f'{actor.full_name} eliminó la herramienta {instance.name} ({instance.code})',
        metadata=_tool_meta(instance),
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
        metadata=_batch_meta(instance),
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
        metadata=_batch_meta(instance),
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
        message=f'{actor.full_name} {verb} la vacunación {instance.vaccine_name} — {instance.animal.name} ({instance.animal.code})',
        metadata=_vaccine_record_meta(instance),
    )

@receiver(post_delete, sender=VaccineRecord)
def vaccine_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant, actor=actor,
        ntype=Notification.Type.VACCINE_DELETED,
        message=f'{actor.full_name} eliminó la vacunación {instance.vaccine_name} — {instance.animal.name}',
        metadata=_vaccine_record_meta(instance),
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
            'model': 'dosis_vacunacion',
            'id': str(instance.id),
            'vacuna': instance.vacuna.nombre,
            'tipo_dosis': instance.tipo_dosis,
            'fecha_programada': str(instance.fecha_programada),
            'estado': instance.estado,
            'animal': instance.animal.name,
            'animal_codigo': instance.animal.code,
        },
        referencia_id=instance.id,
    )
