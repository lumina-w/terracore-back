import uuid
from django.db import models
from .querysets import TenantManager


class Tenant(models.Model):
    class Plan(models.TextChoices):
        SEMILLA = 'semilla', 'Semilla'
        PROFESIONAL = 'profesional', 'Profesional'
        ENTERPRISE = 'enterprise', 'Enterprise'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.SEMILLA)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = 'tenants'

    def __str__(self):
        return self.name
