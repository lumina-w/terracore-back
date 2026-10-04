import uuid

from django.db import models

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


class Crop(SyncFieldsMixin, models.Model):
    class Type(models.TextChoices):
        PLATANO = "platano", "Plátano"
        CACAO = "cacao", "Cacao"
        MAIZ = "maiz", "Maíz"
        CAFE = "cafe", "Café"
        HORTALIZAS = "hortalizas", "Hortalizas"
        OTRO = "otro", "Otro"

    class Status(models.TextChoices):
        ACTIVO = "activo", "Activo"
        COSECHADO = "cosechado", "Cosechado"
        PERDIDO = "perdido", "Perdido"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="crops")
    code = models.CharField(max_length=50)
    type = models.CharField(max_length=20, choices=Type.choices)
    variety = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Variedad sembrada, en texto libre (ej: Hartón, CCN-51)",
    )
    area_hectares = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="Superficie sembrada en hectáreas"
    )
    planting_date = models.DateField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVO)
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="crops",
    )
    note = models.TextField(blank=True, default="", help_text="Observaciones del cultivo")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "crops"
        unique_together = [("tenant", "code")]
        ordering = ["-created_at"]
        indexes = [
            # Mismo criterio que Animal: todo queryset filtra por tenant antes de
            # ordenar, así que el índice útil es el compuesto, no created_at solo.
            models.Index(fields=["tenant", "-created_at"], name="crop_tenant_created_idx"),
        ]

    def __str__(self):
        return f"{self.code} — {self.get_type_display()}"

    def save(self, *args, **kwargs):
        if self.type:
            self.type = self.type.lower()
        super().save(*args, **kwargs)
