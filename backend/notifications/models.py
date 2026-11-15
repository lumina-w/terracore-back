import uuid

from django.db import models

from accounts.models import User
from core.models import Tenant


class Notification(models.Model):
    class Type(models.TextChoices):
        ANIMAL_CREATED = "animal_created", "Animal creado"
        ANIMAL_UPDATED = "animal_updated", "Animal actualizado"
        ANIMAL_DELETED = "animal_deleted", "Animal eliminado"
        ANIMAL_ENFERMO = "animal_enfermo", "Animal enfermo"
        SUPPLY_CREATED = "supply_created", "Insumo creado"
        SUPPLY_UPDATED = "supply_updated", "Insumo actualizado"
        SUPPLY_DELETED = "supply_deleted", "Insumo eliminado"
        TOOL_CREATED = "tool_created", "Herramienta creada"
        TOOL_UPDATED = "tool_updated", "Herramienta actualizada"
        TOOL_DELETED = "tool_deleted", "Herramienta eliminada"
        BATCH_CREATED = "batch_created", "Lote creado"
        BATCH_UPDATED = "batch_updated", "Lote actualizado"
        BATCH_DELETED = "batch_deleted", "Lote eliminado"
        LOTE_SOBRECOSTO = "lote_sobrecosto", "Lote con costo mayor al ingreso"
        VACCINE_CREATED = "vaccine_created", "Vacunación registrada"
        VACCINE_UPDATED = "vaccine_updated", "Vacunación actualizada"
        VACCINE_DELETED = "vaccine_deleted", "Vacunación eliminada"
        DOSIS_COMPLETADA = "dosis_completada", "Dosis completada"
        VACUNA_HOY = "vacuna_hoy", "Vacuna programada para mañana"
        VACUNA_VENCIDA = "vacuna_vencida", "Vacuna vencida sin aplicar"
        STOCK_LOW = "stock_low", "Stock bajo"
        STOCK_CRITICO = "stock_critico", "Stock crítico"
        CSV_EXPORT_COMPLETADO = "csv_export_completado", "Exportación CSV completada"
        CSV_IMPORT_REQUEST = "csv_import_request", "Solicitud de importación"
        CSV_IMPORT_APPROVED = "csv_import_approved", "Importación aprobada"
        CSV_IMPORT_REJECTED = "csv_import_rejected", "Importación rechazada"
        TRIAL_10_DAYS = "trial_10_days", "Trial: 10 días restantes"
        TRIAL_5_DAYS = "trial_5_days", "Trial: 5 días restantes"
        TRIAL_EXPIRED = "trial_expired", "Trial expirado"
        PLAN_RECOMMENDED = "plan_recommended", "Plan recomendado"
        WELCOME = "welcome", "Bienvenido"
        EXPORT_REQUEST_PENDING = "export_request_pending", "Solicitud de exportación pendiente"
        EXPORT_REQUEST_APPROVED = "export_request_approved", "Exportación aprobada"
        EXPORT_REQUEST_REJECTED = "export_request_rejected", "Exportación rechazada"
        # Actividad de los módulos que antes no se registraban. Mismo patrón
        # `<modelo>_created|updated|deleted` que animales o insumos.
        CROP_CREATED = "crop_created", "Cultivo creado"
        CROP_UPDATED = "crop_updated", "Cultivo actualizado"
        CROP_DELETED = "crop_deleted", "Cultivo eliminado"
        FACILITY_CREATED = "facility_created", "Sede creada"
        FACILITY_UPDATED = "facility_updated", "Sede actualizada"
        FACILITY_DELETED = "facility_deleted", "Sede eliminada"
        FACILITY_ACCESS_GRANTED = "facility_access_granted", "Acceso a sede otorgado"
        FACILITY_ACCESS_REVOKED = "facility_access_revoked", "Acceso a sede retirado"
        USER_CREATED = "user_created", "Usuario creado"
        USER_UPDATED = "user_updated", "Usuario actualizado"
        USER_DELETED = "user_deleted", "Usuario eliminado"
        PASSWORD_CHANGED = "password_changed", "Contraseña actualizada"
        SUPPLIER_CREATED = "supplier_created", "Proveedor creado"
        SUPPLIER_UPDATED = "supplier_updated", "Proveedor actualizado"
        SUPPLIER_DELETED = "supplier_deleted", "Proveedor eliminado"
        PURCHASE_CREATED = "purchase_created", "Compra registrada"
        PURCHASE_UPDATED = "purchase_updated", "Compra actualizada"
        PURCHASE_DELETED = "purchase_deleted", "Compra eliminada"
        LOSS_CREATED = "loss_created", "Pérdida registrada"
        LOSS_UPDATED = "loss_updated", "Pérdida actualizada"
        LOSS_DELETED = "loss_deleted", "Pérdida eliminada"
        COMPANY_UPDATED = "company_updated", "Datos de la empresa actualizados"
        PLAN_CHANGED = "plan_changed", "Plan cambiado"
        OPERATION_TYPE_CHANGED = "operation_type_changed", "Tipo de operación cambiado"
        PAYMENT_METHOD_UPDATED = "payment_method_updated", "Método de pago actualizado"
        PAYMENT_APPROVED = "payment_approved", "Pago aprobado"
        PAYMENT_DECLINED = "payment_declined", "Pago rechazado"
        VERIFICATION_APPROVED = "verification_approved", "Verificación aprobada"
        VERIFICATION_REJECTED = "verification_rejected", "Verificación rechazada"

    class WhatsAppStatus(models.TextChoices):
        SENT = "sent", "Enviado"
        DELIVERED = "delivered", "Entregado"
        READ = "read", "Leído"
        FAILED = "failed", "Fallido"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="notifications")
    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name="notifications")
    actor = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="triggered_notifications",
    )
    type = models.CharField(max_length=50, choices=Type.choices)
    titulo = models.CharField(max_length=255, blank=True, default="")
    message = models.TextField()
    read = models.BooleanField(default=False)
    leida_at = models.DateTimeField(null=True, blank=True)
    referencia_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    metadata = models.JSONField(default=dict, blank=True)
    # Todas las copias de un mismo evento (una por destinatario) comparten este
    # id. Sirve para no mostrar el evento N veces en el feed global del admin.
    event_id = models.UUIDField(null=True, blank=True, db_index=True)
    # Cuándo salió por WhatsApp (nulo: no salió). Evita el doble envío si la
    # tarea se reintentan o se encola dos veces.
    whatsapp_sent_at = models.DateTimeField(null=True, blank=True)
    whatsapp_message_id = models.CharField(max_length=128, blank=True, default="", db_index=True)
    whatsapp_status = models.CharField(
        max_length=16,
        choices=WhatsAppStatus.choices,
        blank=True,
        default="",
    )
    whatsapp_delivered_at = models.DateTimeField(null=True, blank=True)
    whatsapp_read_at = models.DateTimeField(null=True, blank=True)
    whatsapp_error_code = models.CharField(max_length=32, blank=True, default="")
    webpush_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "notifications"
        ordering = ["read", "-created_at"]

    def __str__(self):
        return f"Notification({self.type}, {self.recipient.email})"


def default_whatsapp_categories():
    return list(WHATSAPP_CATEGORIES)


# Categorías de aviso que pueden salir por WhatsApp, y los tipos de notificación
# de cada una. La actividad rutinaria (creado, editado, eliminado) nunca sale:
# solo las alertas que piden atención.
WHATSAPP_CATEGORY_TYPES = {
    "stock": (Notification.Type.STOCK_LOW, Notification.Type.STOCK_CRITICO),
    "vaccines": (Notification.Type.VACUNA_HOY, Notification.Type.VACUNA_VENCIDA),
    "animal_health": (Notification.Type.ANIMAL_ENFERMO,),
    "finance": (Notification.Type.LOTE_SOBRECOSTO,),
    "billing": (
        Notification.Type.TRIAL_10_DAYS,
        Notification.Type.TRIAL_5_DAYS,
        Notification.Type.TRIAL_EXPIRED,
        Notification.Type.PAYMENT_DECLINED,
    ),
    "verification": (
        Notification.Type.VERIFICATION_APPROVED,
        Notification.Type.VERIFICATION_REJECTED,
    ),
}
WHATSAPP_CATEGORIES = tuple(WHATSAPP_CATEGORY_TYPES)
WHATSAPP_CATEGORY_LABELS = {
    "stock": "Stock bajo o crítico de insumos",
    "vaccines": "Vacunas de mañana o vencidas",
    "animal_health": "Animales enfermos",
    "finance": "Lotes con costo mayor al ingreso",
    "billing": "Prueba gratis y pagos rechazados",
    "verification": "Resultado de la verificación de identidad y NIT",
}


class NotificationPreference(models.Model):
    """Preferencias de aviso de un usuario. Hoy: WhatsApp (opt-in explícito).

    Sin fila, o con `whatsapp_enabled=False`, no sale nada por WhatsApp. El
    consentimiento queda atado al número: `whatsapp_consent_phone` guarda el
    teléfono (E.164) que el usuario autorizó, y si cambia de número tiene que
    volver a activarlo.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="notification_preferences"
    )
    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="notification_preference"
    )
    whatsapp_enabled = models.BooleanField(default=False)
    whatsapp_categories = models.JSONField(default=default_whatsapp_categories, blank=True)
    whatsapp_consent_at = models.DateTimeField(null=True, blank=True)
    whatsapp_consent_phone = models.CharField(max_length=20, blank=True, default="")
    webpush_enabled = models.BooleanField(default=False)
    webpush_categories = models.JSONField(default=default_whatsapp_categories, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "notification_preferences"

    def __str__(self):
        return (
            f"NotificationPreference({self.user_id}, "
            f"whatsapp={self.whatsapp_enabled}, webpush={self.webpush_enabled})"
        )


class WebPushSubscription(models.Model):
    """Suscripción Web Push (RFC 8030) de un navegador o PWA instalada del usuario."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="webpush_subscriptions"
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="webpush_subscriptions"
    )
    endpoint = models.URLField(max_length=1024, unique=True)
    p256dh = models.CharField(max_length=255)
    auth = models.CharField(max_length=255)
    user_agent = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "webpush_subscriptions"
        indexes = [
            models.Index(fields=["user", "-created_at"], name="webpush_sub_user_created_idx"),
        ]

    def __str__(self):
        return f"WebPushSubscription({self.user_id})"


# `facility_id` de un evento que no habla de un registro con sede (usuarios,
# proveedores, accesos a sedes, empresa, plan, pagos, el resumen de una
# importación): lo reciben los admin y operarios de siempre. No es lo mismo que
# `None`, que es un registro sin sede (del consolidado, que un usuario acotado a
# sus sedes no ve). Quien registra un evento tiene que elegir uno de los dos.
TENANT_WIDE = object()


def notify_admins(
    tenant,
    actor,
    ntype,
    message,
    metadata=None,
    titulo="",
    referencia_id=None,
    include_actor=True,
    *,
    facility_id,
):
    """Registra un evento para los admin y operarios activos del tenant.

    `facility_id` es obligatorio: la sede del registro del que habla el evento
    (`None` si el registro no tiene sede) o `TENANT_WIDE` si el evento no es de
    un registro con sede. Con sede, el evento solo llega a quien puede verla
    (`services.event_recipients`), igual que los listados.

    El actor también recibe su copia, sin leer hasta que la abra como las demás: antes se le excluía, y quien
    trabaja solo, o el único admin, no veía en su actividad ni en su historial
    nada de lo que hacía. Las copias comparten `event_id`.
    """
    from .services import dispatch_webpush, dispatch_whatsapp, event_recipients

    recipients = {u.pk: u for u in event_recipients(tenant, facility_id)}
    if actor is not None and include_actor and getattr(actor, "tenant_id", None) == tenant.pk:
        recipients[actor.pk] = actor
    elif actor is not None:
        recipients.pop(actor.pk, None)
    if not recipients:
        return None

    event_id = uuid.uuid4()
    created = Notification.objects.bulk_create(
        [
            Notification(
                tenant=tenant,
                recipient=recipient,
                actor=actor,
                type=ntype,
                message=message,
                metadata=metadata or {},
                titulo=titulo,
                referencia_id=referencia_id,
                event_id=event_id,
            )
            for recipient in recipients.values()
        ]
    )
    dispatch_whatsapp(created)
    dispatch_webpush(created)
    return event_id
