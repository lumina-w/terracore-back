import uuid
from django.db import models
from core.models import Tenant
from accounts.models import User


class Notification(models.Model):
    class Type(models.TextChoices):
        ANIMAL_CREATED      = 'animal_created',      'Animal creado'
        ANIMAL_UPDATED      = 'animal_updated',      'Animal actualizado'
        ANIMAL_DELETED      = 'animal_deleted',      'Animal eliminado'
        SUPPLY_CREATED      = 'supply_created',      'Insumo creado'
        SUPPLY_UPDATED      = 'supply_updated',      'Insumo actualizado'
        SUPPLY_DELETED      = 'supply_deleted',      'Insumo eliminado'
        TOOL_CREATED        = 'tool_created',        'Herramienta creada'
        TOOL_UPDATED        = 'tool_updated',        'Herramienta actualizada'
        TOOL_DELETED        = 'tool_deleted',        'Herramienta eliminada'
        BATCH_CREATED       = 'batch_created',       'Lote creado'
        BATCH_UPDATED       = 'batch_updated',       'Lote actualizado'
        BATCH_DELETED       = 'batch_deleted',       'Lote eliminado'
        VACCINE_CREATED     = 'vaccine_created',     'Vacunación registrada'
        VACCINE_UPDATED     = 'vaccine_updated',     'Vacunación actualizada'
        VACCINE_DELETED     = 'vaccine_deleted',     'Vacunación eliminada'
        STOCK_LOW           = 'stock_low',           'Stock bajo'
        CSV_IMPORT_REQUEST  = 'csv_import_request',  'Solicitud de importación'
        CSV_IMPORT_APPROVED  = 'csv_import_approved',  'Importación aprobada'
        CSV_IMPORT_REJECTED  = 'csv_import_rejected',  'Importación rechazada'
        TRIAL_10_DAYS        = 'trial_10_days',        'Trial: 10 días restantes'
        TRIAL_5_DAYS         = 'trial_5_days',         'Trial: 5 días restantes'
        TRIAL_EXPIRED        = 'trial_expired',        'Trial expirado'
        PLAN_RECOMMENDED     = 'plan_recommended',     'Plan recomendado'
        WELCOME              = 'welcome',              'Bienvenido'

    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant     = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='notifications')
    recipient  = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    actor      = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='triggered_notifications')
    type       = models.CharField(max_length=50, choices=Type.choices)
    message    = models.TextField()
    read       = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    metadata   = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'notifications'
        ordering = ['-created_at']


def notify_admins(tenant, actor, ntype, message, metadata=None):
    admins = User.objects.filter(
        tenant=tenant, role='admin', is_active=True
    ).exclude(pk=actor.pk if actor else None)
    Notification.objects.bulk_create([
        Notification(
            tenant=tenant, recipient=admin, actor=actor,
            type=ntype, message=message, metadata=metadata or {},
        )
        for admin in admins
    ])
