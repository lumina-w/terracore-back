import uuid

from core.models import Tenant
from core.querysets import TenantManager
from django.db import models


class Supply(models.Model):
    class Category(models.TextChoices):
        ALIMENTO = "alimento", "Alimento"
        MEDICAMENTO = "medicamento", "Medicamento"
        VACUNA = "vacuna", "Vacuna"
        FERTILIZANTE = "fertilizante", "Fertilizante"
        PESTICIDA = "pesticida", "Pesticida"
        COMBUSTIBLE = "combustible", "Combustible"
        FORRAJE = "forraje", "Forraje"
        SEMILLAS = "semillas", "Semillas"
        LIMPIEZA = "limpieza", "Limpieza"
        SUPLEMENTOS = "suplementos", "Suplementos"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="supplies"
    )
    code = models.CharField(max_length=50, blank=True, default='')
    name = models.CharField(max_length=255)
    category = models.CharField(max_length=20, choices=Category.choices)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    min_quantity = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    unit = models.CharField(max_length=50)
    supplier = models.CharField(max_length=255, blank=True)
    last_purchase = models.DateField(null=True, blank=True)
    unit_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Costo por unidad (COP)'
    )
    nota = models.TextField(blank=True, default='')

    objects = TenantManager()

    class Meta:
        db_table = "supplies"

    @property
    def is_low_stock(self):
        return self.quantity < self.min_quantity

    def __str__(self):
        return self.name


class Tool(models.Model):
    class Condition(models.TextChoices):
        BUENO             = "bueno",             "Bueno"
        REGULAR           = "regular",           "Regular"
        EN_MANTENIMIENTO  = "en_mantenimiento",  "En mantenimiento"
        FUERA_DE_SERVICIO = "fuera_de_servicio", "Fuera de servicio"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="tools")
    code = models.CharField(max_length=50, blank=True, default='')
    name = models.CharField(max_length=255)
    condition = models.CharField(
        max_length=20, choices=Condition.choices, default=Condition.BUENO
    )
    last_maintenance = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    purchase_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Costo de adquisición (COP)'
    )
    maintenance_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Costo de último mantenimiento (COP)'
    )

    objects = TenantManager()

    class Meta:
        db_table = "tools"

    def __str__(self):
        return self.name
