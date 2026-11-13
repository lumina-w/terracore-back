import uuid

from django.db import models

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


class Crop(SyncFieldsMixin, models.Model):
    class Type(models.TextChoices):
        # Categories, not species: the crop itself goes in `name`. The front derives
        # the code prefix from the category (CER, LEG, HOR, ...).
        CEREALES = "cereales", "Cereales"
        LEGUMINOSAS = "leguminosas", "Leguminosas de grano"
        HORTALIZAS = "hortalizas", "Hortalizas"
        FRUTALES = "frutales", "Frutales"
        RAICES = "raices", "Raíces y tubérculos"
        OLEAGINOSAS = "oleaginosas", "Oleaginosas"
        BEBIDAS = "bebidas", "Cultivos para bebidas"
        AZUCAREROS = "azucareros", "Cultivos azucareros"
        FORRAJEROS = "forrajeros", "Forrajeros"
        FIBRA = "fibra", "Cultivos para fibra"
        AROMATICAS = "aromaticas", "Aromáticas y medicinales"
        ORNAMENTALES = "ornamentales", "Ornamentales"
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
    # Required on create (serializer); blank in the database for crops created
    # before the categories, which the data migration fills from the old type.
    name = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Nombre del cultivo, en texto libre (ej: Plátano, Maíz amarillo)",
    )
    location = models.CharField(
        max_length=100,
        blank=True,
        default="",
        help_text="Ubicación del cultivo, en texto libre (ej: Lote 3)",
    )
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
    # Costos del cultivo (COP). Obligatorios al crear (serializer; el 0 es "sin
    # costo"); nullable en la base porque los cultivos anteriores no los tienen.
    # Cuentan como gasto "Cultivos" en el mes de `planting_date`.
    planting_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo de siembra: semilla y preparación del terreno (COP)",
    )
    maintenance_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo del ciclo o mantenimiento del cultivo (COP)",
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
        label = self.name or self.get_type_display()
        return f"{self.code}: {label}"

    def save(self, *args, **kwargs):
        if self.type:
            self.type = self.type.lower()
        super().save(*args, **kwargs)
