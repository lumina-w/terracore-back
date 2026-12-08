from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from core.fields import PermittedFacilityField, RequiredFieldsOnCreateMixin
from core.validators import validate_nit as validate_nit_value
from facilities.services import ensure_facility_permitted
from finance import ledger
from finance.models import (
    Expense,
    FinancialStatement,
    LossRecord,
    LoteCost,
    Payment,
    Purchase,
    PurchaseItem,
    Sale,
    Supplier,
    Worker,
    WorkLog,
)
from finance.services import plan_to_level

# Campos que solo se exponen a partir de cierto nivel de plan.
_PROFESIONAL_FIELDS = {"tool_expenses", "loss_total"}
_ENTERPRISE_FIELDS = {"fixed_costs", "variable_costs", "cost_structure"}

_LEVEL_RANK = {
    FinancialStatement.PlanLevel.SEMILLA: 0,
    FinancialStatement.PlanLevel.PROFESIONAL: 1,
    FinancialStatement.PlanLevel.ENTERPRISE: 2,
}


class FinancialStatementSerializer(serializers.ModelSerializer):
    """
    Snapshot P&L de solo lectura. Poblado por el servicio de generación, nunca
    editado. Expone el subconjunto de campos del menor de dos niveles: el
    `plan_level` con que se generó la fila y el plan actual del tenant.

    - La fila manda porque una línea que no se calculó en su momento quedó en 0
      en la base: tras un upgrade, mostrarla daría un $0 que parece dato real.
      Se omite, igual que se omite para un plan que no la incluye.
    - El plan actual manda porque es el gate: tras un downgrade, las filas
      viejas no le devuelven al tenant el detalle que ya no tiene contratado.

    `facility` es el id de la sede de la fila, o `null` si es el consolidado.
    """

    class Meta:
        model = FinancialStatement
        fields = [
            "id",
            "facility",
            "period_start",
            "period_end",
            "period_type",
            "plan_level",
            "revenue_total",
            "revenue_by_product",
            "health_expenses",
            "expenses_total",
            "net_profit",
            "inventory_value",
            "tools_value",
            "livestock_value",
            "estimated_equity",
            "animal_expenses",
            "crop_expenses",
            "animal_sales",
            "supply_expenses",
            "production_costs",
            "tool_expenses",
            "personnel_expenses",
            "other_expenses",
            "cash_in",
            "cash_out",
            "receivable",
            "payable",
            "fixed_costs",
            "variable_costs",
            "loss_total",
            "cost_structure",
            "is_closed",
            "generated_at",
        ]
        read_only_fields = fields

    def to_representation(self, instance):
        data = super().to_representation(instance)
        tenant = getattr(self.context.get("request"), "tenant", None)
        plan_rank = _LEVEL_RANK[plan_to_level(getattr(tenant, "plan", "semilla"))]
        # Un plan_level desconocido en la fila cuenta como Semilla: falla cerrado.
        row_rank = _LEVEL_RANK.get(instance.plan_level, 0)
        rank = min(plan_rank, row_rank)
        # Herramientas solo existe desde Profesional: en Semilla el valor no aplica.
        data["tools_applicable"] = rank >= _LEVEL_RANK[FinancialStatement.PlanLevel.PROFESIONAL]
        if rank < _LEVEL_RANK[FinancialStatement.PlanLevel.PROFESIONAL]:
            data.pop("tools_value", None)
            for field in _PROFESIONAL_FIELDS | _ENTERPRISE_FIELDS:
                data.pop(field, None)
        elif rank < _LEVEL_RANK[FinancialStatement.PlanLevel.ENTERPRISE]:
            for field in _ENTERPRISE_FIELDS:
                data.pop(field, None)
        return data


class LoteCostSerializer(serializers.ModelSerializer):
    batch_code = serializers.CharField(source="batch.batch_code", read_only=True)
    product_type = serializers.CharField(source="batch.product_type", read_only=True)
    quantity = serializers.DecimalField(
        source="batch.quantity", max_digits=12, decimal_places=3, read_only=True
    )
    # Total cost per unit produced: what each unit sold brings to cost of sales.
    unit_cost = serializers.SerializerMethodField()

    def get_unit_cost(self, obj):
        quantity = obj.batch.quantity
        if not quantity:
            return None
        return str(ledger.money(obj.total_cost / quantity))

    class Meta:
        model = LoteCost
        fields = [
            "id",
            "batch",
            "batch_code",
            "product_type",
            "supplies_cost",
            "labor_cost",
            "health_cost",
            "other_cost",
            "total_cost",
            "revenue",
            "margin",
            "margin_pct",
            "is_over_budget",
            "computed_at",
            "quantity",
            "unit_cost",
        ]


def _subtotal(item):
    """`quantity` (3 decimales) x `unit_cost` (2) a centavos, medio hacia arriba."""
    return (item["quantity"] * item["unit_cost"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _validate_tenant_fk(serializer, value):
    """Rechaza referencias a objetos de otro tenant.

    Falla cerrado: sin tenant en el request no hay con qué comparar, así que
    se rechaza. Antes se dejaba pasar, lo que convertía cualquier ruta que
    olvidara resolver el tenant en un agujero silencioso.
    """
    if value is None:
        return value
    tenant = getattr(serializer.context.get("request"), "tenant", None)
    if tenant is None or value.tenant_id != tenant.id:
        raise serializers.ValidationError("No pertenece a tu tenant.")
    return value


def _validate_facility_references(serializer, attrs, fields):
    facility = attrs.get("facility", getattr(serializer.instance, "facility", None))
    facility_id = getattr(facility, "pk", None)
    request = serializer.context.get("request")
    for field in fields:
        value = attrs.get(field, getattr(serializer.instance, field, None))
        if hasattr(value, "all"):
            value = value.all()
        values = value if isinstance(value, (list, tuple)) else [value]
        if hasattr(value, "model"):
            values = value
        for obj in values:
            if obj is None:
                continue
            _validate_tenant_fk(serializer, obj)
            linked_facility = getattr(obj, "facility_id", None)
            if hasattr(obj, "animal_id"):
                animal_facility = obj.animal.facility_id
                ensure_facility_permitted(
                    getattr(request, "user", None), animal_facility, allow_unassigned=False
                )
                if not hasattr(obj, "facility_id"):
                    linked_facility = animal_facility
            ensure_facility_permitted(
                getattr(request, "user", None), linked_facility, allow_unassigned=False
            )
            if linked_facility is not None and linked_facility != facility_id:
                raise serializers.ValidationError(
                    {field: "El registro debe pertenecer a la misma sede."}
                )


class LossRecordSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `description` (qué se perdió), `notes` (como en el resto
    # de registros) y los vínculos `animal`, `batch` y `supply` (una pérdida apunta a uno o a ninguno).
    required_on_create = {"quantity": "La cantidad"}
    recorded_by_name = serializers.CharField(source="recorded_by.full_name", read_only=True)
    # Del tenant y dentro de las sedes del usuario (`PermittedFacilityField`): un
    # usuario acotado a la sede A no registra una pérdida en la B.
    facility = PermittedFacilityField()

    class Meta:
        model = LossRecord
        fields = [
            "id",
            "cause",
            "description",
            "notes",
            "estimated_value",
            "occurred_at",
            "facility",
            "animal",
            "batch",
            "supply",
            "quantity",
            "recorded_by",
            "recorded_by_name",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "recorded_by", "recorded_by_name", "created_at", "version"]

    def validate_animal(self, value):
        return _validate_tenant_fk(self, value)

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate_supply(self, value):
        return _validate_tenant_fk(self, value)

    def validate(self, attrs):
        _validate_facility_references(self, attrs, ("animal", "batch", "supply"))
        return attrs


class SupplierSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes` e `is_active` (activo por defecto).
    required_on_create = {
        "nit": "El NIT",
        "contact_name": "El nombre de contacto",
        "phone": "El teléfono",
        "email": "El correo",
        "address": "La dirección",
    }

    class Meta:
        model = Supplier
        fields = [
            "id",
            "name",
            "nit",
            "contact_name",
            "phone",
            "email",
            "address",
            "notes",
            "is_active",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

    def validate_nit(self, value):
        """The NIT with its DIAN check digit, as on the account. A supplier saved
        before the rule keeps its NIT while it is not edited."""
        if self.instance is not None and value == self.instance.nit:
            return value
        return validate_nit_value(value)


class PurchaseItemSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # `supply` es opcional (se puede comprar algo que no es un insumo del inventario),
    # pero entonces la línea necesita su `description`: ver `validate`.
    class Meta:
        model = PurchaseItem
        fields = [
            "id",
            "supply",
            "description",
            "quantity",
            "unit_cost",
            "subtotal",
        ]
        read_only_fields = ["id", "subtotal"]

    def validate_supply(self, value):
        return _validate_tenant_fk(self, value)

    def validate(self, attrs):
        # Una línea dice qué se compró: un insumo del inventario o, si no lo es, su
        # descripción. En el push de /sync/ (`partial`) no se exige el par entero.
        if (
            not self.root.partial
            and not attrs.get("supply")
            and not (attrs.get("description") or "").strip()
        ):
            raise serializers.ValidationError(
                {
                    "description": serializers.ErrorDetail(
                        "La descripción es obligatoria si la línea no es un insumo del inventario.",
                        code="required",
                    )
                }
            )
        return attrs


class PurchaseSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # Opcionales a propósito: `notes` y `status` (pendiente por defecto).
    required_on_create = {"invoice_number": "El número de factura"}

    items = PurchaseItemSerializer(many=True)
    supplier_name = serializers.CharField(source="supplier.name", read_only=True)
    # Igual que en `LossRecordSerializer`: del tenant y dentro de las sedes del usuario.
    facility = PermittedFacilityField()

    class Meta:
        model = Purchase
        fields = [
            "id",
            "supplier",
            "supplier_name",
            "facility",
            "date",
            "invoice_number",
            "status",
            "total_amount",
            "paid_amount",
            "outstanding",
            "notes",
            "created_by",
            "items",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "total_amount", "created_by", "created_at", "version"]

    paid_amount = serializers.SerializerMethodField()
    outstanding = serializers.SerializerMethodField()

    def get_paid_amount(self, obj):
        return str(_paid(obj, "purchase"))

    def get_outstanding(self, obj):
        if obj.status == Purchase.Status.CANCELADA:
            return "0.00"
        return str(max(ledger.money(obj.total_amount) - _paid(obj, "purchase"), Decimal("0")))

    def validate_supplier(self, value):
        return _validate_tenant_fk(self, value)

    def validate_items(self, value):
        if not value:
            raise serializers.ValidationError("La compra debe tener al menos un ítem.")
        return value

    def validate(self, attrs):
        items = attrs.get("items")
        if items is None and self.instance is not None:
            items = [
                {"supply": item.supply} for item in self.instance.items.select_related("supply")
            ]
        for item in items or []:
            _validate_facility_references(
                self,
                {
                    "facility": attrs.get("facility", getattr(self.instance, "facility", None)),
                    "supply": item.get("supply"),
                },
                ("supply",),
            )
        return attrs

    def _sync_total(self, purchase):
        total = sum((item.subtotal for item in purchase.items.all()), Decimal("0"))
        purchase.total_amount = total
        purchase.save(update_fields=["total_amount"])

    def _receive(self, purchase):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        ledger.receive_purchase(purchase, user)
        ledger.settle_paid_purchase(purchase, user, timezone.localdate())

    @transaction.atomic
    def create(self, validated_data):
        items_data = validated_data.pop("items")
        purchase = Purchase.objects.create(**validated_data)
        for item in items_data:
            subtotal = _subtotal(item)
            PurchaseItem.objects.create(
                tenant=purchase.tenant, purchase=purchase, subtotal=subtotal, **item
            )
        self._sync_total(purchase)
        self._receive(purchase)
        return purchase

    @transaction.atomic
    def update(self, instance, validated_data):
        items_data = validated_data.pop("items", None)
        if items_data is not None and ledger.received_items_locked(instance):
            # Resending the same lines (a full PUT, or the offline push, which
            # always carries them) is not a change: keep the received ones.
            if _item_keys(items_data) == _item_keys(
                [
                    {f: getattr(i, f) for f in ("supply", "description", "quantity", "unit_cost")}
                    for i in instance.items.all()
                ]
            ):
                items_data = None
        if items_data is not None and ledger.received_items_locked(instance):
            raise serializers.ValidationError(
                {
                    "items": (
                        "La compra ya se recibió y sus líneas entraron al inventario: "
                        "no se pueden cambiar. Registra un ajuste de stock si hace falta."
                    )
                }
            )
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if items_data is not None:
            instance.items.all().delete()
            for item in items_data:
                subtotal = _subtotal(item)
                PurchaseItem.objects.create(
                    tenant=instance.tenant,
                    purchase=instance,
                    subtotal=subtotal,
                    **item,
                )
            self._sync_total(instance)
        self._receive(instance)
        return instance


def _item_keys(items):
    return sorted(
        (
            str(getattr(item.get("supply"), "pk", item.get("supply")) or ""),
            (item.get("description") or "").strip(),
            Decimal(str(item.get("quantity"))).normalize(),
            ledger.money(item.get("unit_cost")),
        )
        for item in items
    )


def _paid(obj, field):
    """Live payments of a sale, expense or purchase (annotated `paid` if the
    queryset brought it)."""
    paid = getattr(obj, "paid", None)
    if paid is None:
        paid = sum((p.amount for p in obj.payments.all() if p.deleted_at is None), Decimal("0"))
    return ledger.money(paid)


class WorkerSerializer(RequiredFieldsOnCreateMixin, serializers.ModelSerializer):
    # `document`, `phone`, `rate` and `notes` stay optional. Every worker is
    # linked to an active TerraCore account so personnel can be reconciled with
    # the hours reported from Producción and Salud Animal.
    facility = PermittedFacilityField()
    required_on_create = {"user": "El usuario de TerraCore"}

    class Meta:
        model = Worker
        fields = [
            "id",
            "name",
            "facility",
            "document",
            "phone",
            "user",
            "pay_type",
            "rate",
            "is_active",
            "notes",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

    def validate_user(self, value):
        tenant = getattr(self.context.get("request"), "tenant", None)
        if value is None or tenant is None or value.tenant_id != tenant.id:
            raise serializers.ValidationError("No pertenece a tu tenant.")
        if not value.is_active:
            raise serializers.ValidationError("El usuario de TerraCore debe estar activo.")
        return value

    def create(self, validated_data):
        """Configurar la ficha automática cuando el cliente aún usa POST.

        Cada usuario ya llega con una ficha en Personal. Mantener este POST
        idempotente evita duplicarla en clientes que todavía muestran
        "Agregar trabajador".
        """
        user = validated_data["user"]
        worker = Worker.objects.filter(user=user).first()
        if worker is None:
            return super().create(validated_data)

        for field, value in validated_data.items():
            setattr(worker, field, value)
        worker.save()
        return worker


def _validate_personnel_worker(serializer, worker, facility):
    """The worker must be a current TerraCore user with source-module hours.

    Work hours originate in Producción or Salud Animal; finance only reconciles
    them. Keeping this in the shared serializers applies the same rule to REST
    and offline `/sync/` writes.
    """
    worker = _validate_tenant_fk(serializer, worker)
    user = worker.user
    if user is None or not user.is_active:
        raise serializers.ValidationError(
            "El trabajador debe estar vinculado a un usuario activo de TerraCore."
        )

    from health.models import VaccineRecord
    from production.models import ProductionBatch

    production = ProductionBatch.objects.filter(
        tenant=worker.tenant,
        responsible=user,
        hours_worked__gt=0,
        deleted_at__isnull=True,
        voided_at__isnull=True,
    )
    health = VaccineRecord.objects.filter(
        tenant=worker.tenant,
        responsible=user,
        hours_worked__gt=0,
        deleted_at__isnull=True,
    )
    if facility is not None:
        production = production.filter(facility=facility)
        health = health.filter(facility=facility)
    if not production.exists() and not health.exists():
        raise serializers.ValidationError(
            "El usuario debe tener horas trabajadas registradas en Producción o Salud Animal."
        )
    return worker


class ExpenseSerializer(serializers.ModelSerializer):
    # Optional by design: the period (only a salary or wage pays for one), the
    # worker, supplier, batch and health events it is linked to, and `notes`.
    facility = PermittedFacilityField()
    paid_amount = serializers.SerializerMethodField()
    outstanding = serializers.SerializerMethodField()
    worker_name = serializers.CharField(source="worker.name", read_only=True, default=None)

    class Meta:
        model = Expense
        fields = [
            "id",
            "category",
            "description",
            "facility",
            "date",
            "period_start",
            "period_end",
            "amount",
            "worker",
            "worker_name",
            "supplier",
            "batch",
            "health_events",
            "paid_amount",
            "outstanding",
            "notes",
            "created_by",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_by", "created_at", "version"]

    def get_paid_amount(self, obj):
        return str(_paid(obj, "expense"))

    def get_outstanding(self, obj):
        return str(max(ledger.money(obj.amount) - _paid(obj, "expense"), Decimal("0")))

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("El valor debe ser mayor que 0.")
        return value

    def validate_worker(self, value):
        value = _validate_tenant_fk(self, value)
        if value is not None:
            ensure_facility_permitted(
                self.context["request"].user, value.facility_id, allow_unassigned=False
            )
        return value

    def validate_supplier(self, value):
        return _validate_tenant_fk(self, value)

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate_health_events(self, value):
        for event in value:
            _validate_tenant_fk(self, event)
        return value

    def validate(self, attrs):
        _validate_facility_references(self, attrs, ("worker", "batch", "health_events"))
        category = attrs.get("category", getattr(self.instance, "category", None))
        worker = attrs.get("worker", getattr(self.instance, "worker", None))
        facility = attrs.get("facility", getattr(self.instance, "facility", None))
        if category in Expense.PERSONNEL:
            if worker is None:
                raise serializers.ValidationError(
                    {"worker": "El trabajador es obligatorio para un gasto de personal."}
                )
            _validate_personnel_worker(self, worker, facility)
        start = attrs.get("period_start", getattr(self.instance, "period_start", None))
        end = attrs.get("period_end", getattr(self.instance, "period_end", None))
        if start and end and end < start:
            raise serializers.ValidationError(
                {"period_end": "El fin del período no puede ser anterior al inicio."}
            )
        return attrs


class WorkLogSerializer(serializers.ModelSerializer):
    facility = PermittedFacilityField()
    worker_name = serializers.CharField(source="worker.name", read_only=True)

    class Meta:
        model = WorkLog
        fields = [
            "id",
            "worker",
            "worker_name",
            "facility",
            "date",
            "hours",
            "activity",
            "batch",
            "health_event",
            "notes",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "created_at", "version"]

    def validate_hours(self, value):
        if value <= 0 or value > 24:
            raise serializers.ValidationError("Las horas van de más de 0 a 24.")
        return value

    def validate_worker(self, value):
        _validate_tenant_fk(self, value)
        ensure_facility_permitted(
            self.context["request"].user, value.facility_id, allow_unassigned=False
        )
        facility = self.initial_data.get("facility") if hasattr(self, "initial_data") else None
        if facility is None and self.instance is not None:
            facility = self.instance.facility_id
        return _validate_personnel_worker(self, value, facility)

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate_health_event(self, value):
        return _validate_tenant_fk(self, value)

    def validate(self, attrs):
        _validate_facility_references(self, attrs, ("worker", "batch", "health_event"))
        return attrs


class SaleSerializer(serializers.ModelSerializer):
    # Optional by design: `customer`, `unit` and `notes`. Every new sale comes
    # from a production batch; animals, supplies and tools have their own sale flows.
    facility = PermittedFacilityField()
    paid_amount = serializers.SerializerMethodField()
    outstanding = serializers.SerializerMethodField()
    batch_code = serializers.CharField(source="batch.batch_code", read_only=True, default=None)

    class Meta:
        model = Sale
        fields = [
            "id",
            "date",
            "customer",
            "facility",
            "batch",
            "batch_code",
            "product",
            "quantity",
            "unit",
            "unit_price",
            "total",
            "paid_amount",
            "outstanding",
            "notes",
            "created_by",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "total", "created_by", "created_at", "version"]

    def get_paid_amount(self, obj):
        return str(_paid(obj, "sale"))

    def get_outstanding(self, obj):
        return str(max(ledger.money(obj.total) - _paid(obj, "sale"), Decimal("0")))

    def validate_quantity(self, value):
        if value <= 0:
            raise serializers.ValidationError("La cantidad debe ser mayor que 0.")
        return value

    def validate_unit_price(self, value):
        if value < 0:
            raise serializers.ValidationError("El precio no puede ser negativo.")
        return value

    def validate_batch(self, value):
        return _validate_tenant_fk(self, value)

    def validate(self, attrs):
        _validate_facility_references(self, attrs, ("batch",))
        batch = attrs.get("batch", getattr(self.instance, "batch", None))
        quantity = attrs.get("quantity", getattr(self.instance, "quantity", None))
        if batch is None:
            raise serializers.ValidationError(
                {"batch": "Toda venta de producción debe estar asociada a un lote."}
            )
        if batch is not None and quantity is not None:
            available = ledger.available_quantity(batch, exclude_sale=self.instance)
            if quantity > available:
                raise serializers.ValidationError(
                    {
                        "quantity": (
                            f"El lote {batch.batch_code} solo tiene {available.normalize():f} "
                            "disponible para vender."
                        )
                    }
                )
        return attrs

    def _with_total(self, validated_data, instance=None):
        quantity = validated_data.get("quantity", getattr(instance, "quantity", None))
        price = validated_data.get("unit_price", getattr(instance, "unit_price", None))
        validated_data["total"] = ledger.money(Decimal(quantity) * Decimal(price))
        return validated_data

    def create(self, validated_data):
        return super().create(self._with_total(validated_data))

    def update(self, instance, validated_data):
        return super().update(instance, self._with_total(validated_data, instance))


class PaymentSerializer(serializers.ModelSerializer):
    """A collection on a sale or a payment of an expense or a purchase. Send one
    of `sale`, `expense` or `purchase`; the direction and the facility follow
    from it, and the amount cannot go past what is still owed."""

    class Meta:
        model = Payment
        fields = [
            "id",
            "direction",
            "facility",
            "sale",
            "expense",
            "purchase",
            "date",
            "amount",
            "method",
            "notes",
            "created_by",
            "created_at",
            "version",
        ]
        read_only_fields = ["id", "direction", "facility", "created_by", "created_at", "version"]

    def validate_sale(self, value):
        return _validate_tenant_fk(self, value)

    def validate_expense(self, value):
        return _validate_tenant_fk(self, value)

    def validate_purchase(self, value):
        return _validate_tenant_fk(self, value)

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("El valor debe ser mayor que 0.")
        return value

    def validate(self, attrs):
        parents = {
            name: attrs.get(name, getattr(self.instance, name, None))
            for name in ("sale", "expense", "purchase")
        }
        given = [(name, obj) for name, obj in parents.items() if obj is not None]
        if len(given) != 1:
            raise serializers.ValidationError(
                {"detail": "El pago va ligado a una venta, un gasto o una compra (solo uno)."}
            )
        name, parent = given[0]
        if parent.deleted_at is not None:
            raise serializers.ValidationError({name: "El registro fue eliminado."})
        if name == "purchase" and parent.status == Purchase.Status.CANCELADA:
            raise serializers.ValidationError({name: "La compra está cancelada."})
        request = self.context.get("request")
        if request is not None:
            ensure_facility_permitted(request.user, parent.facility_id, allow_unassigned=False)

        owed_field = {"sale": "total", "expense": "amount", "purchase": "total_amount"}[name]
        others = parent.payments.filter(deleted_at__isnull=True)
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        already = sum((p.amount for p in others), Decimal("0"))
        remaining = ledger.money(getattr(parent, owed_field)) - ledger.money(already)
        amount = attrs.get("amount", getattr(self.instance, "amount", None))
        if amount is not None and amount > remaining:
            raise serializers.ValidationError(
                {"amount": f"Supera el saldo pendiente ({max(remaining, Decimal('0')):f})."}
            )
        attrs["direction"] = Payment.Direction.COBRO if name == "sale" else Payment.Direction.PAGO
        attrs["facility"] = parent.facility
        return attrs
