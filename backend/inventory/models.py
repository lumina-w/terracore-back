import uuid

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility


class Supply(SyncFieldsMixin, models.Model):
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
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="supplies")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="supplies",
    )
    code = models.CharField(max_length=50, blank=True, default="")
    name = models.CharField(max_length=255)
    category = models.CharField(max_length=20, choices=Category.choices)
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    min_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    unit = models.CharField(max_length=50)
    supplier = models.CharField(max_length=255, blank=True)
    # Lugar dentro de la sede (bodega, estante). Obligatorio al crear (serializer).
    location = models.CharField(max_length=255, blank=True, default="")
    last_purchase = models.DateField(null=True, blank=True)
    unit_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True, help_text="Costo por unidad (COP)"
    )
    nota = models.TextField(blank=True, default="")
    # Presentation equivalence: how much of `content_unit` one `unit` holds
    # (1 caja = 200 ml). A vaccine or medication bought in boxes and applied in ml
    # needs it so the dose can be discounted in the stock's own unit
    # (`inventory.units.dose_to_stock`). Empty when the stock is kept in the
    # dose's unit.
    content_per_unit = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Contenido de cada unidad del stock, en content_unit (1 caja = 200 ml)",
    )
    content_unit = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "supplies"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                "facility",
                condition=models.Q(deleted_at__isnull=True),
                name="supply_facility_name_live_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    # Stock bajo: `quantity < min_quantity`, estricto. Un insumo justo en su
    # mínimo no está bajo. Es el criterio de `is_low_stock`, de los filtros del
    # listado (`?low_stock=true`, `?status=`), del conteo del dashboard, de la
    # alerta diaria `stock_critico` y del front (`isLowStock` en
    # `src/features/insumos/stock.ts`). `low_stock_q()` y `is_low_stock` son la
    # misma regla, una para un queryset y otra para una fila ya cargada:
    # cámbialas juntas.
    @staticmethod
    def low_stock_q():
        return Q(quantity__lt=F("min_quantity"))

    @property
    def is_low_stock(self):
        return self.quantity < self.min_quantity


class StockMovement(models.Model):
    class Tipo(models.TextChoices):
        ENTRADA = "entrada", "Entrada"
        SALIDA = "salida", "Salida"

    class StockReason(models.TextChoices):
        INVENTARIO_INICIAL = "Inventario inicial"
        AJUSTE_MANUAL = "Ajuste manual"
        VACUNA_REGISTRADA = "Vacuna registrada"
        PRODUCCION_REGISTRADA = "Producción registrada"
        VENTA = "Venta"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="stock_movements")
    supply = models.ForeignKey(Supply, on_delete=models.CASCADE, related_name="movements")
    user = models.ForeignKey("accounts.User", on_delete=models.SET_NULL, null=True, blank=True)
    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    cantidad = models.DecimalField(max_digits=12, decimal_places=3)
    cantidad_anterior = models.DecimalField(max_digits=12, decimal_places=3)
    cantidad_nueva = models.DecimalField(max_digits=12, decimal_places=3)
    reason = models.CharField(max_length=30, choices=StockReason.choices, blank=True, default="")
    nota = models.TextField(blank=True, default="")
    # Costo por unidad pagado en este movimiento (COP), solo en los que mueven
    # dinero: una entrada de stock (inventario inicial, reposición) guarda el
    # `unit_cost` del insumo en ese momento, y la inversión de una entrada con
    # costo guarda el mismo valor en la salida. `null` en el resto (consumo por
    # lote o vacuna, ajustes de conteo, movimientos anteriores): no son un gasto.
    # Es la fuente del gasto en insumos de Semilla (`finance.services`).
    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo por unidad pagado en este movimiento; solo si es un gasto (COP)",
    )
    # Cost per unit charged to what consumed the supply (a production batch), frozen
    # when the consumption is recorded: a later price change does not move it.
    # Unlike `unit_cost` it is not an expense of its own.
    applied_unit_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    sale_date = models.DateField(null=True, blank=True)
    sale_unit_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    sale_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    sale_customer = models.CharField(max_length=255, blank=True, default="")
    # The batch that consumed (or returned) the stock, when there is one.
    batch = models.ForeignKey(
        "production.ProductionBatch",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "stock_movements"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "-created_at"], name="stockmov_tenant_created_idx"),
            # The per-supply movement history endpoint filters on both.
            models.Index(fields=["supply", "-created_at"], name="stockmov_supply_created_idx"),
        ]

    def __str__(self):
        return f"{self.tipo} {self.cantidad} — {self.supply.name}"


class Tool(SyncFieldsMixin, models.Model):
    class ExitReason(models.TextChoices):
        VENTA = "venta", "Venta"
        BAJA = "baja", "Baja"
        OTRO = "otro", "Otro"

    class Condition(models.TextChoices):
        BUENO = "bueno", "Bueno"
        REGULAR = "regular", "Regular"
        EN_MANTENIMIENTO = "en_mantenimiento", "En mantenimiento"
        FUERA_DE_SERVICIO = "fuera_de_servicio", "Fuera de servicio"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="tools")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tools",
    )
    code = models.CharField(max_length=50, blank=True, default="")
    name = models.CharField(max_length=255)
    condition = models.CharField(max_length=20, choices=Condition.choices, default=Condition.BUENO)
    last_maintenance = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)
    purchase_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo de adquisición (COP)",
    )
    maintenance_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Costo de último mantenimiento (COP)",
    )
    exit_reason = models.CharField(  # noqa: DJ001
        max_length=20, choices=ExitReason.choices, null=True, blank=True
    )
    exited_at = models.DateField(null=True, blank=True)
    sale_value = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    exit_note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "tools"
        ordering = ["name"]
        constraints = [
            # Like Animal: a deleted tool frees its code, and a tool with no code
            # (the field is optional) never collides.
            models.UniqueConstraint(
                fields=["tenant", "code"],
                condition=models.Q(deleted_at__isnull=True) & ~models.Q(code=""),
                name="tool_tenant_code_live_uniq",
            ),
        ]

    def __str__(self):
        return self.name


class ToolMaintenance(SyncFieldsMixin, models.Model):
    """One maintenance of a tool: its date and cost (Profesional and above).

    Every maintenance stays, so the tool expense of Finanzas counts each one in
    the period it happened. `Tool.last_maintenance` and `Tool.maintenance_cost`
    remain as the summary of the latest live one (`refresh_tool_summary`).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="tool_maintenances")
    tool = models.ForeignKey(Tool, on_delete=models.CASCADE, related_name="maintenances")
    date = models.DateField()
    cost = models.DecimalField(max_digits=12, decimal_places=2, help_text="Costo (COP)")
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "tool_maintenances"
        ordering = ["-date", "-created_at"]
        indexes = [models.Index(fields=["tenant", "date"], name="tool_maint_tenant_date_idx")]

    def __str__(self):
        return f"{self.tool_id} {self.date}"
