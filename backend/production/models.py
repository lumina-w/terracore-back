import re
import uuid

from django.conf import settings
from django.db import models, transaction

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility
from production.catalog import AGRICOLA, PECUARIA, type_prefix

# Old product types still accepted on write (an offline client may push a batch
# saved before the rename) and what they became. `queso`, `miel` and `lana` keep
# their name as the product.
LEGACY_TYPES = {
    "huevo": ("huevos", ""),
    "carne": ("carnes", ""),
    "queso": ("leche", "Queso"),
    "miel": ("apicolas", "Miel"),
    "lana": ("fibras", "Lana"),
    "cafe": ("cafe_cacao", ""),
    "cultivo": ("otro", ""),
}

# `?category_group=` names the two branches the way the front always has.
CATEGORY_GROUPS = {"ganaderia": PECUARIA, "cultivos": AGRICOLA}


class ProductionBatch(SyncFieldsMixin, models.Model):
    class ProductType(models.TextChoices):
        LECHE = "leche", "Leche"
        HUEVOS = "huevos", "Huevos"
        CARNES = "carnes", "Carnes"
        APICOLAS = "apicolas", "Productos apícolas"
        FIBRAS = "fibras", "Fibras animales"
        CEREALES = "cereales", "Cereales"
        LEGUMINOSAS = "leguminosas", "Leguminosas de grano"
        FRUTAS = "frutas", "Frutas"
        HORTALIZAS = "hortalizas", "Hortalizas"
        RAICES = "raices", "Raíces y tubérculos"
        CAFE_CACAO = "cafe_cacao", "Café y cacao"
        OLEAGINOSAS = "oleaginosas", "Oleaginosas"
        AZUCAREROS = "azucareros", "Cultivos azucareros"
        FORRAJES = "forrajes", "Forrajes"
        OTRO = "otro", "Otro"

    class Branch(models.TextChoices):
        PECUARIA = PECUARIA, "Pecuaria"
        AGRICOLA = AGRICOLA, "Agrícola"

    class Status(models.TextChoices):
        # Derived: `agotado` once nothing is left to sell or give out, `anulado` when
        # the batch was voided (`voided_at`). Never written by a client.
        DISPONIBLE = "disponible", "Disponible"
        AGOTADO = "agotado", "Agotado"
        ANULADO = "anulado", "Anulado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="production_batches")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="production_batches",
    )
    batch_code = models.CharField(max_length=30, blank=True)
    # Nombre del lote, lugar dentro de la sede y área en hectáreas (lotes de cultivo;
    # un lote ganadero puede dejarla vacía). Vacíos en los lotes anteriores.
    name = models.CharField(max_length=255, blank=True, default="")
    location = models.CharField(max_length=255, blank=True, default="")
    area_hectares = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DISPONIBLE)
    voided_at = models.DateField(null=True, blank=True)
    void_reason = models.CharField(max_length=255, blank=True, default="")
    date = models.DateField()
    branch = models.CharField(max_length=10, choices=Branch.choices, default=Branch.PECUARIA)
    product_type = models.CharField(max_length=20, choices=ProductType.choices)
    # El producto concreto dentro del tipo (tipo Leche, producto "Leche entera").
    product = models.CharField(max_length=255, blank=True, default="")
    crop = models.ForeignKey(
        "crops.Crop",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="production_batches",
        help_text=(
            "Ciclo de cultivo que originó el lote. Solo en la rama agrícola; "
            "los lotes pecuarios lo dejan vacío."
        ),
    )
    # The animals that produced a livestock batch. They keep the link after they
    # move, leave the herd or are deleted from the list.
    animals = models.ManyToManyField(
        "animals.Animal", blank=True, related_name="production_batches"
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=50)
    supplies_used = models.JSONField(default=list, blank=True)
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="production_batches",
    )
    hours_worked = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    sale_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Precio de venta por unidad (COP)",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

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

    def __str__(self):
        return self.batch_code

    def save(self, *args, **kwargs):
        if not self.batch_code:
            with transaction.atomic():
                self.batch_code = next_batch_code(self.tenant, self.product_type)
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)


_CODE_RE = re.compile(r"^([A-Z]{3})-(\d+)$")


def next_batch_code(tenant, product_type):
    """`HUE-001`: the type's prefix and the next free number among the tenant's
    batches with that prefix (deleted ones included, so a code is never reused).
    Codes of the old `LCH-2026-05-03-001` shape are left as they are."""
    prefix = type_prefix(product_type)
    codes = (
        ProductionBatch.objects.select_for_update()
        .filter(tenant=tenant, batch_code__startswith=f"{prefix}-")
        .values_list("batch_code", flat=True)
    )
    taken = [int(m.group(2)) for c in codes if (m := _CODE_RE.match(c))]
    return f"{prefix}-{(max(taken, default=0) + 1):03d}"


class BatchMovement(SyncFieldsMixin, models.Model):
    """What happened to part of a batch after it was produced, other than a sale
    (sales are `finance.Sale`). A `salida` takes quantity out; an `ajuste`
    corrects the recorded quantity up or down and keeps why."""

    class Kind(models.TextChoices):
        SALIDA = "salida", "Salida"
        AJUSTE = "ajuste", "Ajuste de existencias"

    class Reason(models.TextChoices):
        CONSUMO_INTERNO = "consumo_interno", "Consumo interno"
        PERDIDA = "perdida", "Pérdida o descarte"
        DONACION = "donacion", "Donación"
        OTRO = "otro", "Otro"
        CORRECCION = "correccion", "Corrección de existencias"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="batch_movements")
    batch = models.ForeignKey(ProductionBatch, on_delete=models.CASCADE, related_name="movements")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    reason = models.CharField(max_length=20, choices=Reason.choices)
    # The reason in the producer's words when `reason` is `otro`, and why an
    # adjustment was made.
    reason_detail = models.CharField(max_length=255, blank=True, default="")
    # Positive for a salida; signed for an ajuste (negative lowers the balance).
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    date = models.DateField()
    note = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="batch_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "production_batch_movements"
        ordering = ["-date", "-created_at"]
        indexes = [models.Index(fields=["batch", "-date"], name="batchmov_batch_date_idx")]

    def __str__(self):
        return f"{self.kind} {self.quantity} {self.batch_id}"
