import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from accounts.models import User
from core.permissions import IsProfessionalOrEnterprise
from facilities.services import permitted_facility_ids
from health.models import DosisVacunacion
from inventory.models import Supply

from . import whatsapp
from .models import (
    TENANT_WIDE,
    WHATSAPP_CATEGORY_LABELS,
    WHATSAPP_CATEGORY_TYPES,
    Notification,
    NotificationPreference,
)

logger = logging.getLogger(__name__)

_TOOL_NOTIFICATION_TYPES = frozenset(
    {
        Notification.Type.TOOL_CREATED,
        Notification.Type.TOOL_UPDATED,
        Notification.Type.TOOL_DELETED,
    }
)


def is_tool_notification(notification):
    """La notificación habla de una herramienta: por su tipo, o porque su
    metadata apunta a una (`model == "tool"`, lo que escriben las señales)."""
    if notification.type in _TOOL_NOTIFICATION_TYPES:
        return True
    metadata = notification.metadata
    return isinstance(metadata, dict) and metadata.get("model") == "tool"


def ensure_notification_plan_access(request, notification):
    """Abre el detalle de una notificación solo si el plan del tenant abre el
    módulo del que habla.

    El detalle de una herramienta lee el estado vivo de la fila (nombre, costos,
    notas), así que no puede abrirse en un plan sin Herramientas: se aplica la
    misma regla del módulo (`IsProfessionalOrEnterprise`, la de `ToolViewSet` y
    del pull de `/sync/`) y se responde igual que `/inventory/tools/`: 403
    `module_not_available`, con el mismo cuerpo (`current_plan`, `required_plan`
    y `upgrade_url`). Las notificaciones de los demás módulos no dependen del
    plan.
    """
    if is_tool_notification(notification):
        if not IsProfessionalOrEnterprise().has_permission(request, None):
            raise PermissionDenied("Este módulo no está disponible en tu plan.")


def event_recipients(tenant, facility_id):
    """Admin y operarios activos del tenant que reciben un evento.

    `facility_id` es la sede del registro del que habla el evento, o
    `TENANT_WIDE` si no habla de un registro con sede: ese lo reciben todos.

    Con sede vale la regla de los listados (`scope_to_permitted_facilities`): el
    admin nunca está acotado, y el resto lo recibe si no tiene restricción o si
    esa sede es una de las suyas. `None` es un registro sin sede: pertenece al
    consolidado, que un usuario acotado no ve, así que no lo recibe. Falla
    cerrado, también si al usuario acotado no le queda ninguna sede.
    """
    users = User.objects.filter(tenant=tenant, role__in=["admin", "operator"], is_active=True)
    if facility_id is TENANT_WIDE:
        return list(users)
    return [user for user in users if _may_see_facility(user, facility_id)]


def _may_see_facility(user, facility_id):
    if user.role == User.Role.ADMIN:
        return True
    ids = permitted_facility_ids(user)
    return ids is None or facility_id in ids


def _notify_tenant_admins(
    tenant, ntype, message, titulo="", metadata=None, referencia_id=None, *, facility_id
):
    admins = event_recipients(tenant, facility_id)
    created = Notification.objects.bulk_create(
        [
            Notification(
                tenant=tenant,
                recipient=admin,
                actor=None,
                type=ntype,
                titulo=titulo,
                message=message,
                metadata=metadata or {},
                referencia_id=referencia_id,
            )
            for admin in admins
        ]
    )
    dispatch_whatsapp(created)


def notify_verification_result(req):
    """Tells the tenant's active admins how the review of their documents ended."""
    approved = req.status == "approved"
    if approved:
        titulo = "Verificación aprobada"
        what = "tu identidad y el NIT" if req.includes_company else "tu identidad"
        message = f"Revisamos tus documentos y verificamos {what}."
    else:
        titulo = "Verificación rechazada"
        message = (
            f"No pudimos verificar tus documentos: {req.rejection_reason} "
            "Puedes enviarlos de nuevo desde tu perfil."
        )
    admins = User.objects.filter(tenant=req.tenant, role=User.Role.ADMIN, is_active=True)
    created = Notification.objects.bulk_create(
        [
            Notification(
                tenant=req.tenant,
                recipient=admin,
                actor=None,
                type=(
                    Notification.Type.VERIFICATION_APPROVED
                    if approved
                    else Notification.Type.VERIFICATION_REJECTED
                ),
                titulo=titulo,
                message=message,
                metadata={"includes_company": req.includes_company},
                referencia_id=req.id,
            )
            for admin in admins
        ]
    )
    dispatch_whatsapp(created)


def _notificar_dosis_proximas():
    """22:00 — dosis programadas para mañana → vacuna_hoy."""
    manana = timezone.localdate() + timedelta(days=1)
    dosis_qs = DosisVacunacion.objects.filter(
        fecha_programada=manana, estado=DosisVacunacion.Estado.PROGRAMADA
    ).select_related("animal", "vacuna", "tenant")
    for d in dosis_qs:
        already = Notification.objects.filter(
            tenant=d.tenant,
            type=Notification.Type.VACUNA_HOY,
            referencia_id=d.id,
        ).exists()
        if already:
            continue
        _notify_tenant_admins(
            tenant=d.tenant,
            ntype=Notification.Type.VACUNA_HOY,
            titulo=f"Vacuna mañana: {d.vacuna.nombre}",
            message=(
                f"Vacuna programada para mañana ({manana}): "
                f"{d.vacuna.nombre} — {d.animal.name} ({d.animal.code})"
            ),
            metadata={
                "dosis_id": str(d.id),
                "animal": d.animal.name,
                "animal_code": d.animal.code,
                "vacuna": d.vacuna.nombre,
                "fecha_programada": str(d.fecha_programada),
            },
            referencia_id=d.id,
            facility_id=d.animal.facility_id,
        )


def _notificar_vacunas_vencidas():
    """00:01 — dosis programadas cuya fecha ya pasó sin aplicarse → vacuna_vencida."""
    hoy = timezone.localdate()
    vencidas_qs = DosisVacunacion.objects.filter(
        fecha_programada__lt=hoy, estado=DosisVacunacion.Estado.PROGRAMADA
    ).select_related("animal", "vacuna", "tenant")
    for d in vencidas_qs:
        already = Notification.objects.filter(
            tenant=d.tenant,
            type=Notification.Type.VACUNA_VENCIDA,
            referencia_id=d.id,
            created_at__date=hoy,
        ).exists()
        if already:
            continue
        _notify_tenant_admins(
            tenant=d.tenant,
            ntype=Notification.Type.VACUNA_VENCIDA,
            titulo=f"Vacuna vencida: {d.vacuna.nombre}",
            message=(
                f"Dosis no aplicada: {d.vacuna.nombre} — {d.animal.name} ({d.animal.code}), "
                f"fecha programada: {d.fecha_programada}"
            ),
            metadata={
                "dosis_id": str(d.id),
                "animal": d.animal.name,
                "animal_code": d.animal.code,
                "vacuna": d.vacuna.nombre,
                "fecha_programada": str(d.fecha_programada),
            },
            referencia_id=d.id,
            facility_id=d.animal.facility_id,
        )


def _notificar_stock_critico():
    """08:00 — insumos con quantity < min_quantity → stock_critico."""
    hoy = timezone.localdate()
    suministros_qs = Supply.objects.filter(
        quantity__lt=F("min_quantity"), deleted_at__isnull=True
    ).select_related("tenant")
    for s in suministros_qs:
        already = Notification.objects.filter(
            tenant=s.tenant,
            type=Notification.Type.STOCK_CRITICO,
            referencia_id=s.id,
            created_at__date=hoy,
        ).exists()
        if already:
            continue
        _notify_tenant_admins(
            tenant=s.tenant,
            ntype=Notification.Type.STOCK_CRITICO,
            titulo=f"Stock crítico: {s.name}",
            message=(
                f"Stock crítico: {s.name} ({s.code}) tiene {s.quantity} {s.unit} "
                f"(mínimo: {s.min_quantity})"
            ),
            metadata={
                "supply_id": str(s.id),
                "name": s.name,
                "code": s.code,
                "quantity": str(s.quantity),
                "min_quantity": str(s.min_quantity),
                "unit": s.unit,
            },
            referencia_id=s.id,
            facility_id=s.facility_id,
        )


def _limpiar_notificaciones_antiguas():
    """Delete notifications older than 90 days (el historial de actividad)."""
    limite = timezone.now() - timedelta(days=90)
    Notification.objects.filter(created_at__lt=limite).delete()


def generar_notificaciones_diarias():
    _notificar_dosis_proximas()
    _notificar_vacunas_vencidas()
    _notificar_stock_critico()
    _limpiar_notificaciones_antiguas()


# ── WhatsApp ────────────────────────────────────────────────────────────────

_TYPE_TO_CATEGORY = {t: cat for cat, types in WHATSAPP_CATEGORY_TYPES.items() for t in types}
# Solo reciben avisos quienes ya reciben notificaciones in-app.
_WHATSAPP_ROLES = (User.Role.ADMIN, User.Role.OPERATOR)


def whatsapp_category(ntype):
    """Categoría de WhatsApp de un tipo de notificación, o `None` si no sale."""
    return _TYPE_TO_CATEGORY.get(ntype)


def whatsapp_category_options():
    return [{"key": key, "label": label} for key, label in WHATSAPP_CATEGORY_LABELS.items()]


def phone_status(user):
    """`(e164, enmascarado)` del teléfono del usuario; `(None, "")` si no es válido."""
    e164 = whatsapp.normalize_phone(user.phone)
    return e164, (whatsapp.mask_phone(user.phone) if e164 else "")


def preference_for(user):
    pref = NotificationPreference.objects.filter(user=user).first()
    return pref


def serialize_preferences(user):
    pref = preference_for(user)
    e164, masked = phone_status(user)
    enabled = bool(pref and pref.whatsapp_enabled)
    return {
        "whatsapp_available": whatsapp.is_configured(),
        "whatsapp_enabled": enabled,
        "whatsapp_categories": (
            list(pref.whatsapp_categories) if pref else list(WHATSAPP_CATEGORY_TYPES)
        ),
        "whatsapp_consent_at": pref.whatsapp_consent_at if pref else None,
        # Activo de verdad: opt-in vigente y el teléfono de hoy es el autorizado.
        "whatsapp_active": bool(
            enabled
            and e164
            and pref.whatsapp_consent_phone == e164
            and user.role in _WHATSAPP_ROLES
        ),
        "phone_masked": masked,
        "phone_valid": e164 is not None,
        "categories": whatsapp_category_options(),
    }


def update_preferences(user, data):
    """Aplica `whatsapp_enabled` y `whatsapp_categories` (parcial).

    Activar exige un teléfono válido y un rol que reciba notificaciones, y
    registra el consentimiento (fecha y número). Lanza `ValidationError` con el
    contrato de errores del proyecto.
    """
    from rest_framework.exceptions import ValidationError

    enabled = data.get("whatsapp_enabled")
    categories = data.get("whatsapp_categories")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValidationError(
            {"whatsapp_enabled": "Indica si activas o no los avisos (true o false)."}
        )
    if categories is not None:
        if not isinstance(categories, list) or any(
            c not in WHATSAPP_CATEGORY_TYPES for c in categories
        ):
            raise ValidationError(
                {"whatsapp_categories": "Elige solo categorías de aviso válidas."}
            )
        categories = list(dict.fromkeys(categories))

    pref, _ = NotificationPreference.objects.get_or_create(
        user=user, defaults={"tenant": user.tenant}
    )
    update_fields = []
    if enabled is True:
        if user.role not in _WHATSAPP_ROLES:
            raise ValidationError({"whatsapp_enabled": "Tu rol no recibe notificaciones."})
        e164, _masked = phone_status(user)
        if e164 is None:
            raise ValidationError(
                {
                    "phone": "Agrega en tu perfil un teléfono con indicativo, "
                    "por ejemplo +57 3001234567, para activar WhatsApp."
                }
            )
        if not (pref.whatsapp_enabled and pref.whatsapp_consent_phone == e164):
            pref.whatsapp_consent_at = timezone.now()
            pref.whatsapp_consent_phone = e164
            update_fields += ["whatsapp_consent_at", "whatsapp_consent_phone"]
        pref.whatsapp_enabled = True
        update_fields.append("whatsapp_enabled")
    elif enabled is False:
        pref.whatsapp_enabled = False
        update_fields.append("whatsapp_enabled")
    if categories is not None:
        pref.whatsapp_categories = categories
        update_fields.append("whatsapp_categories")
    if update_fields:
        pref.save(update_fields=[*update_fields, "updated_at"])
    return serialize_preferences(user)


def whatsapp_target(notification):
    """Teléfono E.164 al que debe salir `notification`, o `None` si no debe salir.

    Reúne todas las condiciones (también las revisa la tarea al enviar, por si
    algo cambió en la cola): categoría que sale, copia no leída y que no sea la del
    propio autor (nadie recibe un WhatsApp de lo que acaba de hacer), usuario activo con rol que recibe avisos, opt-in vigente,
    categoría elegida y teléfono válido que sigue siendo el autorizado.
    """
    category = whatsapp_category(notification.type)
    if category is None or notification.read or notification.whatsapp_sent_at is not None:
        return None
    if notification.actor_id is not None and notification.actor_id == notification.recipient_id:
        return None
    user = notification.recipient
    if not user.is_active or user.role not in _WHATSAPP_ROLES:
        return None
    pref = preference_for(user)
    if (
        pref is None
        or not pref.whatsapp_enabled
        or category not in (pref.whatsapp_categories or [])
    ):
        return None
    e164 = whatsapp.normalize_phone(user.phone)
    if e164 is None or pref.whatsapp_consent_phone != e164:
        return None
    return e164


def dispatch_whatsapp(notifications):
    """Encola el envío por WhatsApp de las notificaciones que correspondan.

    Nunca rompe a quien la llama: sin WhatsApp configurado no hace nada (falla
    cerrado) y cualquier error se registra y se traga.
    """
    if not whatsapp.is_configured():
        return
    try:
        from django.db import transaction

        from .tasks import send_whatsapp_notification

        for notification in notifications:
            if whatsapp_category(notification.type) is None:
                continue
            transaction.on_commit(
                lambda pk=str(notification.pk): send_whatsapp_notification.delay(pk)
            )
    except Exception:
        logger.exception("No se pudo encolar el envío por WhatsApp")


def send_whatsapp_for(notification_id):
    """Envía una notificación por WhatsApp. Devuelve `"sent"`, `"skipped"`.

    Lanza `whatsapp.WhatsAppError` si el envío falla (la tarea decide si reintenta).
    """
    notification = (
        Notification.objects.select_related("recipient").filter(pk=notification_id).first()
    )
    if notification is None or not whatsapp.is_configured():
        return "skipped"
    to = whatsapp_target(notification)
    if to is None:
        return "skipped"
    category = whatsapp_category(notification.type)
    template = settings.WHATSAPP_TEMPLATES.get(category) or settings.WHATSAPP_TEMPLATE_DEFAULT
    title = notification.titulo or dict(Notification.Type.choices).get(notification.type, "Aviso")
    whatsapp.send_template(to, template, [title, notification.message])
    Notification.objects.filter(pk=notification.pk, whatsapp_sent_at__isnull=True).update(
        whatsapp_sent_at=timezone.now()
    )
    return "sent"
