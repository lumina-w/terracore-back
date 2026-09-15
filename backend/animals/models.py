import uuid

from django.db import models

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


class Animal(SyncFieldsMixin, models.Model):
    class Type(models.TextChoices):
        BOVINO = "bovino", "Bovino"
        PORCINO = "porcino", "Porcino"
        OVINO = "ovino", "Ovino"
        CAPRINO = "caprino", "Caprino"
        EQUINO = "equino", "Equino"
        AVICOLA = "avicola", "Aves"
        OTRO = "otro", "Otro"

    class HealthStatus(models.TextChoices):
        SANO = "sano", "Saludable"
        ENFERMO = "enfermo", "Enfermo"
        EN_TRATAMIENTO = "en_tratamiento", "En tratamiento"
        CUARENTENA = "cuarentena", "Cuarentena"
        FALLECIDO = "fallecido", "Fallecido"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="animals")
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices)
    breed = models.CharField(max_length=100)
    birth_date = models.DateField()
    weight_kg = models.DecimalField(max_digits=7, decimal_places=2)
    health_status = models.CharField(
        max_length=20, choices=HealthStatus.choices, default=HealthStatus.SANO
    )
    location = models.CharField(max_length=255, blank=False, null=False)
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="animals",
    )
    purchase_price = models.DecimalField(
        max_digits=12, decimal_places=2, help_text="Precio de adquisición del animal (COP)"
    )
    # null=True alongside default="" is a real anti-pattern, but changing it means a
    # migration plus a decision on existing NULL rows — out of scope for a lint cleanup.
    note = models.TextField(  # noqa: DJ001
        blank=True, null=True, default="", help_text="Observaciones del animal"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "animals"
        unique_together = [("tenant", "code")]
        ordering = ["-created_at"]
        indexes = [
            # Every queryset filters by tenant first, so a bare created_at
            # index would be too unselective to help the default ordering.
            models.Index(fields=["tenant", "-created_at"], name="animal_tenant_created_idx"),
        ]

    def __str__(self):
        return f"{self.code} — {self.name}"

    def save(self, *args, **kwargs):
        if self.type:
            self.type = self.type.lower()
        super().save(*args, **kwargs)
