import uuid

from core.models import Tenant
from core.querysets import TenantManager
from django.db import models, transaction

TYPE_PREFIX = {
    "leche": "LCH",
    "carne": "CRN",
    "huevo": "HVO",
    "miel": "MIL",
    "lana": "LNA",
    "otro": "OTR",
}


class ProductionBatch(models.Model):
    class ProductType(models.TextChoices):
        LECHE = "leche", "Leche"
        CARNE = "carne", "Carne"
        HUEVO = "huevo", "Huevo"
        MIEL = "miel", "Miel"
        LANA = "lana", "Lana"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="production_batches"
    )
    batch_code = models.CharField(max_length=30, blank=True)
    date = models.DateField()
    product_type = models.CharField(max_length=20, choices=ProductType.choices)
    quantity = models.DecimalField(max_digits=10, decimal_places=2)
    unit = models.CharField(max_length=50)
    supplies_used = models.JSONField(default=list, blank=True)
    responsible = models.CharField(max_length=255, blank=True)
    hours_worked = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True
    )

    objects = TenantManager()

    class Meta:
        db_table = "production_batches"
        unique_together = [("tenant", "batch_code")]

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
