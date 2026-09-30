from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from animals.models import Animal
from health.models import DosisVacunacion, VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

from .middleware import get_current_user
from .models import Notification, notify_admins

# Keys that are identifiers, not data — exclude from diff
_META_SKIP = {"model", "id"}


def _actor():
    return get_current_user()


def _diff(old, new):
    """Return only changed fields: {field: {'antes': old_val, 'despues': new_val}}"""
    cambios = {}
    for key in new:
        if key in _META_SKIP:
            continue
        old_val = old.get(key) if old else None
        new_val = new.get(key)
        if str(old_val) != str(new_val):
            cambios[key] = {"antes": old_val, "despues": new_val}
    return cambios


def _animal_meta(instance):
    return {
        "model": "animal",
        "id": str(instance.id),
        "nombre": instance.name,
        "codigo": instance.code,
        "tipo": instance.type,
        "raza": instance.breed,
        "peso_kg": str(instance.weight_kg),
        "estado_salud": instance.health_status,
        "ubicacion": instance.location,
        "fecha_nacimiento": str(instance.birth_date),
        "precio_compra": str(instance.purchase_price),
        "nota": instance.note or "",
    }


def _supply_meta(instance):
    return {
        "model": "supply",
        "id": str(instance.id),
        "nombre": instance.name,
        "codigo": instance.code,
        "categoria": instance.category,
        "cantidad": str(instance.quantity),
        "cantidad_minima": str(instance.min_quantity),
        "unidad": instance.unit,
        "proveedor": instance.supplier or "",
        "costo_unitario": str(instance.unit_cost) if instance.unit_cost is not None else None,
        "ultima_compra": str(instance.last_purchase) if instance.last_purchase else None,
    }


def _tool_meta(instance):
    return {
        "model": "tool",
        "id": str(instance.id),
        "nombre": instance.name,
        "codigo": instance.code,
        "condicion": instance.condition,
        "ultimo_mantenimiento": (
            str(instance.last_maintenance) if instance.last_maintenance else None
        ),
        "costo_adquisicion": (
            str(instance.purchase_cost) if instance.purchase_cost is not None else None
        ),
        "costo_mantenimiento": (
            str(instance.maintenance_cost) if instance.maintenance_cost is not None else None
        ),
        "notas": instance.notes or "",
    }


def _batch_meta(instance):
    return {
        "model": "batch",
        "id": str(instance.id),
        "codigo_lote": instance.batch_code,
        "fecha": str(instance.date),
        "tipo_producto": instance.product_type,
        "cantidad": str(instance.quantity),
        "unidad": instance.unit,
        "horas_trabajadas": (
            str(instance.hours_worked) if instance.hours_worked is not None else None
        ),
        "costo": str(instance.cost) if instance.cost is not None else None,
        "precio_venta": str(instance.sale_price) if instance.sale_price is not None else None,
        "notas": instance.notes or "",
    }


def _vaccine_record_meta(instance):
    return {
        "model": "vaccine_record",
        "id": str(instance.id),
        "vacuna": instance.vaccine_name,
        "codigo": instance.code,
        "animal": instance.animal.name,
        "animal_codigo": instance.animal.code,
        "fecha_aplicacion": str(instance.applied_at),
        "fecha_vencimiento": str(instance.expires_at),
        "dosis": str(instance.dose) if instance.dose is not None else None,
        "unidad": instance.unit,
        "resultado": instance.result,
        "costo_tratamiento": (
            str(instance.treatment_cost) if instance.treatment_cost is not None else None
        ),
    }


def _fetch_old(Model, pk, meta_fn):
    """Fetch old snapshot from DB before save. Returns dict or None."""
    if not pk:
        return None
    try:
        old = Model.objects.get(pk=pk)
        return meta_fn(old)
    except Model.DoesNotExist:
        return None


def _build_meta(meta_fn, instance, old_snapshot, created):
    """Build metadata dict. Includes 'cambios' for updates."""
    meta = meta_fn(instance)
    if not created and old_snapshot:
        cambios = _diff(old_snapshot, meta)
        if cambios:
            meta["cambios"] = cambios
    return meta


# ── Animals ──


@receiver(pre_save, sender=Animal)
def animal_pre_save(sender, instance, **kwargs):
    old = _fetch_old(Animal, instance.pk, _animal_meta)
    instance._old_snapshot = old
    instance._old_health_status = old.get("estado_salud") if old else None


@receiver(post_save, sender=Animal)
def animal_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return

    old = getattr(instance, "_old_snapshot", None)

    if not created and instance.health_status == Animal.HealthStatus.ENFERMO:
        if (old.get("estado_salud") if old else None) != Animal.HealthStatus.ENFERMO:
            notify_admins(
                tenant=instance.tenant,
                actor=actor,
                ntype=Notification.Type.ANIMAL_ENFERMO,
                titulo=f"Animal enfermo: {instance.name}",
                message=f"{actor.full_name} marcó al animal {instance.name} ({instance.code}) como enfermo",
                metadata=_build_meta(_animal_meta, instance, old, created=False),
                referencia_id=instance.id,
            )

    ntype = Notification.Type.ANIMAL_CREATED if created else Notification.Type.ANIMAL_UPDATED
    verb = "registró" if created else "actualizó"
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=ntype,
        message=f"{actor.full_name} {verb} el animal {instance.name} ({instance.code})",
        metadata=_build_meta(_animal_meta, instance, old, created),
    )


@receiver(post_delete, sender=Animal)
def animal_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.ANIMAL_DELETED,
        message=f"{actor.full_name} eliminó el animal {instance.name} ({instance.code})",
        metadata=_animal_meta(instance),
    )


# ── Supplies ──


@receiver(pre_save, sender=Supply)
def supply_pre_save(sender, instance, **kwargs):
    instance._old_snapshot = _fetch_old(Supply, instance.pk, _supply_meta)


@receiver(post_save, sender=Supply)
def supply_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    old = getattr(instance, "_old_snapshot", None)
    # Mismo criterio que el listado, el dashboard y la alerta diaria
    # (`Supply.is_low_stock`, `quantity < min_quantity`): un insumo justo en su
    # mínimo no está bajo, y con mínimo 0 nunca lo está (0 < 0 es falso).
    if not created and instance.is_low_stock:
        notify_admins(
            tenant=instance.tenant,
            actor=actor,
            ntype=Notification.Type.STOCK_LOW,
            titulo=f"Stock bajo: {instance.name}",
            message=f"Stock bajo: {instance.name} ({instance.code}) tiene {instance.quantity} {instance.unit} (mínimo: {instance.min_quantity})",
            metadata=_build_meta(_supply_meta, instance, old, created=False),
        )
        return
    ntype = Notification.Type.SUPPLY_CREATED if created else Notification.Type.SUPPLY_UPDATED
    verb = "registró" if created else "actualizó"
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=ntype,
        message=f"{actor.full_name} {verb} el insumo {instance.name} ({instance.code})",
        metadata=_build_meta(_supply_meta, instance, old, created),
    )


@receiver(post_delete, sender=Supply)
def supply_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.SUPPLY_DELETED,
        message=f"{actor.full_name} eliminó el insumo {instance.name} ({instance.code})",
        metadata=_supply_meta(instance),
    )


# ── Tools ──


@receiver(pre_save, sender=Tool)
def tool_pre_save(sender, instance, **kwargs):
    instance._old_snapshot = _fetch_old(Tool, instance.pk, _tool_meta)


@receiver(post_save, sender=Tool)
def tool_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    old = getattr(instance, "_old_snapshot", None)
    ntype = Notification.Type.TOOL_CREATED if created else Notification.Type.TOOL_UPDATED
    verb = "registró" if created else "actualizó"
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=ntype,
        message=f"{actor.full_name} {verb} la herramienta {instance.name} ({instance.code})",
        metadata=_build_meta(_tool_meta, instance, old, created),
    )


@receiver(post_delete, sender=Tool)
def tool_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.TOOL_DELETED,
        message=f"{actor.full_name} eliminó la herramienta {instance.name} ({instance.code})",
        metadata=_tool_meta(instance),
    )


# ── Production Batches ──


@receiver(pre_save, sender=ProductionBatch)
def batch_pre_save(sender, instance, **kwargs):
    instance._old_snapshot = _fetch_old(ProductionBatch, instance.pk, _batch_meta)


@receiver(post_save, sender=ProductionBatch)
def batch_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    old = getattr(instance, "_old_snapshot", None)
    ntype = Notification.Type.BATCH_CREATED if created else Notification.Type.BATCH_UPDATED
    verb = "registró" if created else "actualizó"
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=ntype,
        message=f"{actor.full_name} {verb} el lote {instance.batch_code}",
        metadata=_build_meta(_batch_meta, instance, old, created),
    )


@receiver(post_delete, sender=ProductionBatch)
def batch_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.BATCH_DELETED,
        message=f"{actor.full_name} eliminó el lote {instance.batch_code}",
        metadata=_batch_meta(instance),
    )


# ── Vaccine Records ──


@receiver(pre_save, sender=VaccineRecord)
def vaccine_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._old_snapshot = None
        return
    try:
        old = VaccineRecord.objects.select_related("animal").get(pk=instance.pk)
        instance._old_snapshot = _vaccine_record_meta(old)
    except VaccineRecord.DoesNotExist:
        instance._old_snapshot = None


@receiver(post_save, sender=VaccineRecord)
def vaccine_saved(sender, instance, created, **kwargs):
    actor = _actor()
    if not actor:
        return
    old = getattr(instance, "_old_snapshot", None)
    ntype = Notification.Type.VACCINE_CREATED if created else Notification.Type.VACCINE_UPDATED
    verb = "registró" if created else "actualizó"
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=ntype,
        message=f"{actor.full_name} {verb} la vacunación {instance.vaccine_name} — {instance.animal.name} ({instance.animal.code})",
        metadata=_build_meta(_vaccine_record_meta, instance, old, created),
    )


@receiver(post_delete, sender=VaccineRecord)
def vaccine_deleted(sender, instance, **kwargs):
    actor = _actor()
    if not actor:
        return
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.VACCINE_DELETED,
        message=f"{actor.full_name} eliminó la vacunación {instance.vaccine_name} — {instance.animal.name}",
        metadata=_vaccine_record_meta(instance),
    )


# ── Dosis Vacunacion ──


@receiver(pre_save, sender=DosisVacunacion)
def dosis_pre_save(sender, instance, **kwargs):
    if not instance.pk:
        instance._old_estado = None
        return
    try:
        instance._old_estado = DosisVacunacion.objects.values_list("estado", flat=True).get(
            pk=instance.pk
        )
    except DosisVacunacion.DoesNotExist:
        instance._old_estado = None


@receiver(post_save, sender=DosisVacunacion)
def dosis_saved(sender, instance, created, **kwargs):
    if created or instance.estado != DosisVacunacion.Estado.APLICADA:
        return
    if getattr(instance, "_old_estado", None) == DosisVacunacion.Estado.APLICADA:
        return
    actor = _actor()
    notify_admins(
        tenant=instance.tenant,
        actor=actor,
        ntype=Notification.Type.DOSIS_COMPLETADA,
        titulo=f"Dosis aplicada: {instance.vacuna.nombre}",
        message=(
            f"Se aplicó {instance.vacuna.nombre} ({instance.tipo_dosis}) "
            f"a {instance.animal.name} ({instance.animal.code})"
        ),
        metadata={
            "model": "dosis_vacunacion",
            "id": str(instance.id),
            "vacuna": instance.vacuna.nombre,
            "tipo_dosis": instance.tipo_dosis,
            "fecha_programada": str(instance.fecha_programada),
            "estado": instance.estado,
            "animal": instance.animal.name,
            "animal_codigo": instance.animal.code,
        },
        referencia_id=instance.id,
    )
