import uuid
import secrets
from django.db import models
from django.utils import timezone
from core.models import Tenant
from accounts.models import User


class LicenseCode(models.Model):
    class Plan(models.TextChoices):
        SEMILLA      = 'semilla',      'Semilla'
        PROFESIONAL  = 'profesional',  'Profesional'
        ENTERPRISE   = 'enterprise',   'Enterprise'

    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code       = models.CharField(max_length=32, unique=True)
    plan       = models.CharField(max_length=20, choices=Plan.choices)
    is_used    = models.BooleanField(default=False)
    used_by    = models.ForeignKey(
                     Tenant, null=True, blank=True,
                     on_delete=models.SET_NULL, related_name='licenses'
                 )
    created_at = models.DateTimeField(auto_now_add=True)
    used_at    = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'license_codes'

    @classmethod
    def generate(cls, plan: str) -> 'LicenseCode':
        code = secrets.token_urlsafe(18).upper()[:24]
        return cls.objects.create(code=code, plan=plan)

    def __str__(self):
        return f'{self.code} · {self.plan} · {"usado" if self.is_used else "disponible"}'


class PaymentMethod(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        Tenant, on_delete=models.CASCADE, related_name='payment_method'
    )
    wompi_token = models.CharField(max_length=100)
    last_four = models.CharField(max_length=4)
    card_brand = models.CharField(max_length=20)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'payment_methods'

    def __str__(self):
        return f'{self.card_brand} *{self.last_four} — {self.tenant}'


class Payment(models.Model):
    class Status(models.TextChoices):
        PENDING  = 'pending',  'Pendiente'
        APPROVED = 'approved', 'Aprobado'
        DECLINED = 'declined', 'Declinado'
        ERROR    = 'error',    'Error'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name='payments'
    )
    amount_in_cents = models.IntegerField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    wompi_transaction_id = models.CharField(max_length=100, null=True, blank=True)
    wompi_reference = models.CharField(max_length=100, unique=True)
    period_start = models.DateField()
    period_end = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'payments'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.tenant} · {self.status} · {self.amount_in_cents} COP'
