import uuid

from django.db import models


class Tenant(models.Model):
    class Plan(models.TextChoices):
        SEMILLA = "semilla", "Semilla"
        PROFESIONAL = "profesional", "Profesional"
        ENTERPRISE = "enterprise", "Enterprise"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    nit = models.CharField(max_length=50, null=True, blank=True, unique=True, default=None)
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.SEMILLA)
    active = models.BooleanField(default=True)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "tenants"

    def __str__(self):
        return self.name
