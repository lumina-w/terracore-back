import secrets
import uuid

from django.db import models

from core.models import Tenant


class LicenseCode(models.Model):
    # Un código de licencia se canjea escribiendo su plan directo en
    # `Tenant.plan` (ver `ActivateLicenseView`), así que comparte el mismo
    # value set en vez de declarar un enum propio que podría divergir.
    Plan = Tenant.Plan

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=32, unique=True)
    plan = models.CharField(max_length=20, choices=Plan.choices)
    is_used = models.BooleanField(default=False)
    used_by = models.ForeignKey(
        Tenant, null=True, blank=True, on_delete=models.SET_NULL, related_name="licenses"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "license_codes"

    def __str__(self):
        return f'{self.code} · {self.plan} · {"usado" if self.is_used else "disponible"}'

    @classmethod
    # Self-reference: LicenseCode isn't bound yet while its own class body
    # runs, so the return type must stay quoted (no `from __future__ import
    # annotations` in this project) or this raises NameError at import time.
    def generate(cls, plan: str) -> "LicenseCode":  # noqa: UP037
        code = secrets.token_urlsafe(18).upper()[:24]
        return cls.objects.create(code=code, plan=plan)


class PaymentMethod(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(Tenant, on_delete=models.CASCADE, related_name="payment_method")
    wompi_token = models.CharField(max_length=100)
    last_four = models.CharField(max_length=4)
    card_brand = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payment_methods"

    def __str__(self):
        return f"{self.card_brand} *{self.last_four} — {self.tenant}"


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        APPROVED = "approved", "Aprobado"
        DECLINED = "declined", "Declinado"
        ERROR = "error", "Error"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="payments")
    amount_in_cents = models.IntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    # null=True vs. an empty-string default is a schema/data decision, not a lint
    # fix — changing it needs a migration and a call on existing NULL rows.
    wompi_transaction_id = models.CharField(max_length=100, null=True, blank=True)  # noqa: DJ001
    wompi_reference = models.CharField(max_length=100, unique=True)
    period_start = models.DateField()
    period_end = models.DateField()
    # Copia del `referral_code` del tenant al crearse el cobro: la comisión del
    # vendedor queda trazable aunque el tenant cambie de código después.
    referral_code = models.CharField(  # noqa: DJ001
        max_length=50,
        null=True,
        blank=True,
        db_index=True,
        help_text="Código de referido del tenant al momento del cobro",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "payments"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.tenant} · {self.status} · {self.amount_in_cents} COP"
