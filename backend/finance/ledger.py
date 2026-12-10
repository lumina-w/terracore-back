"""
Money records of Semilla: sales, expenses, purchases and their payments.

The rule that keeps the report balanced:

- Buying is cash: a purchase or an expense leaves cash on the date of each
  `Payment`, never before, and what is not paid yet is still owed.
- Consuming is cost: the supplies a batch uses, and the expenses linked to it,
  are the batch's cost. That cost reaches the result only when the batch's
  units are sold (cost of sales, at the batch's unit cost).
- Supplies consumed outside a batch or a health event count as an expense of
  the month they leave the stock, at the supply's unit cost.

So the summary shows three separate figures that never mix: the operating
result, the cash movement (collections minus payments) and the balances still
to collect or to pay.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import DecimalField, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from rest_framework.exceptions import ValidationError

from core.audit import log_action
from facilities.services import ensure_facility_permitted
from finance.models import Expense, LossRecord, Payment, Purchase, Sale
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance

_ZERO = Decimal("0")
_CENT = Decimal("0.01")
_DEC = DecimalField(max_digits=16, decimal_places=2)


def money(value):
    return Decimal(value or 0).quantize(_CENT, rounding=ROUND_HALF_UP)


# ── Batch cost and what is left to sell ─────────────────────────────────────


def _live_expenses(qs):
    return qs.filter(deleted_at__isnull=True)


def batch_expenses(batch):
    """(personnel, other) live expenses linked to the batch."""
    linked = _live_expenses(batch.expenses.all())
    personnel = linked.filter(category__in=Expense.PERSONNEL).aggregate(
        t=Coalesce(Sum("amount"), _ZERO, output_field=_DEC)
    )["t"]
    other = linked.exclude(category__in=Expense.PERSONNEL).aggregate(
        t=Coalesce(Sum("amount"), _ZERO, output_field=_DEC)
    )["t"]
    return personnel, other


def sold_quantity(batch, exclude_sale=None):
    qs = Sale.objects.filter(batch=batch, deleted_at__isnull=True)
    if exclude_sale is not None:
        qs = qs.exclude(pk=exclude_sale.pk)
    return qs.aggregate(t=Coalesce(Sum("quantity"), _ZERO, output_field=_DEC))["t"]


def available_quantity(batch, exclude_sale=None):
    """What the batch still has: its quantity minus its live sales and exits,
    plus its adjustments (`production.services.movements_delta`)."""
    from production.services import movements_delta

    return (
        Decimal(str(batch.quantity or 0))
        - sold_quantity(batch, exclude_sale)
        + movements_delta(batch)
    )


def batch_unit_cost(batch):
    """Total batch cost (`compute_lote_cost`) per unit produced, or 0 if the
    batch has no quantity."""
    from finance.services import compute_lote_cost

    quantity = Decimal(str(batch.quantity or 0))
    if quantity <= 0:
        return _ZERO
    return compute_lote_cost(batch)["total_cost"] / quantity


def cost_of_sales(sales):
    """Batch cost of the units sold in `sales`. A sale without a batch has no
    production cost to bring in."""
    total = _ZERO
    unit_costs = {}
    for sale in sales.filter(batch__isnull=False).select_related("batch"):
        if sale.batch_id not in unit_costs:
            unit_costs[sale.batch_id] = batch_unit_cost(sale.batch)
        total += Decimal(str(sale.quantity)) * unit_costs[sale.batch_id]
    return money(total)


# ── Health event direct cost ────────────────────────────────────────────────


def health_event_costs(events):
    """`{event_id: {product, extra, linked, direct}}` for each event.

    Direct cost = supplies consumed (`product_cost`) + the extra cost written on
    the event (`treatment_cost`) + its share of the expenses linked to it. An
    expense that covered several animals is split evenly among its events.
    """
    events = list(events)
    ids = [e.pk for e in events]
    shares = {pk: _ZERO for pk in ids}
    linked = (
        Expense.objects.filter(health_events__in=ids, deleted_at__isnull=True)
        .distinct()
        .prefetch_related("health_events")
    )
    for expense in linked:
        covered = [e.pk for e in expense.health_events.all()]
        if not covered:
            continue
        share = Decimal(str(expense.amount)) / len(covered)
        for pk in covered:
            if pk in shares:
                shares[pk] += share
    result = {}
    for event in events:
        product = event.product_cost or _ZERO
        extra = event.treatment_cost or _ZERO
        linked_share = money(shares[event.pk])
        result[event.pk] = {
            "product": money(product),
            "extra": money(extra),
            "linked": linked_share,
            "direct": money(product + extra + linked_share),
        }
    return result


def health_expenses(events):
    """Cost of the health events of the period: supplies consumed plus the extra
    cost written on each event. Expenses linked to an event (a vet's fee) are
    already in their own category, so they are not added here again."""
    return money(sum((e.total_cost for e in events), _ZERO))


# ── Supplies consumed outside a batch or a health event ────────────────────

# Consumption that already has a home: a batch (its cost) or a health event
# (health expenses). Every other exit without a cost is general consumption.
_ATTRIBUTED_REASONS = (
    StockMovement.StockReason.PRODUCCION_REGISTRADA,
    StockMovement.StockReason.VACUNA_REGISTRADA,
)


def consumption_movements(movements):
    return movements.filter(
        tipo=StockMovement.Tipo.SALIDA,
        unit_cost__isnull=True,
        supply__deleted_at__isnull=True,
    ).exclude(reason__in=_ATTRIBUTED_REASONS)


def consumption_expense(movements):
    return money(
        consumption_movements(movements).aggregate(
            t=Coalesce(
                Sum(F("cantidad") * F("supply__unit_cost"), output_field=_DEC),
                _ZERO,
                output_field=_DEC,
            )
        )["t"]
    )


# ── Payments and balances ───────────────────────────────────────────────────


def live_payments(qs):
    """Payments whose own row and parent record are both live."""
    return qs.filter(deleted_at__isnull=True).filter(
        Q(sale__deleted_at__isnull=True, sale__isnull=False)
        | Q(expense__deleted_at__isnull=True, expense__isnull=False)
        | Q(purchase__deleted_at__isnull=True, purchase__isnull=False)
    )


def _paid_subquery(field, until=None):
    payments = Payment.objects.filter(**{field: OuterRef("pk")}, deleted_at__isnull=True)
    if until is not None:
        payments = payments.filter(date__lte=until)
    return Coalesce(
        Subquery(
            payments.values(field).annotate(t=Sum("amount")).values("t")[:1],
            output_field=_DEC,
        ),
        _ZERO,
        output_field=_DEC,
    )


def with_paid(qs, field, until=None):
    """Annotates `paid` (live payments up to `until`) on sales, expenses or
    purchases; `field` is the payment's FK to them."""
    return qs.annotate(paid=_paid_subquery(field, until))


def outstanding(qs, field, amount_field, until=None):
    """Sum of what each record still owes up to `until`, never below zero: an
    overpaid record does not cancel another one's debt."""
    total = _ZERO
    for amount, paid in with_paid(qs, field, until).values_list(amount_field, "paid"):
        total += max(Decimal(amount or 0) - Decimal(paid or 0), _ZERO)
    return money(total)


def payable_purchases(qs):
    return qs.exclude(status=Purchase.Status.CANCELADA)


# ── Purchase reception: the link to the stock entry ─────────────────────────

RECEIVED_STATUSES = (Purchase.Status.RECIBIDA, Purchase.Status.PAGADA)


def receive_purchase(purchase, user):
    """Leaves one stock entry per line with a supply that has none yet, at the
    line's unit cost, and links it to the line. Runs when a purchase is saved as
    received (or paid); a pending purchase has not come in yet."""
    if purchase.status not in RECEIVED_STATUSES or purchase.deleted_at is not None:
        return
    with transaction.atomic():
        for item in purchase.items.select_related("supply").filter(
            supply__isnull=False, stock_movement__isnull=True
        ):
            supply = Supply.objects.select_for_update().get(pk=item.supply_id)
            if supply.tenant_id != purchase.tenant_id or (
                supply.facility_id is not None and supply.facility_id != purchase.facility_id
            ):
                raise ValidationError({"items": "El insumo debe pertenecer a la misma sede."})
            ensure_facility_permitted(user, supply.facility_id, allow_unassigned=False)
            before = supply.quantity
            after = before + item.quantity
            supply.quantity = after
            supply.unit_cost = item.unit_cost
            supply.save(update_fields=["quantity", "unit_cost", "updated_at"])
            movement = StockMovement.objects.create(
                tenant=purchase.tenant,
                supply=supply,
                user=user,
                tipo=StockMovement.Tipo.ENTRADA,
                cantidad=item.quantity,
                cantidad_anterior=before,
                cantidad_nueva=after,
                nota=f"Compra {purchase.invoice_number or purchase.pk}",
            )
            item.stock_movement = movement
            item.save(update_fields=["stock_movement"])
            log_action(user, "UPDATE", "Supply", supply.pk)


def settle_paid_purchase(purchase, user, day):
    """Marking a purchase paid means what was still owed was paid: record that
    payment so cash and the payable balance follow the status."""
    if purchase.status != Purchase.Status.PAGADA or purchase.deleted_at is not None:
        return
    owed = outstanding(Purchase.objects.filter(pk=purchase.pk), "purchase", "total_amount")
    if owed > 0:
        Payment.objects.create(
            tenant=purchase.tenant,
            facility=purchase.facility,
            direction=Payment.Direction.PAGO,
            purchase=purchase,
            date=day,
            amount=owed,
            notes="Pago registrado al marcar la compra como pagada.",
            created_by=user,
        )


def received_items_locked(purchase):
    """A received purchase's lines already moved the stock: they cannot change."""
    return purchase.items.filter(stock_movement__isnull=False).exists()


# ── Detail behind each total ─────────────────────────────────────────────────


def _row(model, obj, day, label, amount, **extra):
    return {
        "model": model,
        "id": str(obj.pk),
        "date": day.isoformat() if day else None,
        "label": label,
        "amount": float(money(amount)),
        **extra,
    }


def detail_rows(figure, scoped, period_start, period_end):
    """The records behind one figure of the summary. `scoped(model_qs, field)`
    applies the facility and permission scope of the summary."""
    from animals.models import Animal

    sales = scoped(
        Sale.objects.filter(deleted_at__isnull=True, date__range=(period_start, period_end))
    )
    if figure in (
        "ventas",
        "lotes_vendidos",
        "lotes_pecuarios_vendidos",
        "lotes_agricolas_vendidos",
    ):
        sales = sales.filter(batch__isnull=False)
        if figure == "lotes_pecuarios_vendidos":
            sales = sales.filter(batch__branch="pecuaria")
        elif figure == "lotes_agricolas_vendidos":
            sales = sales.filter(batch__branch="agricola")
        rows = [
            _row("sale", s, s.date, s.product, s.total, customer=s.customer)
            for s in sales.order_by("-date")
        ]
        if figure in ("lotes_vendidos", "lotes_pecuarios_vendidos", "lotes_agricolas_vendidos"):
            return rows
        animals = scoped(
            Animal.objects.filter(
                deleted_at__isnull=True,
                exit_reason=Animal.ExitReason.VENTA,
                exited_at__range=(period_start, period_end),
            )
        )
        rows += [
            _row("animal", a, a.exited_at, f"Venta de animal {a.code}", a.sale_value)
            for a in animals
        ]
        return rows
    if figure == "insumos_vendidos":
        qs = scoped(
            StockMovement.objects.filter(
                reason=StockMovement.StockReason.VENTA,
                sale_date__range=(period_start, period_end),
            ),
            "supply__facility",
        ).select_related("supply")
        return [
            _row("supply", m.supply, m.sale_date, f"Venta de insumo: {m.supply.name}", m.sale_total)
            for m in qs.order_by("-sale_date")
        ]
    if figure == "herramientas_vendidas":
        qs = scoped(
            Tool.objects.filter(
                deleted_at__isnull=True,
                exit_reason=Tool.ExitReason.VENTA,
                exited_at__range=(period_start, period_end),
            )
        )
        return [
            _row("tool", t, t.exited_at, f"Venta de herramienta: {t.name}", t.sale_value)
            for t in qs.order_by("-exited_at")
        ]
    if figure == "costo_ventas":
        rows = []
        for s in sales.filter(batch__isnull=False).select_related("batch"):
            cost = Decimal(str(s.quantity)) * batch_unit_cost(s.batch)
            rows.append(_row("sale", s, s.date, f"{s.product} ({s.batch.batch_code})", cost))
        return rows
    if figure in ("personal", "otros_gastos"):
        qs = scoped(
            Expense.objects.filter(
                deleted_at__isnull=True,
                batch__isnull=True,
                date__range=(period_start, period_end),
            )
        )
        qs = (
            qs.filter(category__in=Expense.PERSONNEL)
            if figure == "personal"
            else qs.exclude(category__in=Expense.PERSONNEL)
        )
        return [
            _row("expense", e, e.date, e.description, e.amount, category=e.category)
            for e in qs.order_by("-date")
        ]
    if figure == "herramientas":
        qs = scoped(
            ToolMaintenance.objects.filter(
                deleted_at__isnull=True,
                tool__deleted_at__isnull=True,
                date__range=(period_start, period_end),
            ),
            "tool__facility",
        ).select_related("tool")
        return [
            _row(
                "tool",
                m.tool,
                m.date,
                f"Mantenimiento: {m.tool.name}",
                m.cost,
                maintenance=str(m.pk),
            )
            for m in qs.order_by("-date")
        ]
    if figure == "perdidas":
        qs = scoped(
            LossRecord.objects.filter(
                deleted_at__isnull=True, occurred_at__range=(period_start, period_end)
            )
        )
        return [
            _row(
                "loss",
                loss,
                loss.occurred_at,
                loss.description or loss.get_cause_display(),
                loss.estimated_value,
                cause=loss.cause,
            )
            for loss in qs.order_by("-occurred_at")
        ]
    if figure in ("cobros", "pagos"):
        direction = Payment.Direction.COBRO if figure == "cobros" else Payment.Direction.PAGO
        qs = scoped(
            live_payments(
                Payment.objects.filter(direction=direction, date__range=(period_start, period_end))
            )
        ).select_related("sale", "expense", "purchase")
        rows = []
        for p in qs.order_by("-date"):
            parent = p.parent
            parent_model = "sale" if p.sale_id else "expense" if p.expense_id else "purchase"
            rows.append(
                _row(
                    "payment",
                    p,
                    p.date,
                    _parent_label(parent, parent_model),
                    p.amount,
                    parent_model=parent_model,
                    parent_id=str(parent.pk),
                )
            )
        if figure == "cobros":
            animals = scoped(
                Animal.objects.filter(
                    deleted_at__isnull=True,
                    exit_reason=Animal.ExitReason.VENTA,
                    exited_at__range=(period_start, period_end),
                )
            )
            rows += [
                _row("animal", a, a.exited_at, f"Venta de animal {a.code}", a.sale_value)
                for a in animals
            ]
        return rows
    if figure in ("por_cobrar", "por_pagar"):
        if figure == "por_cobrar":
            sources = [
                (
                    "sale",
                    scoped(Sale.objects.filter(deleted_at__isnull=True, date__lte=period_end)),
                    "sale",
                    "total",
                )
            ]
        else:
            sources = [
                (
                    "expense",
                    scoped(Expense.objects.filter(deleted_at__isnull=True, date__lte=period_end)),
                    "expense",
                    "amount",
                ),
                (
                    "purchase",
                    payable_purchases(
                        scoped(
                            Purchase.objects.filter(deleted_at__isnull=True, date__lte=period_end)
                        )
                    ),
                    "purchase",
                    "total_amount",
                ),
            ]
        rows = []
        for model, qs, field, amount_field in sources:
            for obj in with_paid(qs, field, period_end):
                owed = Decimal(getattr(obj, amount_field) or 0) - Decimal(obj.paid or 0)
                if owed > 0:
                    rows.append(_row(model, obj, obj.date, _parent_label(obj, model), owed))
        return sorted(rows, key=lambda r: r["date"] or "", reverse=True)
    if figure == "salud":
        events = scoped(
            VaccineRecord.objects.filter(
                deleted_at__isnull=True,
                applied_at__date__range=(period_start, period_end),
            ),
            "animal__facility",
        ).select_related("animal")
        return [
            _row(
                "health_event",
                e,
                e.applied_at.date(),
                f"{e.get_event_type_display()} {e.vaccine_name} ({e.animal.code})".strip(),
                e.total_cost,
            )
            for e in events
            if e.total_cost
        ]
    if figure == "animales_vendidos":
        animals = scoped(
            Animal.objects.filter(
                deleted_at__isnull=True,
                exit_reason=Animal.ExitReason.VENTA,
                exited_at__range=(period_start, period_end),
            )
        )
        return [
            _row("animal", a, a.exited_at, f"Venta de animal {a.code}", a.sale_value)
            for a in animals
            if a.sale_value
        ]
    if figure == "compra_animales":
        animals = scoped(
            Animal.objects.filter(
                deleted_at__isnull=True,
                acquired_at__range=(period_start, period_end),
            )
        )
        return [
            _row("animal", a, a.acquired_at, f"Compra de animal {a.code}", a.purchase_price)
            for a in animals
            if a.purchase_price
        ]
    if figure == "cultivos":
        from crops.models import Crop

        crops = scoped(
            Crop.objects.filter(
                deleted_at__isnull=True,
                planting_date__range=(period_start, period_end),
            )
        )
        rows = []
        for c in crops.order_by("-planting_date"):
            cost = Decimal(str(c.planting_cost or 0)) + Decimal(str(c.maintenance_cost or 0))
            if cost:
                rows.append(_row("crop", c, c.planting_date, c.name, cost))
        return rows
    if figure == "insumos":
        movements = consumption_movements(
            scoped(
                StockMovement.objects.filter(created_at__date__range=(period_start, period_end)),
                "supply__facility",
            )
        ).select_related("supply")
        rows = []
        for m in movements.order_by("-created_at"):
            cost = Decimal(str(m.cantidad or 0)) * Decimal(str(m.supply.unit_cost or 0))
            if cost:
                rows.append(_row("supply", m.supply, m.created_at.date(), m.supply.name, cost))
        return rows
    raise ValueError(figure)


def _parent_label(obj, model):
    if model == "sale":
        return f"Venta: {obj.product}"
    if model == "expense":
        return f"Gasto: {obj.description}"
    return f"Compra {obj.invoice_number or ''}".strip()


DETAIL_FIGURES = (
    "ventas",
    "lotes_vendidos",
    "lotes_pecuarios_vendidos",
    "lotes_agricolas_vendidos",
    "insumos_vendidos",
    "herramientas_vendidas",
    "animales_vendidos",
    "compra_animales",
    "cultivos",
    "insumos",
    "costo_ventas",
    "personal",
    "otros_gastos",
    "salud",
    "cobros",
    "pagos",
    "por_cobrar",
    "por_pagar",
    "herramientas",
    "perdidas",
)

# The figures that only exist from a plan up; the rest are on every plan.
DETAIL_FIGURE_MIN_LEVEL = {
    "herramientas": "profesional",
    "herramientas_vendidas": "profesional",
    "perdidas": "profesional",
}
