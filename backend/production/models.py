import uuid

from django.conf import settings
from django.db import models, transaction

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility

TYPE_PREFIX = {
    "leche":      "LCH",
    "huevo":      "HVO",
    "cultivo":    "CTL",
    "carne":      "CRN",
    "queso":      "QSO",
    "miel":       "MIL",
    "lana":       "LNA",
    "frutas":     "FRU",
    "hortalizas": "HRT",
    "cafe":       "CFE",
    "otro":       "OTR",
}

# A qué mitad del negocio pertenece cada tipo de producto. "otro" cae en las
# dos a propósito: es el cajón de sastre y esconderlo de un lado dejaría lotes
# fuera de todo listado filtrado.
CATEGORY_GROUPS = {
    "ganaderia": ["leche", "huevo", "carne", "queso", "miel", "lana", "otro"],
    "cultivos":  ["cultivo", "frutas", "hortalizas", "cafe", "otro"],
}


class ProductionBatch(SyncFieldsMixin, models.Model):
    class ProductType(models.TextChoices):
        LECHE      = "leche",      "Leche"
        HUEVO      = "huevo",      "Huevo"
        CULTIVO    = "cultivo",    "Cultivo"
        CARNE      = "carne",      "Carne"
        QUESO      = "queso",      "Queso"
        MIEL       = "miel",       "Miel"
        LANA       = "lana",       "Lana"
        FRUTAS     = "frutas",     "Frutas"
        HORTALIZAS = "hortalizas", "Hortalizas"
        CAFE       = "cafe",       "Café"
        OTRO       = "otro",       "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="production_batches"
    )
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="production_batches",
    )
    batch_code = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    product_type = models.CharField(max_length=20, choices=ProductType.choices)
    crop = models.ForeignKey(
        'crops.Crop',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='production_batches',
        help_text=(
            'Cultivo que originó el lote. Solo aplica a los tipos de la familia '
            'de cultivos; los lotes ganaderos lo dejan vacío.'
        ),
    )
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=50)
    supplies_used = models.JSONField(default=list, blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='production_batches',
    )
    hours_worked = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True
    )
    cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True
    )
    sale_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Precio de venta por unidad (COP)'
    )
    notes = models.TextField(blank=True)

    objects = TenantManager()

    class Meta:
        db_table = "production_batches"
        unique_together = [("tenant", "batch_code")]
        ordering = ["-date"]
        indexes = [
            # Backs both the default ordering and the date__gte/date__lte
            # range filters in production/services.py.
            models.Index(fields=["tenant", "-date"], name="batch_tenant_date_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.batch_code:
            with transaction.atomic():
                prefix = TYPE_PREFIX.get(self.product_type, "OTR")
                date_str = self.date.strftime("%Y-%m-%d")
                base = f"{prefix}-{date_str}"
                seq = (
                    ProductionBatch.objects.select_for_update()
                    .filter(tenant=self.tenant, batch_code__startswith=base)
                    .count()
                    + 1
                )
                self.batch_code = f"{base}-{seq:03d}"
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)

    def __str__(self):
        return self.batch_code
