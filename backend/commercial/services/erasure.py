"""Erasing a customer whose payments must outlive it (IPI-DATA-08, V-09).

`Payment.tenant` is PROTECT: revenue facts are kept, so a tenant that ever paid
cannot be deleted. Erasing it keeps only the tenant row, emptied of anything
personal, as the opaque id its payments point to. Everything else the tenant
owns (users, farm data, the stored card) is deleted, and Lúmina OS receives
`account.erased` exactly as for a tenant that had no payments and was deleted.
"""

from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone

from billing.models import LicenseCode, Payment
from commercial.services.outbox import record_erasure
from core.models import AuditEvent, Tenant

ERASED_NAME = "Cuenta eliminada"
# Kept: payments are revenue facts; licenses keep only which plan was redeemed;
# the audit trail is retained as a security record.
KEPT_MODELS = (Payment, LicenseCode, AuditEvent)


def _owned_querysets(tenant: Tenant):
    for relation in Tenant._meta.related_objects:
        if relation.related_model in KEPT_MODELS:
            continue
        if not (relation.one_to_many or relation.one_to_one):
            continue
        yield relation.related_model._base_manager.filter(**{relation.field.name: tenant})


def _delete_owned(tenant: Tenant) -> None:
    """Delete what the tenant owns. A model PROTECTed by another one the tenant also
    owns (a facility its workers point to) goes in a later pass, after them."""
    pending = list(_owned_querysets(tenant))
    while pending:
        deferred = []
        for queryset in pending:
            try:
                with transaction.atomic():
                    queryset.delete()
            except ProtectedError:
                deferred.append(queryset)
        if len(deferred) == len(pending):
            # Protected by something the tenant does not own: never guess, stop.
            pending[0].delete()
        pending = deferred


def erase_tenant(tenant: Tenant) -> None:
    """Delete the tenant, or pseudonymize it when it has payments."""
    if not tenant.payments.exists():
        tenant.delete()  # the post_delete signal records account.erased
        return
    if tenant.erased_at is not None:
        return
    now = timezone.now()
    with transaction.atomic():
        if tenant.billing_status != "cancelled":
            # A customer that is gone no longer pays: the replica must see it end.
            tenant.billing_status = "cancelled"
            tenant.save(update_fields=["billing_status"])
        _delete_owned(tenant)
        # update() and not save(): an erasure is not a subscription change.
        Tenant.objects.filter(pk=tenant.pk).update(
            name=ERASED_NAME,
            name_is_provisional=False,
            referral_code=None,
            active=False,
            erased_at=now,
            updated_at=now,
        )
        Payment.objects.filter(tenant=tenant).update(referral_code=None)
        record_erasure(tenant.pk, account_created_at=tenant.created_at, erased_at=now)
    tenant.refresh_from_db()
