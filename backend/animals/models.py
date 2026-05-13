import uuid

from core.models import SyncFieldsMixin, Tenant
from core.querysets import TenantManager
from django.db import models


class Animal(SyncFieldsMixin, models.Model):
    class Type(models.TextChoices):
        BOVINO = "bovino", "Bovino"
        PORCINO = "porcino", "Porcino"
        OVINO = "ovino", "Ovino"
        CAPRINO = "caprino", "Caprino"
        EQUINO = "equino", "Equino"
        AVICOLA = "avicola", "Avícola"
        OTRO = "otro", "Otro"

    class HealthStatus(models.TextChoices):
        SANO = "sano", "Sano"
        ENFERMO = "enfermo", "Enfermo"
        EN_TRATAMIENTO = "en_tratamiento", "En tratamiento"
        CUARENTENA = "cuarentena", "Cuarentena"
        FALLECIDO = "fallecido", "Fallecido"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="animals")
    code = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=Type.choices)
    breed = models.CharField(max_length=100, blank=True)
    birth_date = models.DateField(null=True, blank=True)
    weight_kg = models.DecimalField(
        max_digits=7, decimal_places=2, null=True, blank=True
    )
    health_status = models.CharField(
        max_length=20, choices=HealthStatus.choices, default=HealthStatus.SANO
    )
    location = models.CharField(max_length=255, blank=True)
    purchase_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Precio de adquisición del animal (COP)'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "animals"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "code"],
                condition=models.Q(deleted_at__isnull=True),
                name="uniq_animal_tenant_code_alive",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.type:
            self.type = self.type.lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.code} — {self.name}"
