import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from core.permissions import IsProfessionalOrEnterprise
from facilities.services import permitted_facility_ids
from health.models import VaccineRecord
from health.services import get_filtered_vaccine_records
from inventory.models import Supply

from . import webpush, whatsapp
from .models import (
    TENANT_WIDE,
    WHATSAPP_CATEGORY_LABELS,
    WHATSAPP_CATEGORY_TYPES,
    Notification,
    NotificationPreference,
    WebPushSubscription,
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
    dispatch_webpush(created)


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
    dispatch_webpush(created)


# ── Avisos de próxima dosis (VaccineRecord) ─────────────────────────────────


def _proximas_dosis(flag, **filters):
    """Registros con la próxima dosis por vencer (`"due_soon"`) o vencida
    (`"expired"`), de todos los tenants, que todavía piden un aviso. `filters`
    acota más dentro de esa regla (el día exacto de la próxima dosis).

    Qué es vencida o por vencer no se decide aquí: es el filtro del listado y del
    Panel (`health.services.get_filtered_vaccine_records`), que ya deja fuera los
    registros borrados y las próximas dosis marcadas como aplicadas. Los avisos
    dejan fuera además lo que ya no se va a vacunar: el animal borrado y el que
    salió del hato (`Animal.in_herd_q`, la regla del Panel y de Finanzas).
    """
    tenants = Tenant.objects.filter(pk__in=VaccineRecord.objects.values("tenant_id"))
    for tenant in tenants:
        yield from (
            get_filtered_vaccine_records(tenant, {flag: "true"})
            .filter(animal__deleted_at__isnull=True, **filters)
            .filter(Animal.in_herd_q("animal__"))
            .select_related("animal", "tenant")
        )


def _proxima_dosis_meta(record):
    """Las mismas claves que la actividad de una vacunación (`signals.py`): el
    detalle de la campana ya las sabe mostrar, y `model` + `id` apuntan al
    registro. `fecha_vencimiento` es la fecha de la próxima dosis (`expires_at`)
    por la que se avisa."""
    return {
        "model": "vaccine_record",
        "id": str(record.id),
        "vacuna": record.vaccine_name,
        "codigo": record.code,
        "animal": record.animal.name,
        "animal_codigo": record.animal.code,
        "fecha_vencimiento": str(record.expires_at),
    }


def _fecha(day):
    return day.strftime("%d/%m/%Y")


def _notificar_dosis_proximas():
    """22:00. Próxima dosis de mañana, sin aplicar: `vacuna_hoy`.

    Un aviso por registro y por fecha de próxima dosis: correr el job dos veces
    no duplica, y una próxima dosis que se reprograma recibe su propio aviso
    cuando la fecha nueva sea "mañana".
    """
    manana = timezone.localdate() + timedelta(days=1)
    # "Mañana" es un día dentro de "por vencer" (hoy a 30 días, sin aplicar).
    for record in _proximas_dosis("due_soon", expires_at=manana):
        already = Notification.objects.filter(
            tenant_id=record.tenant_id,
            type=Notification.Type.VACUNA_HOY,
            referencia_id=record.id,
            metadata__fecha_vencimiento=str(record.expires_at),
        ).exists()
        if already:
            continue
        animal = record.animal
        _notify_tenant_admins(
            tenant=record.tenant,
            ntype=Notification.Type.VACUNA_HOY,
            titulo=f"Vacuna mañana: {record.vaccine_name}",
            message=(
                f"Mañana ({_fecha(manana)}) toca la próxima dosis de {record.vaccine_name} "
                f"de {animal.name} ({animal.code})."
            ),
            metadata=_proxima_dosis_meta(record),
            referencia_id=record.id,
            facility_id=animal.facility_id,
        )


def _vencidas_ya_avisadas(tenant_id, hoy):
    """POLÍTICA del aviso de vacuna vencida. Vive solo aquí.

    Decisión de la dueña del producto (2026-11-12): el aviso se repite TODOS
    LOS DÍAS mientras la próxima dosis siga vencida y sin marcar como aplicada,
    sin tope de antigüedad. Por eso la única deduplicación es "un aviso por
    registro y por día": devuelve los registros del tenant que ya tienen su
    `vacuna_vencida` de hoy, para que correr el job dos veces el mismo día no
    duplique. Lo que detiene los avisos no está aquí sino en el dato: marcar la
    próxima dosis como aplicada, reprogramarla, borrar el registro o dar de baja
    al animal lo sacan de `_proximas_dosis` desde la corrida siguiente.

    Para volver a "una sola vez por registro y fecha", quita el filtro por día
    y compara `metadata__fecha_vencimiento`, como hace `_notificar_dosis_proximas`.
    """
    return set(
        Notification.objects.filter(
            tenant_id=tenant_id,
            type=Notification.Type.VACUNA_VENCIDA,
            created_at__date=hoy,
        ).values_list("referencia_id", flat=True)
    )


def _notificar_vacunas_vencidas():
    """00:01. Próxima dosis vencida y sin aplicar: `vacuna_vencida`, según la
    política de `_vencidas_ya_avisadas` (una por registro y por día)."""
    hoy = timezone.localdate()
    avisadas = {}
    for record in _proximas_dosis("expired"):
        if record.tenant_id not in avisadas:
            avisadas[record.tenant_id] = _vencidas_ya_avisadas(record.tenant_id, hoy)
        if record.id in avisadas[record.tenant_id]:
            continue
        animal = record.animal
        _notify_tenant_admins(
            tenant=record.tenant,
            ntype=Notification.Type.VACUNA_VENCIDA,
            titulo=f"Vacuna vencida: {record.vaccine_name}",
            message=(
                f"La próxima dosis de {record.vaccine_name} de {animal.name} ({animal.code}) "
                f"venció el {_fecha(record.expires_at)} y no está marcada como aplicada. "
                "Aplícala o márcala como aplicada en Salud Animal."
            ),
            metadata=_proxima_dosis_meta(record),
            referencia_id=record.id,
            facility_id=animal.facility_id,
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
    webpush_enabled = bool(pref and pref.webpush_enabled)
    subs_count = WebPushSubscription.objects.filter(user=user).count()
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
        "webpush_available": webpush.is_configured(),
        "webpush_vapid_public_key": (
            settings.WEBPUSH_VAPID_PUBLIC_KEY if webpush.is_configured() else ""
        ),
        "webpush_enabled": webpush_enabled,
        "webpush_categories": (
            list(pref.webpush_categories) if pref else list(WHATSAPP_CATEGORY_TYPES)
        ),
        "webpush_subscriptions_count": subs_count,
        "webpush_active": bool(
            webpush_enabled and subs_count > 0 and user.role in _WHATSAPP_ROLES
        ),
        "categories": whatsapp_category_options(),
    }


def update_preferences(user, data):
    """Aplica preferencias de WhatsApp y Web Push (parcial).

    Activar WhatsApp exige un teléfono válido y un rol que reciba notificaciones, y
    registra el consentimiento (fecha y número). Lanza `ValidationError` con el
    contrato de errores del proyecto.
    """
    from rest_framework.exceptions import ValidationError

    enabled = data.get("whatsapp_enabled")
    categories = data.get("whatsapp_categories")
    webpush_enabled = data.get("webpush_enabled")
    webpush_categories = data.get("webpush_categories")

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

    if webpush_enabled is not None and not isinstance(webpush_enabled, bool):
        raise ValidationError(
            {"webpush_enabled": "Indica si activas o no los avisos del dispositivo (true o false)."}
        )
    if webpush_categories is not None:
        if not isinstance(webpush_categories, list) or any(
            c not in WHATSAPP_CATEGORY_TYPES for c in webpush_categories
        ):
            raise ValidationError(
                {"webpush_categories": "Elige solo categorías de aviso válidas."}
            )
        webpush_categories = list(dict.fromkeys(webpush_categories))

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

    if webpush_enabled is True:
        if user.role not in _WHATSAPP_ROLES:
            raise ValidationError({"webpush_enabled": "Tu rol no recibe notificaciones."})
        pref.webpush_enabled = True
        update_fields.append("webpush_enabled")
    elif webpush_enabled is False:
        pref.webpush_enabled = False
        update_fields.append("webpush_enabled")
    if webpush_categories is not None:
        pref.webpush_categories = webpush_categories
        update_fields.append("webpush_categories")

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
    wamid = whatsapp.send_template(to, template, [title, notification.message]) or ""
    Notification.objects.filter(pk=notification.pk, whatsapp_sent_at__isnull=True).update(
        whatsapp_sent_at=timezone.now(),
        whatsapp_message_id=wamid[:128],
        whatsapp_status=Notification.WhatsAppStatus.SENT,
    )
    return "sent"


_WHATSAPP_STATUS_RANK = {
    "": 0,
    Notification.WhatsAppStatus.SENT: 1,
    Notification.WhatsAppStatus.DELIVERED: 2,
    Notification.WhatsAppStatus.READ: 3,
}


def apply_whatsapp_statuses(payload):
    """Aplica los eventos de estado (`sent`, `delivered`, `read`, `failed`) del webhook de Meta.

    Busca cada `Notification` por `whatsapp_message_id` (`wamid`) y avanza su
    estado sin retroceder (`sent` -> `delivered` -> `read`; `failed` solo aplica
    si aún no llegó a `delivered` ni `read`). Nunca escribe el número del
    destinatario en los logs. Devuelve cuántas filas se actualizaron.
    """
    if not isinstance(payload, dict):
        return 0

    now = timezone.now()
    updated_count = 0
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return 0

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            statuses = value.get("statuses")
            if not isinstance(statuses, list):
                continue
            for item in statuses:
                if not isinstance(item, dict):
                    continue
                wamid = str(item.get("id") or "").strip()[:128]
                raw_status = str(item.get("status") or "").strip().lower()
                if not wamid or raw_status not in Notification.WhatsAppStatus.values:
                    continue

                notification = Notification.objects.filter(whatsapp_message_id=wamid).first()
                if notification is None:
                    continue

                current = notification.whatsapp_status or ""
                update_fields = []

                if raw_status == Notification.WhatsAppStatus.FAILED:
                    if current in (
                        Notification.WhatsAppStatus.DELIVERED,
                        Notification.WhatsAppStatus.READ,
                    ):
                        continue
                    errors = item.get("errors")
                    error_code = ""
                    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                        code_val = errors[0].get("code")
                        if code_val is not None:
                            error_code = str(code_val)[:32]
                    if current != Notification.WhatsAppStatus.FAILED:
                        notification.whatsapp_status = Notification.WhatsAppStatus.FAILED
                        update_fields.append("whatsapp_status")
                    if error_code and notification.whatsapp_error_code != error_code:
                        notification.whatsapp_error_code = error_code
                        update_fields.append("whatsapp_error_code")
                    if update_fields:
                        notification.save(update_fields=update_fields)
                        updated_count += 1
                        logger.warning(
                            "WhatsApp: entrega fallida para notificación %s (código Meta %s)",
                            notification.pk,
                            error_code or "desconocido",
                        )
                    continue

                if current == Notification.WhatsAppStatus.FAILED:
                    continue

                if _WHATSAPP_STATUS_RANK.get(raw_status, 0) > _WHATSAPP_STATUS_RANK.get(current, 0):
                    notification.whatsapp_status = raw_status
                    update_fields.append("whatsapp_status")

                if (
                    raw_status
                    in (
                        Notification.WhatsAppStatus.DELIVERED,
                        Notification.WhatsAppStatus.READ,
                    )
                    and notification.whatsapp_delivered_at is None
                ):
                    notification.whatsapp_delivered_at = now
                    update_fields.append("whatsapp_delivered_at")

                if (
                    raw_status == Notification.WhatsAppStatus.READ
                    and notification.whatsapp_read_at is None
                ):
                    notification.whatsapp_read_at = now
                    update_fields.append("whatsapp_read_at")

                if update_fields:
                    notification.save(update_fields=update_fields)
                    updated_count += 1

    return updated_count


# ── Web Push (PWA instalada) ────────────────────────────────────────────────


def subscribe_webpush(user, data, user_agent=""):
    """Registra o actualiza la suscripción Web Push de un dispositivo y activa el opt-in."""
    from rest_framework.exceptions import ValidationError

    if user.role not in _WHATSAPP_ROLES:
        raise ValidationError({"webpush_enabled": "Tu rol no recibe notificaciones."})
    if not isinstance(data, dict):
        raise ValidationError({"detail": "Datos de suscripción inválidos."})

    raw_endpoint = data.get("endpoint")
    keys = data.get("keys") if isinstance(data.get("keys"), dict) else {}
    raw_p256dh = keys.get("p256dh") or data.get("p256dh")
    raw_auth = keys.get("auth") or data.get("auth")
    try:
        endpoint, p256dh, auth = webpush.validate_subscription_keys(
            str(raw_endpoint or ""),
            str(raw_p256dh or ""),
            str(raw_auth or ""),
        )
    except ValueError as exc:
        raise ValidationError({"endpoint": str(exc)}) from None

    WebPushSubscription.objects.update_or_create(
        endpoint=endpoint,
        defaults={
            "tenant": user.tenant,
            "user": user,
            "p256dh": p256dh,
            "auth": auth,
            "user_agent": str(user_agent or "")[:255],
        },
    )
    pref, _ = NotificationPreference.objects.get_or_create(
        user=user, defaults={"tenant": user.tenant}
    )
    if not pref.webpush_enabled:
        pref.webpush_enabled = True
        pref.save(update_fields=["webpush_enabled", "updated_at"])
    return serialize_preferences(user)


def unsubscribe_webpush(user, data):
    """Elimina la suscripción Web Push de un dispositivo (o todas si no viene `endpoint`)."""
    endpoint = ""
    if isinstance(data, dict):
        endpoint = str(data.get("endpoint") or "").strip()
    qs = WebPushSubscription.objects.filter(user=user)
    if endpoint:
        qs = qs.filter(endpoint=endpoint)
    qs.delete()

    if not WebPushSubscription.objects.filter(user=user).exists():
        pref = preference_for(user)
        if pref and pref.webpush_enabled:
            pref.webpush_enabled = False
            pref.save(update_fields=["webpush_enabled", "updated_at"])
    return serialize_preferences(user)


def webpush_subscriptions_for(notification):
    """Suscripciones Web Push a las que debe salir `notification`, o `[]` si no aplica."""
    category = whatsapp_category(notification.type)
    if category is None or notification.read or notification.webpush_sent_at is not None:
        return []
    if notification.actor_id is not None and notification.actor_id == notification.recipient_id:
        return []
    user = notification.recipient
    if not user.is_active or user.role not in _WHATSAPP_ROLES:
        return []
    pref = preference_for(user)
    if (
        pref is None
        or not pref.webpush_enabled
        or category not in (pref.webpush_categories or [])
    ):
        return []
    return list(WebPushSubscription.objects.filter(user=user))


def dispatch_webpush(notifications):
    """Encola el envío por Web Push de las notificaciones que correspondan."""
    if not webpush.is_configured():
        return
    try:
        from django.db import transaction

        from .tasks import send_webpush_notification

        for notification in notifications:
            if whatsapp_category(notification.type) is None:
                continue
            transaction.on_commit(
                lambda pk=str(notification.pk): send_webpush_notification.delay(pk)
            )
    except Exception:
        logger.exception("No se pudo encolar el envío por Web Push")


def send_webpush_for(notification_id):
    """Envía una notificación por Web Push a los dispositivos suscritos del destinatario.

    Devuelve `"sent"` o `"skipped"`. Elimina suscripciones que contesten 404/410
    y relanza `webpush.WebPushError` si todas fallan y alguna es reintentable.
    """
    notification = (
        Notification.objects.select_related("recipient").filter(pk=notification_id).first()
    )
    if notification is None or not webpush.is_configured():
        return "skipped"
    subscriptions = webpush_subscriptions_for(notification)
    if not subscriptions:
        return "skipped"

    title = notification.titulo or dict(Notification.Type.choices).get(notification.type, "Aviso")
    payload = {
        "id": str(notification.pk),
        "type": notification.type,
        "title": title,
        "body": notification.message,
        "url": "/actividad",
    }

    sent_any = False
    retryable_exc = None
    last_exc = None
    for sub in subscriptions:
        try:
            webpush.send_webpush(sub.endpoint, sub.p256dh, sub.auth, payload)
            sent_any = True
        except webpush.WebPushError as exc:
            if exc.gone:
                sub.delete()
                continue
            last_exc = exc
            if exc.retryable:
                retryable_exc = exc

    if sent_any:
        Notification.objects.filter(pk=notification.pk, webpush_sent_at__isnull=True).update(
            webpush_sent_at=timezone.now()
        )
        return "sent"

    if retryable_exc is not None:
        raise retryable_exc
    if last_exc is not None:
        raise last_exc
    return "skipped"
