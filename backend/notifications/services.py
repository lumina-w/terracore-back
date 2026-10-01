from datetime import timedelta

from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from accounts.models import User
from core.permissions import IsProfessionalOrEnterprise
from health.models import DosisVacunacion
from inventory.models import Supply

from .models import Notification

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


def _notify_tenant_admins(tenant, ntype, message, titulo="", metadata=None, referencia_id=None):
    admins = User.objects.filter(tenant=tenant, role__in=["admin", "operator"], is_active=True)
    Notification.objects.bulk_create(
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
        )


def _notificar_stock_critico():
    """08:00 — insumos con quantity < min_quantity → stock_critico."""
    hoy = timezone.localdate()
    suministros_qs = Supply.objects.filter(quantity__lt=F("min_quantity")).select_related("tenant")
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
