import uuid
from datetime import timedelta

from animals.models import Animal
from core.models import SyncFieldsMixin, Tenant
from core.querysets import TenantManager
from django.db import models
from django.utils import timezone


class VaccineRecord(SyncFieldsMixin, models.Model):
    class Result(models.TextChoices):
        EXITOSO = "exitoso", "Exitoso"
        REACCION = "reaccion", "Reacción adversa"
        PENDIENTE = "pendiente", "Pendiente"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="vaccine_records"
    )
    animal = models.ForeignKey(
        Animal, on_delete=models.CASCADE, related_name="vaccine_records"
    )
    vaccine_name = models.CharField(max_length=255)
    applied_at = models.DateField()
    expires_at = models.DateField()
    responsible = models.CharField(max_length=255, blank=True)
    code = models.CharField(max_length=20, blank=True, default='')
    dose = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=20, blank=True)
    treatment_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Costo de la vacunación o tratamiento (COP)'
    )
    result = models.CharField(
        max_length=20, choices=Result.choices, default=Result.PENDIENTE
    )

    objects = TenantManager()

    class Meta:
        db_table = "vaccine_records"
        ordering = ["-applied_at"]

    @property
    def is_expired(self):
        return self.expires_at < timezone.localdate()

    @property
    def is_due_soon(self):
        today = timezone.localdate()
        return today <= self.expires_at <= today + timedelta(days=30)

    def __str__(self):
        return f"{self.vaccine_name} — {self.animal}"
