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
