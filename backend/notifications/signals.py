import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from accounts.models import User
from animals.models import Animal
from billing.models import Payment, PaymentMethod
from core.models import Company, Tenant
from crops.models import Crop
from facilities.models import Facility, UserFacilityPermission
from finance.models import LossRecord, Purchase, Supplier
from health.models import DosisVacunacion, VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

from .activity import actor_name, emit
from .middleware import get_current_user
from .models import TENANT_WIDE, Notification, notify_admins

logger = logging.getLogger(__name__)

# Keys that are identifiers, not data — exclude from diff
_META_SKIP = {"model", "id"}


def _actor():
    return get_current_user()


def _actor_for(tenant):
    """El usuario de la petición, si pertenece al tenant del cambio. Un cambio sin
    usuario (un comando, el admin interno) o de otro tenant no se registra."""
    actor = get_current_user()
    if actor is None or tenant is None or getattr(actor, "tenant_id", None) != tenant.pk:
        return None
    return actor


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
        "proxima_dosis_aplicada": instance.next_dose_applied,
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


# ── Metadatos de los módulos que antes no se registraban ──


def _crop_meta(instance):
    return {
        "model": "crop",
        "id": str(instance.id),
        "codigo": instance.code,
        "tipo": instance.type,
        "nombre": instance.name,
        "variedad": instance.variety,
        "ubicacion": instance.location,
        "area_hectareas": str(instance.area_hectares),
        "fecha_siembra": str(instance.planting_date),
        "estado": instance.status,
        "nota": instance.note or "",
    }


def _facility_meta(instance):
    return {
        "model": "facility",
        "id": str(instance.id),
        "nombre": instance.name,
        "tipo": instance.type,
        "direccion": instance.address,
        "activa": instance.is_active,
    }


def _supplier_meta(instance):
    return {
        "model": "supplier",
        "id": str(instance.id),
        "nombre": instance.name,
        "nit": instance.nit,
        "contacto": instance.contact_name,
        "telefono": instance.phone,
        "correo": instance.email,
        "activo": instance.is_active,
    }


def _purchase_meta(instance):
    return {
        "model": "purchase",
        "id": str(instance.id),
        "proveedor": instance.supplier.name,
        "fecha": str(instance.date),
        "factura": instance.invoice_number,
        "estado": instance.status,
        "total": str(instance.total_amount),
    }


def _loss_meta(instance):
    return {
        "model": "loss",
        "id": str(instance.id),
        "causa": instance.cause,
        "valor_estimado": str(instance.estimated_value),
        "fecha": str(instance.occurred_at),
        "descripcion": instance.description,
    }


def _user_meta(instance):
    return {
        "model": "user",
        "id": str(instance.id),
        "nombre": instance.full_name,
        "correo": instance.email,
        "rol": instance.role,
        "activo": instance.is_active,
        "cargo": instance.position,
    }


# ── Registro genérico de modelos con alta / edición / baja ──


@dataclass
class Spec:
    model: type
    key: str
    noun: str  # "el animal"
    plural: str  # "animales"
    meta: Callable
    label: Callable
    created: str
    updated: str
    deleted: str
    skip_empty_update: bool = False
    # Hook de post_save: devuelve True si ya notificó y no hay que emitir el
    # evento genérico (p. ej. alerta de stock bajo en vez de "actualizó").
    on_save: Callable | None = None
    # Sede del registro, de la que sale quién recibe el evento (`notify_admins`).
    # Obligatorio, para que un modelo nuevo tenga que decidirlo: `_own_facility`
    # si tiene la columna `facility`, otra ruta si la hereda (la vacuna, del
    # animal) o `_tenant_wide` si el modelo no tiene sede.
    facility: Callable = field(kw_only=True)


_T = Notification.Type


def _own_facility(instance):
    return instance.facility_id


def _tenant_wide(instance):
    return TENANT_WIDE


def _animal_hook(instance, old, created, actor):
    if not created and instance.health_status == Animal.HealthStatus.ENFERMO:
        if (old.get("estado_salud") if old else None) != Animal.HealthStatus.ENFERMO:
            notify_admins(
                tenant=instance.tenant,
                actor=actor,
                ntype=_T.ANIMAL_ENFERMO,
                titulo=f"Animal enfermo: {instance.name}",
                message=f"{actor_name(actor)} marcó al animal {instance.name} ({instance.code}) como enfermo",
                metadata=_build_meta(_animal_meta, instance, old, created=False),
                referencia_id=instance.id,
                facility_id=instance.facility_id,
            )
    return False


def _supply_hook(instance, old, created, actor):
    # Mismo criterio que el listado, el dashboard y la alerta diaria
    # (`Supply.is_low_stock`, `quantity < min_quantity`): un insumo justo en su
    # mínimo no está bajo, y con mínimo 0 nunca lo está (0 < 0 es falso).
    if not created and instance.is_low_stock:
        emit(
            instance.tenant,
            actor,
            "supply",
            "updated",
            "insumos",
            _T.STOCK_LOW,
            f"{instance.name} ({instance.code})",
            titulo=f"Stock bajo: {instance.name}",
            message=f"Stock bajo: {instance.name} ({instance.code}) tiene {instance.quantity} {instance.unit} (mínimo: {instance.min_quantity})",
            metadata=_build_meta(_supply_meta, instance, old, created=False),
            facility_id=instance.facility_id,
        )
        return True
    return False


def _name_code(i):
    return f"{i.name} ({i.code})"


SPECS = [
    Spec(
        Animal,
        "animal",
        "el animal",
        "animales",
        _animal_meta,
        _name_code,
        _T.ANIMAL_CREATED,
        _T.ANIMAL_UPDATED,
        _T.ANIMAL_DELETED,
        on_save=_animal_hook,
        facility=_own_facility,
    ),
    Spec(
        Supply,
        "supply",
        "el insumo",
        "insumos",
        _supply_meta,
        _name_code,
        _T.SUPPLY_CREATED,
        _T.SUPPLY_UPDATED,
        _T.SUPPLY_DELETED,
        on_save=_supply_hook,
        facility=_own_facility,
    ),
    Spec(
        Tool,
        "tool",
        "la herramienta",
        "herramientas",
        _tool_meta,
        _name_code,
        _T.TOOL_CREATED,
        _T.TOOL_UPDATED,
        _T.TOOL_DELETED,
        facility=_own_facility,
    ),
    Spec(
        ProductionBatch,
        "batch",
        "el lote",
        "lotes",
        _batch_meta,
        lambda i: i.batch_code,
        _T.BATCH_CREATED,
        _T.BATCH_UPDATED,
        _T.BATCH_DELETED,
        facility=_own_facility,
    ),
    Spec(
        VaccineRecord,
        "vaccine_record",
        "la vacunación",
        "vacunaciones",
        _vaccine_record_meta,
        lambda i: f"{i.vaccine_name} — {i.animal.name} ({i.animal.code})",
        _T.VACCINE_CREATED,
        _T.VACCINE_UPDATED,
        _T.VACCINE_DELETED,
        # Sin columna de sede: es la del animal, como en los listados.
        facility=lambda i: i.animal.facility_id,
    ),
    Spec(
        Crop,
        "crop",
        "el cultivo",
        "cultivos",
        _crop_meta,
        lambda i: f"{i.code} ({i.name or i.get_type_display()})",
        _T.CROP_CREATED,
        _T.CROP_UPDATED,
        _T.CROP_DELETED,
        skip_empty_update=True,
        facility=_own_facility,
    ),
    Spec(
        Facility,
        "facility",
        "la sede",
        "sedes",
        _facility_meta,
        lambda i: i.name,
        _T.FACILITY_CREATED,
        _T.FACILITY_UPDATED,
        _T.FACILITY_DELETED,
        skip_empty_update=True,
        # La sede misma: quien no la tiene permitida no se entera de sus cambios.
        facility=lambda i: i.pk,
    ),
    Spec(
        Supplier,
        "supplier",
        "el proveedor",
        "proveedores",
        _supplier_meta,
        lambda i: i.name,
        _T.SUPPLIER_CREATED,
        _T.SUPPLIER_UPDATED,
        _T.SUPPLIER_DELETED,
        skip_empty_update=True,
        facility=_tenant_wide,
    ),
    Spec(
        Purchase,
        "purchase",
        "la compra",
        "compras",
        _purchase_meta,
        lambda i: f"a {i.supplier.name} por {i.total_amount}",
        _T.PURCHASE_CREATED,
        _T.PURCHASE_UPDATED,
        _T.PURCHASE_DELETED,
        skip_empty_update=True,
        facility=_own_facility,
    ),
    Spec(
        LossRecord,
        "loss",
        "la pérdida",
        "pérdidas",
        _loss_meta,
        lambda i: f"{i.get_cause_display()} por {i.estimated_value}",
        _T.LOSS_CREATED,
        _T.LOSS_UPDATED,
        _T.LOSS_DELETED,
        skip_empty_update=True,
        facility=_own_facility,
    ),
    Spec(
        User,
        "user",
        "al usuario",
        "usuarios",
        _user_meta,
        lambda i: f"{i.full_name or i.email} ({i.email})",
        _T.USER_CREATED,
        _T.USER_UPDATED,
        _T.USER_DELETED,
        skip_empty_update=True,
        facility=_tenant_wide,
    ),
]

_VERB_TEXT = {"created": "registró", "updated": "actualizó", "deleted": "eliminó"}
# El usuario y la sede suenan mejor con otro verbo y sin "el": se ajusta el
# texto por modelo, el tipo de notificación es el mismo patrón.
_NOUN_OVERRIDES = {
    ("user", "created"): "creó al usuario",
    ("user", "updated"): "actualizó al usuario",
    ("user", "deleted"): "eliminó al usuario",
    ("facility", "created"): "creó la sede",
}


def _tenant_of(instance):
    return getattr(instance, "tenant", None)


def _text(spec, verb, label):
    phrase = _NOUN_OVERRIDES.get((spec.key, verb))
    if phrase is None:
        phrase = f"{_VERB_TEXT[verb]} {spec.noun}"
    return phrase, label


def _emit_event(spec, instance, actor, verb, old=None):
    ntype = {"created": spec.created, "updated": spec.updated, "deleted": spec.deleted}[verb]
    label = spec.label(instance)
    phrase, _ = _text(spec, verb, label)
    if verb == "deleted":
        meta = spec.meta(instance)
    else:
        meta = _build_meta(spec.meta, instance, old, created=verb == "created")
    emit(
        instance.tenant,
        actor,
        spec.key,
        verb,
        spec.plural,
        ntype,
        label,
        message=f"{actor_name(actor)} {phrase} {label}",
        metadata=meta,
        facility_id=spec.facility(instance),
    )


def _make_pre_save(spec):
    def handler(sender, instance, raw=False, **kwargs):
        instance._old_snapshot = None
        instance._was_deleted = False
        if raw or instance._state.adding or not instance.pk:
            return
        try:
            old = spec.model.objects.get(pk=instance.pk)
            instance._old_snapshot = spec.meta(old)
            instance._was_deleted = getattr(old, "deleted_at", None) is not None
        except spec.model.DoesNotExist:
            pass
        except Exception:
            logger.exception("No se pudo leer el estado previo de %s", spec.key)

    return handler


def _make_post_save(spec):
    def handler(sender, instance, created=False, raw=False, **kwargs):
        if raw:
            return
        try:
            _on_post_save(spec, instance, created)
        except Exception:
            logger.exception("No se pudo registrar la actividad de %s", spec.key)

    return handler


def _on_post_save(spec, instance, created):
    tenant = _tenant_of(instance)
    actor = _actor_for(tenant)
    if actor is None:
        return
    old = getattr(instance, "_old_snapshot", None)
    deleted_at = getattr(instance, "deleted_at", None)
    if deleted_at is not None:
        # El borrado suave es un `save()`: se registra como baja, una sola vez, y
        # lo que se edite sobre una fila ya borrada no cuenta.
        if not created and not getattr(instance, "_was_deleted", False):
            _emit_event(spec, instance, actor, "deleted", old)
        return
    if spec.on_save is not None and spec.on_save(instance, old, created, actor):
        return
    if spec.skip_empty_update and not created and not _diff(old or {}, spec.meta(instance)):
        return
    _emit_event(spec, instance, actor, "created" if created else "updated", old)


def _make_post_delete(spec):
    def handler(sender, instance, **kwargs):
        try:
            tenant = _tenant_of(instance)
            actor = _actor_for(tenant)
            if actor is None:
                return
            _emit_event(spec, instance, actor, "deleted")
        except Exception:
            logger.exception("No se pudo registrar la baja de %s", spec.key)

    return handler


for _spec in SPECS:
    pre = _make_pre_save(_spec)
    post = _make_post_save(_spec)
    dele = _make_post_delete(_spec)
    uid = f"notifications_{_spec.key}"
    pre_save.connect(pre, sender=_spec.model, weak=False, dispatch_uid=f"{uid}_pre")
    post_save.connect(post, sender=_spec.model, weak=False, dispatch_uid=f"{uid}_post")
    post_delete.connect(dele, sender=_spec.model, weak=False, dispatch_uid=f"{uid}_del")


# ── Dosis Vacunacion (modelo deprecado, se mantiene la alerta) ──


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
        facility_id=instance.animal.facility_id,
    )


# ── Accesos por sede ──


@receiver(post_save, sender=UserFacilityPermission, dispatch_uid="notifications_facility_access")
def facility_access_granted(sender, instance, created, raw=False, **kwargs):
    if raw or not created:
        return
    actor = _actor_for(instance.tenant)
    if actor is None:
        return
    try:
        emit(
            instance.tenant,
            actor,
            "facility_access",
            "created",
            "accesos a sedes",
            _T.FACILITY_ACCESS_GRANTED,
            f"{instance.user.full_name or instance.user.email} → {instance.facility.name}",
            message=(
                f"{actor_name(actor)} dio acceso a la sede {instance.facility.name} "
                f"a {instance.user.full_name or instance.user.email}"
            ),
            metadata={
                "model": "facility_access",
                "id": str(instance.id),
                "usuario": instance.user.full_name or instance.user.email,
                "sede": instance.facility.name,
            },
            facility_id=TENANT_WIDE,
        )
    except Exception:
        logger.exception("No se pudo registrar el acceso a sede")


@receiver(post_delete, sender=UserFacilityPermission, dispatch_uid="notifications_facility_revoke")
def facility_access_revoked(sender, instance, **kwargs):
    actor = _actor_for(getattr(instance, "tenant", None))
    if actor is None:
        return
    try:
        user = instance.user
        facility = instance.facility
    except Exception:
        return
    try:
        emit(
            instance.tenant,
            actor,
            "facility_access",
            "deleted",
            "accesos a sedes",
            _T.FACILITY_ACCESS_REVOKED,
            f"{user.full_name or user.email} → {facility.name}",
            message=(
                f"{actor_name(actor)} retiró el acceso a la sede {facility.name} "
                f"a {user.full_name or user.email}"
            ),
            metadata={
                "model": "facility_access",
                "id": str(instance.id),
                "usuario": user.full_name or user.email,
                "sede": facility.name,
            },
            facility_id=TENANT_WIDE,
        )
    except Exception:
        logger.exception("No se pudo registrar el retiro de acceso a sede")


# ── Empresa, plan y facturación ──


@receiver(pre_save, sender=Company, dispatch_uid="notifications_company_pre")
def company_pre_save(sender, instance, raw=False, **kwargs):
    instance._old_company = None
    if raw or instance._state.adding:
        return
    old = Company.objects.filter(pk=instance.pk).first()
    if old is not None:
        instance._old_company = (old.nombre_legal, old.nit, old.direction)


@receiver(post_save, sender=Company, dispatch_uid="notifications_company_post")
def company_saved(sender, instance, created, raw=False, **kwargs):
    if raw or created:
        return
    actor = _actor_for(instance.tenant)
    if actor is None:
        return
    if getattr(instance, "_old_company", None) == (
        instance.nombre_legal,
        instance.nit,
        instance.direction,
    ):
        return
    try:
        emit(
            instance.tenant,
            actor,
            "company",
            "updated",
            "datos de empresa",
            _T.COMPANY_UPDATED,
            instance.nombre_legal,
            message=f"{actor_name(actor)} actualizó los datos de la empresa {instance.nombre_legal}",
            metadata={
                "model": "company",
                "id": str(instance.id),
                "nombre_legal": instance.nombre_legal,
                "nit": instance.nit,
                "direccion": instance.direction,
            },
            facility_id=TENANT_WIDE,
        )
    except Exception:
        logger.exception("No se pudo registrar el cambio de empresa")


@receiver(pre_save, sender=Tenant, dispatch_uid="notifications_tenant_pre")
def tenant_pre_save(sender, instance, raw=False, update_fields=None, **kwargs):
    instance._old_tenant = None
    if raw or instance._state.adding:
        return
    old = Tenant.objects.filter(pk=instance.pk).values("plan", "operation_type").first()
    instance._old_tenant = old


@receiver(post_save, sender=Tenant, dispatch_uid="notifications_tenant_post")
def tenant_saved(sender, instance, created, raw=False, **kwargs):
    old = getattr(instance, "_old_tenant", None)
    if raw or created or not old:
        return
    # Un cambio de plan puede venir de una licencia o de un pago (webhook, sin
    # usuario): se avisa a los admins igual, sin actor.
    actor = _actor_for(instance)
    try:
        if old["plan"] != instance.plan:
            emit(
                instance,
                actor,
                "plan",
                "updated",
                "cambios de plan",
                _T.PLAN_CHANGED,
                instance.plan,
                titulo=f"Plan cambiado a {instance.plan}",
                message=(
                    f"El plan de la cuenta cambió de {old['plan']} a {instance.plan}"
                    + (f" por {actor_name(actor)}" if actor else "")
                ),
                metadata={
                    "model": "tenant",
                    "plan_anterior": old["plan"],
                    "plan_nuevo": instance.plan,
                },
                facility_id=TENANT_WIDE,
            )
        if old["operation_type"] != instance.operation_type and actor is not None:
            emit(
                instance,
                actor,
                "operation_type",
                "updated",
                "cambios de tipo de operación",
                _T.OPERATION_TYPE_CHANGED,
                instance.operation_type,
                message=(
                    f"{actor_name(actor)} cambió el tipo de operación de "
                    f"{old['operation_type']} a {instance.operation_type}"
                ),
                metadata={
                    "model": "tenant",
                    "tipo_anterior": old["operation_type"],
                    "tipo_nuevo": instance.operation_type,
                },
                facility_id=TENANT_WIDE,
            )
    except Exception:
        logger.exception("No se pudo registrar el cambio de la cuenta")


@receiver(post_save, sender=PaymentMethod, dispatch_uid="notifications_payment_method")
def payment_method_saved(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    actor = _actor_for(instance.tenant)
    if actor is None:
        return
    try:
        verb = "registró" if created else "actualizó"
        emit(
            instance.tenant,
            actor,
            "payment_method",
            "created" if created else "updated",
            "métodos de pago",
            _T.PAYMENT_METHOD_UPDATED,
            f"{instance.card_brand} **** {instance.last_four}",
            message=(
                f"{actor_name(actor)} {verb} el método de pago "
                f"{instance.card_brand} terminada en {instance.last_four}"
            ),
            metadata={
                "model": "payment_method",
                "id": str(instance.id),
                "marca": instance.card_brand,
                "ultimos_cuatro": instance.last_four,
            },
            facility_id=TENANT_WIDE,
        )
    except Exception:
        logger.exception("No se pudo registrar el método de pago")


@receiver(pre_save, sender=Payment, dispatch_uid="notifications_payment_pre")
def payment_pre_save(sender, instance, raw=False, **kwargs):
    instance._old_payment_status = None
    if raw or instance._state.adding:
        return
    instance._old_payment_status = (
        Payment.objects.filter(pk=instance.pk).values_list("status", flat=True).first()
    )


@receiver(post_save, sender=Payment, dispatch_uid="notifications_payment_post")
def payment_saved(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    old = getattr(instance, "_old_payment_status", None)
    if instance.status == old or instance.status not in (
        Payment.Status.APPROVED,
        Payment.Status.DECLINED,
        Payment.Status.ERROR,
    ):
        return
    approved = instance.status == Payment.Status.APPROVED
    amount = instance.amount_in_cents / 100
    try:
        # Casi siempre lo resuelve el webhook de Wompi: sin usuario, para los admins.
        emit(
            instance.tenant,
            _actor_for(instance.tenant),
            "payment",
            "updated",
            "pagos",
            _T.PAYMENT_APPROVED if approved else _T.PAYMENT_DECLINED,
            instance.wompi_reference,
            titulo="Pago aprobado" if approved else "Pago rechazado",
            message=(
                f"Se aprobó el pago de {amount:,.0f} COP"
                if approved
                else f"No se pudo procesar el pago de {amount:,.0f} COP"
            ),
            metadata={
                "model": "payment",
                "id": str(instance.id),
                "estado": instance.status,
                "monto_cop": amount,
                "referencia": instance.wompi_reference,
            },
            facility_id=TENANT_WIDE,
        )
    except Exception:
        logger.exception("No se pudo registrar el pago")
