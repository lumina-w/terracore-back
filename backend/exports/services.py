"""Export flow rules that do not belong in the views."""

from django.utils import timezone

from accounts.models import User
from core.models import Tenant
from exports.models import ExportRequest


def needs_approval(tenant, user) -> bool:
    """Whether this user's export waits for an administrator.

    An administrator of Profesional or Enterprise exports without asking anyone
    (owner decision, 2026-11-17). Every other role keeps the request and approval
    flow, and the plan gate (Semilla does not export) stays in the views.
    """
    return not (
        tenant.plan in (Tenant.Plan.PROFESIONAL, Tenant.Plan.ENTERPRISE)
        and user.role == User.Role.ADMIN
    )


def _trial_expired(tenant) -> bool:
    return (
        tenant.billing_status == "trial"
        and tenant.trial_ends_at is not None
        and timezone.now() > tenant.trial_ends_at
    )


def self_approved_export(tenant, user, module, row_count=0):
    """An approved request for an export that needs no approval, or None.

    The row is still written, already approved, so the export keeps the same
    record (who, which module, when) and the same consume step as any other.
    An expired trial does not get one: it keeps no export flow at all
    (`TrialExpiredMiddleware`, docs/API.md "Exportar en solo lectura").
    """
    if needs_approval(tenant, user) or _trial_expired(tenant):
        return None
    return ExportRequest.objects.create(
        tenant=tenant,
        requested_by=user,
        module=module,
        row_count=row_count,
        status=ExportRequest.Status.APPROVED,
        approved_at=timezone.now(),
    )
