import uuid
from django.db import models
from django.utils import timezone
from core.models import Tenant
from accounts.models import User


class Notification(models.Model):
    class Type(models.TextChoices):
        ANIMAL_CREATED      = 'animal_created',      'Animal creado'
        ANIMAL_UPDATED      = 'animal_updated',      'Animal actualizado'
        ANIMAL_DELETED      = 'animal_deleted',      'Animal eliminado'
        ANIMAL_ENFERMO      = 'animal_enfermo',      'Animal enfermo'
        SUPPLY_CREATED      = 'supply_created',      'Insumo creado'
        SUPPLY_UPDATED      = 'supply_updated',      'Insumo actualizado'
        SUPPLY_DELETED      = 'supply_deleted',      'Insumo eliminado'
        TOOL_CREATED        = 'tool_created',        'Herramienta creada'
        TOOL_UPDATED        = 'tool_updated',        'Herramienta actualizada'
        TOOL_DELETED        = 'tool_deleted',        'Herramienta eliminada'
        BATCH_CREATED       = 'batch_created',       'Lote creado'
        BATCH_UPDATED       = 'batch_updated',       'Lote actualizado'
        BATCH_DELETED       = 'batch_deleted',       'Lote eliminado'
        LOTE_SOBRECOSTO     = 'lote_sobrecosto',     'Lote con costo mayor al ingreso'
        VACCINE_CREATED     = 'vaccine_created',     'Vacunación registrada'
        VACCINE_UPDATED     = 'vaccine_updated',     'Vacunación actualizada'
        VACCINE_DELETED     = 'vaccine_deleted',     'Vacunación eliminada'
        DOSIS_COMPLETADA    = 'dosis_completada',    'Dosis completada'
        VACUNA_HOY          = 'vacuna_hoy',          'Vacuna programada para mañana'
        VACUNA_VENCIDA      = 'vacuna_vencida',      'Vacuna vencida sin aplicar'
        STOCK_LOW           = 'stock_low',           'Stock bajo'
        STOCK_CRITICO       = 'stock_critico',       'Stock crítico'
        CSV_EXPORT_COMPLETADO = 'csv_export_completado', 'Exportación CSV completada'
        CSV_IMPORT_REQUEST  = 'csv_import_request',  'Solicitud de importación'
        CSV_IMPORT_APPROVED  = 'csv_import_approved',  'Importación aprobada'
        CSV_IMPORT_REJECTED  = 'csv_import_rejected',  'Importación rechazada'
        TRIAL_10_DAYS        = 'trial_10_days',        'Trial: 10 días restantes'
        TRIAL_5_DAYS         = 'trial_5_days',         'Trial: 5 días restantes'
        TRIAL_EXPIRED        = 'trial_expired',        'Trial expirado'
        PLAN_RECOMMENDED     = 'plan_recommended',     'Plan recomendado'
        WELCOME                  = 'welcome',                  'Bienvenido'
        EXPORT_REQUEST_PENDING   = 'export_request_pending',   'Solicitud de exportación pendiente'
        EXPORT_REQUEST_APPROVED  = 'export_request_approved',  'Exportación aprobada'
        EXPORT_REQUEST_REJECTED  = 'export_request_rejected',  'Exportación rechazada'

    id            = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant        = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='notifications')
    recipient     = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    actor         = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='triggered_notifications')
    type          = models.CharField(max_length=50, choices=Type.choices)
    titulo        = models.CharField(max_length=255, blank=True, default='')
    message       = models.TextField()
    read          = models.BooleanField(default=False)
    leida_at      = models.DateTimeField(null=True, blank=True)
    referencia_id = models.UUIDField(null=True, blank=True)
    created_at    = models.DateTimeField(auto_now_add=True)
    metadata      = models.JSONField(default=dict, blank=True)

    class Meta:
        db_table = 'notifications'
        ordering = ['read', '-created_at']


def notify_admins(tenant, actor, ntype, message, metadata=None, titulo='', referencia_id=None):
    admins = User.objects.filter(
        tenant=tenant, role__in=['admin', 'operator'], is_active=True
    ).exclude(pk=actor.pk if actor else None)
    Notification.objects.bulk_create([
        Notification(
            tenant=tenant, recipient=admin, actor=actor,
            type=ntype, message=message, metadata=metadata or {},
            titulo=titulo, referencia_id=referencia_id,
        )
        for admin in admins
    ])
