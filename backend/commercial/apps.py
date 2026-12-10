from django.apps import AppConfig


class CommercialConfig(AppConfig):
    name = "commercial"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        from django.db.models.signals import post_delete, post_save, pre_save

        from billing.models import Payment
        from commercial.services import lifecycle
        from core.models import Tenant

        pre_save.connect(
            lifecycle.remember_tenant, sender=Tenant, dispatch_uid="commercial-tenant-pre"
        )
        post_save.connect(
            lifecycle.on_tenant_saved, sender=Tenant, dispatch_uid="commercial-tenant-saved"
        )
        post_delete.connect(
            lifecycle.on_tenant_deleted, sender=Tenant, dispatch_uid="commercial-tenant-erased"
        )
        pre_save.connect(
            lifecycle.remember_payment, sender=Payment, dispatch_uid="commercial-payment-pre"
        )
        post_save.connect(
            lifecycle.on_payment_saved, sender=Payment, dispatch_uid="commercial-payment-saved"
        )
