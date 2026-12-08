import uuid

from django.conf import settings
from django.db import models

from animals.models import Animal
from core.mixins import SyncFieldsMixin
from core.models import Tenant
from core.querysets import TenantManager
from facilities.models import Facility
from inventory.models import Supply
from production.models import ProductionBatch


class FinancialStatement(models.Model):
    """
    P&L por período (snapshot derivado). No usa SyncFieldsMixin: se regenera
    desde los datos operativos, no se sincroniza offline ni se edita a mano.
    El nivel de detalle poblado depende de `plan_level`.

    `facility` dice de quién es la fila: `null` es el consolidado de la empresa
    (todas las filas anteriores a la columna lo son) y una sede, el P&L de esa
    sede sola. Son dos historiales que no se mezclan: cada uno tiene su propia
    unicidad por período (ver `Meta.constraints`).
    """

    class PeriodType(models.TextChoices):
        MENSUAL = "mensual", "Mensual"
        TRIMESTRAL = "trimestral", "Trimestral"
        ANUAL = "anual", "Anual"
        PERSONALIZADO = "personalizado", "Personalizado"

    class PlanLevel(models.TextChoices):
        SEMILLA = "semilla", "Semilla"
        PROFESIONAL = "profesional", "Profesional"
        ENTERPRISE = "enterprise", "Enterprise"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        Tenant, on_delete=models.CASCADE, related_name="financial_statements"
    )
    # PROTECT, como el resto de modelos que apuntan a una sede: una sede se
    # elimina con borrado suave, que no lo dispara y conserva su histórico.
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="financial_statements",
    )
    period_start = models.DateField()
    period_end = models.DateField()
    period_type = models.CharField(
        max_length=20, choices=PeriodType.choices, default=PeriodType.MENSUAL
    )
    plan_level = models.CharField(max_length=20, choices=PlanLevel.choices)

    # ── Bloque Semilla (P&L básico + patrimonio) ──
    revenue_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    revenue_by_product = models.JSONField(default=dict, blank=True)
    health_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    expenses_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    net_profit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    inventory_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tools_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    livestock_value = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    estimated_equity = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # Gastos e ingresos de los módulos operativos que ya cuentan en Semilla.
    # `animal_sales` está incluido en `revenue_total`; los otros dos, en `expenses_total`.
    animal_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    crop_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    animal_sales = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # ── Desglose Profesional ──
    # `supply_expenses`: supplies consumed outside a batch or a health event, at
    # their unit cost (buying them is a payment, not an expense).
    # `production_costs`: cost of sales, the batch cost of the units sold.
    supply_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    production_costs = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tool_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # Personnel (salaries, day wages, contractors) and every other expense not
    # linked to a batch, both in `expenses_total`. The cash movement and the
    # balances still owed are separate figures, never part of the result.
    personnel_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    other_expenses = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cash_in = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cash_out = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    receivable = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    payable = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    # ── Detalle Enterprise ──
    fixed_costs = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    variable_costs = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    loss_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cost_structure = models.JSONField(default=dict, blank=True)

    is_closed = models.BooleanField(default=False)
    generated_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TenantManager()

    class Meta:
        db_table = "financial_statements"
        ordering = ["-period_start"]
        constraints = [
            # Dos índices únicos parciales en vez de uno: en un índice único los
            # NULL son distintos entre sí, así que uno solo sobre
            # (tenant, facility, período) dejaría repetir el consolidado.
            models.UniqueConstraint(
                fields=["tenant", "period_start", "period_end", "period_type"],
                condition=models.Q(facility__isnull=True),
                name="statement_consolidated_period_uniq",
            ),
            models.UniqueConstraint(
                fields=["tenant", "facility", "period_start", "period_end", "period_type"],
                condition=models.Q(facility__isnull=False),
                name="statement_facility_period_uniq",
            ),
        ]

    def __str__(self):
        return f"P&L {self.period_start}–{self.period_end} ({self.plan_level})"


class LoteCost(models.Model):
    """
    Costo agregado y margen por lote de producción (snapshot derivado, 1:1 con
    ProductionBatch). El ranking de rentabilidad es el queryset ordenado por
    `margin_pct`, no un campo. `labor_cost` queda en 0 (sin tarifa por hora
    definida); es editable a futuro pero sin cálculo automático en este bloque.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="lote_costs")
    batch = models.OneToOneField(
        ProductionBatch, on_delete=models.CASCADE, related_name="cost_detail"
    )
    supplies_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    labor_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    health_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    other_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    revenue = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    margin = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    margin_pct = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    is_over_budget = models.BooleanField(default=False)
    computed_at = models.DateTimeField(auto_now=True)

    objects = TenantManager()

    class Meta:
        db_table = "lote_costs"
        ordering = ["-margin_pct"]

    def __str__(self):
        return f"Costo lote {self.batch.batch_code}"


class LossRecord(SyncFieldsMixin, models.Model):
    """Registro de pérdidas (Profesional+): CRUD del usuario, con soft-delete."""

    class Cause(models.TextChoices):
        ENFERMEDAD = "enfermedad", "Enfermedad"
        MORTALIDAD = "mortalidad", "Mortalidad"
        DESPERDICIO = "desperdicio", "Desperdicio"
        ROBO = "robo", "Robo"
        CLIMA = "clima", "Clima"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="loss_records")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="loss_records",
    )
    cause = models.CharField(max_length=20, choices=Cause.choices)
    description = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    estimated_value = models.DecimalField(max_digits=14, decimal_places=2)
    occurred_at = models.DateField()
    animal = models.ForeignKey(
        Animal,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loss_records",
    )
    batch = models.ForeignKey(
        ProductionBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loss_records",
    )
    supply = models.ForeignKey(
        Supply,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loss_records",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="loss_records",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "loss_records"
        ordering = ["-occurred_at"]

    def __str__(self):
        return f"Pérdida {self.cause} ({self.estimated_value})"


class Supplier(SyncFieldsMixin, models.Model):
    """Proveedor (Profesional): CRUD del usuario, con soft-delete."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="suppliers")
    name = models.CharField(max_length=255)
    nit = models.CharField(max_length=50, blank=True, default="")
    contact_name = models.CharField(max_length=255, blank=True, default="")
    phone = models.CharField(max_length=50, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    address = models.CharField(max_length=255, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "suppliers"
        ordering = ["name"]
        constraints = [
            # Solo los proveedores vigentes reservan su nombre: el de uno borrado
            # (borrado suave, `deleted_at`) se puede volver a usar.
            models.UniqueConstraint(
                fields=["tenant", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="supplier_tenant_name_live_uniq",
            ),
        ]

    def __str__(self):
        return self.name


class Purchase(SyncFieldsMixin, models.Model):
    """Compra a proveedor. Al recibirse, cada línea con insumo deja su entrada de
    stock; lo pagado vive en `Payment` y el resto queda por pagar."""

    class Status(models.TextChoices):
        PENDIENTE = "pendiente", "Pendiente"
        RECIBIDA = "recibida", "Recibida"
        PAGADA = "pagada", "Pagada"
        CANCELADA = "cancelada", "Cancelada"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="purchases")
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="purchases")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="purchases",
    )
    date = models.DateField()
    invoice_number = models.CharField(max_length=100, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDIENTE)
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchases",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "purchases"
        ordering = ["-date"]

    def __str__(self):
        return f"Compra {self.invoice_number or self.id} ({self.supplier.name})"


class PurchaseItem(models.Model):
    """Línea de compra. No participa del sync offline por sí sola (parte de Purchase)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="purchase_items")
    purchase = models.ForeignKey(Purchase, on_delete=models.CASCADE, related_name="items")
    supply = models.ForeignKey(
        Supply,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_items",
    )
    description = models.CharField(max_length=255, blank=True, default="")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=14, decimal_places=2)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    # The stock entry this line left when the purchase was received: the link
    # between what was bought and what came into the inventory.
    stock_movement = models.OneToOneField(
        "inventory.StockMovement",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_item",
    )

    objects = TenantManager()

    class Meta:
        db_table = "purchase_items"
        ordering = ["id"]

    def __str__(self):
        return f"{self.description or self.supply_id} x{self.quantity}"


# ── Semilla money records: personnel, expenses, sales and their payments ──
#
# What keeps the report balanced: a purchase or expense leaves cash when it is
# paid (`Payment`), the supplies a batch consumes become part of its cost, and
# that cost reaches the result only when the batch's units are sold (cost of
# sales). Every movement lands in the one figure it belongs to.


class Worker(SyncFieldsMixin, models.Model):
    """Someone whose work costs money. Not the same as a `responsible` user: a day
    labourer can work on the farm without a TerraCore account (`user` is empty)."""

    class PayType(models.TextChoices):
        SALARIO = "salario", "Salario"
        JORNAL = "jornal", "Jornal"
        CONTRATISTA = "contratista", "Contratista"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="workers")
    facility = models.ForeignKey(
        Facility, on_delete=models.PROTECT, null=True, blank=True, related_name="workers"
    )
    name = models.CharField(max_length=255)
    document = models.CharField(max_length=50, blank=True, default="")
    phone = models.CharField(max_length=50, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="worker_profiles",
    )
    pay_type = models.CharField(max_length=20, choices=PayType.choices, default=PayType.JORNAL)
    # Agreed pay per period or per day. Informative: what counts is each expense.
    rate = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "workers"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=models.Q(user__isnull=False),
                name="one_worker_profile_per_user",
            )
        ]

    def __str__(self):
        return self.name


class Expense(SyncFieldsMixin, models.Model):
    """A farm expense: personnel (salary, day wage, contractor), veterinary
    services, diagnosis, transport or general. What was paid lives in its
    `Payment` rows; the rest is still owed.

    An expense linked to a `batch` is part of that batch's cost and reaches the
    result as cost of sales; any other one counts in the month of its `date`.
    Linking it to health events (a vaccination day that covered several
    animals) records it once and splits it among them for their direct cost.
    """

    class Category(models.TextChoices):
        SALARIO = "salario", "Salario"
        JORNAL = "jornal", "Jornal"
        CONTRATISTA = "contratista", "Pago a contratista"
        VETERINARIO = "veterinario", "Servicio veterinario"
        DIAGNOSTICO = "diagnostico", "Diagnóstico y laboratorio"
        TRANSPORTE = "transporte", "Transporte"
        HOSPITALIZACION = "hospitalizacion", "Hospitalización"
        GENERAL = "general", "Gasto general"

    PERSONNEL = (Category.SALARIO, Category.JORNAL, Category.CONTRATISTA)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="expenses")
    facility = models.ForeignKey(
        Facility, on_delete=models.PROTECT, null=True, blank=True, related_name="expenses"
    )
    category = models.CharField(max_length=20, choices=Category.choices)
    description = models.CharField(max_length=255)
    date = models.DateField()
    # The period a salary or wage pays for; empty for a one-off expense.
    period_start = models.DateField(null=True, blank=True)
    period_end = models.DateField(null=True, blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    worker = models.ForeignKey(
        Worker, on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses"
    )
    supplier = models.ForeignKey(
        Supplier, on_delete=models.SET_NULL, null=True, blank=True, related_name="expenses"
    )
    batch = models.ForeignKey(
        ProductionBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expenses",
    )
    health_events = models.ManyToManyField(
        "health.VaccineRecord", blank=True, related_name="expenses"
    )
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expenses",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "expenses"
        ordering = ["-date"]

    def __str__(self):
        return f"Gasto {self.description} ({self.amount})"


class WorkLog(SyncFieldsMixin, models.Model):
    """Hours a worker spent on an activity. In Semilla they are only recorded:
    the worker's pay already counts as a personnel expense, once."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="work_logs")
    facility = models.ForeignKey(
        Facility, on_delete=models.PROTECT, null=True, blank=True, related_name="work_logs"
    )
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="work_logs")
    date = models.DateField()
    hours = models.DecimalField(max_digits=6, decimal_places=2)
    activity = models.CharField(max_length=255)
    batch = models.ForeignKey(
        ProductionBatch,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_logs",
    )
    health_event = models.ForeignKey(
        "health.VaccineRecord",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_logs",
    )
    notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "work_logs"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.worker.name}: {self.hours} h"


class Sale(SyncFieldsMixin, models.Model):
    """A sale at its real price. A sale from a production batch takes its
    quantity out of what the batch still has to sell, and brings the cost of
    those units into the result. Collections live in `Payment`."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="sales")
    facility = models.ForeignKey(
        Facility, on_delete=models.PROTECT, null=True, blank=True, related_name="sales"
    )
    date = models.DateField()
    customer = models.CharField(max_length=255, blank=True, default="")
    batch = models.ForeignKey(
        ProductionBatch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sales",
    )
    product = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=50, blank=True, default="")
    unit_price = models.DecimalField(max_digits=14, decimal_places=2)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sales",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "sales"
        ordering = ["-date"]

    def __str__(self):
        return f"Venta {self.product} ({self.total})"


class Payment(SyncFieldsMixin, models.Model):
    """Money in (a collection on a sale) or out (a payment of an expense or a
    purchase), partial or full. It belongs to exactly one of the three, and its
    `direction` and `facility` follow from it."""

    class Direction(models.TextChoices):
        COBRO = "cobro", "Cobro"
        PAGO = "pago", "Pago"

    class Method(models.TextChoices):
        EFECTIVO = "efectivo", "Efectivo"
        TRANSFERENCIA = "transferencia", "Transferencia"
        OTRO = "otro", "Otro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="finance_payments")
    facility = models.ForeignKey(
        Facility,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="finance_payments",
    )
    direction = models.CharField(max_length=10, choices=Direction.choices)
    sale = models.ForeignKey(
        Sale, on_delete=models.CASCADE, null=True, blank=True, related_name="payments"
    )
    expense = models.ForeignKey(
        Expense, on_delete=models.CASCADE, null=True, blank=True, related_name="payments"
    )
    purchase = models.ForeignKey(
        Purchase, on_delete=models.CASCADE, null=True, blank=True, related_name="payments"
    )
    date = models.DateField()
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    method = models.CharField(max_length=20, choices=Method.choices, default=Method.EFECTIVO)
    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="finance_payments",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    objects = TenantManager()

    class Meta:
        db_table = "finance_payments"
        ordering = ["-date"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(sale__isnull=False, expense__isnull=True, purchase__isnull=True)
                    | models.Q(sale__isnull=True, expense__isnull=False, purchase__isnull=True)
                    | models.Q(sale__isnull=True, expense__isnull=True, purchase__isnull=False)
                ),
                name="payment_exactly_one_parent",
            ),
        ]

    def __str__(self):
        return f"{self.get_direction_display()} {self.amount}"

    @property
    def parent(self):
        return self.sale or self.expense or self.purchase
