"""
Generación del P&L (FinancialStatement) a partir de datos operativos.

El summary usa esto on-demand (sin persistir): un GET nunca escribe un
statement, se calcula al vuelo, igual que hacía FinanceSummaryView. El
endpoint /statements/ sí persiste (get_or_create) el período consultado para
dar histórico inspeccionable, pero eso vive en el ViewSet, no aquí.
"""

from calendar import monthrange
from datetime import date
from decimal import Decimal

from django.db.models import DecimalField, F, Sum
from django.db.models.functions import Coalesce

from animals.models import Animal
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from facilities.services import permitted_facility_ids, scope_to_permitted_facilities
from production.models import ProductionBatch

from .models import FinancialStatement, LossRecord, LoteCost, Purchase

_ZERO = Decimal("0")
_DEC = DecimalField(max_digits=16, decimal_places=2)

# Orden de detalle por nivel de plan. Semilla es el subconjunto base.
_LEVEL_BY_PLAN = {
    "trial": FinancialStatement.PlanLevel.SEMILLA,
    "semilla": FinancialStatement.PlanLevel.SEMILLA,
    "profesional": FinancialStatement.PlanLevel.PROFESIONAL,
    "enterprise": FinancialStatement.PlanLevel.ENTERPRISE,
}


_LEVEL_ORDER = {
    FinancialStatement.PlanLevel.SEMILLA: 0,
    FinancialStatement.PlanLevel.PROFESIONAL: 1,
    FinancialStatement.PlanLevel.ENTERPRISE: 2,
}


def plan_to_level(plan):
    """Mapea el plan del usuario al nivel de detalle del statement."""
    return _LEVEL_BY_PLAN.get(plan, FinancialStatement.PlanLevel.SEMILLA)


def tenant_plan_level(tenant):
    """
    Nivel de detalle canónico del tenant: el más alto entre sus usuarios activos.
    Estable sin importar qué usuario dispare la generación, así el statement
    persistido no depende de quién liste (un tenant se vende con un solo plan).
    """
    from accounts.models import User

    levels = [
        plan_to_level(plan)
        for plan in User.objects.filter(
            tenant=tenant, is_active=True
        ).values_list("plan", flat=True)
    ]
    if not levels:
        return FinancialStatement.PlanLevel.SEMILLA
    return max(levels, key=_LEVEL_ORDER.__getitem__)


def current_month_bounds(today=None):
    today = today or date.today()
    start = today.replace(day=1)
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return start, end


def _sum(qs, expr):
    return qs.aggregate(
        total=Coalesce(Sum(expr, output_field=_DEC), _ZERO, output_field=_DEC)
    )["total"]


def _scope(qs, facility, field="facility", user=None):
    """Acota un queryset a la sede pedida y a las que el usuario tiene permitidas.

    Son dos recortes distintos: `facility` es lo que pide el cliente y `user`
    es lo que le deja ver `UserFacilityPermission`. Se aplican los dos, así que
    pedir una sede ajena devuelve vacío en vez de datos de otra.
    """
    qs = scope_to_permitted_facilities(qs, user, field=field)
    return qs if facility is None else qs.filter(**{field: facility})


def build_statement_data(tenant, period_start, period_end, plan_level, facility=None, user=None):
    """
    Calcula todos los campos del P&L para el período. Solo puebla el detalle
    que corresponde al nivel; los campos de niveles superiores quedan en 0.
    Devuelve un dict listo para construir/serializar un FinancialStatement.

    Con `facility` cada fuente se acota a esa sede. Los registros sin sede
    asignada quedan fuera del P&L por sede y solo suman en el consolidado, así
    que la suma de las sedes no tiene por qué dar el consolidado mientras haya
    datos sin asignar.
    """
    is_pro = plan_level in (
        FinancialStatement.PlanLevel.PROFESIONAL,
        FinancialStatement.PlanLevel.ENTERPRISE,
    )
    is_enterprise = plan_level == FinancialStatement.PlanLevel.ENTERPRISE

    batches = _scope(
        ProductionBatch.objects.for_tenant(tenant).filter(
            date__range=(period_start, period_end), sale_price__isnull=False
        ),
        facility,
        user=user,
    )
    revenue_total = _sum(batches, F("quantity") * F("sale_price"))
    revenue_by_product = {
        row["product_type"]: str(row["total"])
        for row in batches.values("product_type").annotate(
            total=Coalesce(
                Sum(F("quantity") * F("sale_price"), output_field=_DEC),
                _ZERO,
                output_field=_DEC,
            )
        )
    }

    # La vacuna hereda la sede del animal: no tiene una propia (ver dashboard).
    vaccines = _scope(
        VaccineRecord.objects.for_tenant(tenant).filter(
            applied_at__date__range=(period_start, period_end)
        ),
        facility,
        field="animal__facility",
        user=user,
    )
    health_expenses = _sum(vaccines, "treatment_cost")

    # Patrimonio: valuación actual del stock, no acotada al período.
    inventory_value = _sum(
        _scope(Supply.objects.for_tenant(tenant), facility, user=user),
        F("quantity") * F("unit_cost"),
    )
    tools_value = _sum(
        _scope(Tool.objects.for_tenant(tenant), facility, user=user), "purchase_cost"
    )
    livestock_value = _sum(
        _scope(Animal.objects.for_tenant(tenant), facility, user=user), "purchase_price"
    )
    estimated_equity = inventory_value + tools_value + livestock_value

    data = {
        "period_start": period_start,
        "period_end": period_end,
        "plan_level": plan_level,
        "revenue_total": revenue_total,
        "revenue_by_product": revenue_by_product,
        "health_expenses": health_expenses,
        "inventory_value": inventory_value,
        "tools_value": tools_value,
        "livestock_value": livestock_value,
        "estimated_equity": estimated_equity,
        "supply_expenses": _ZERO,
        "production_costs": _ZERO,
        "tool_expenses": _ZERO,
        "fixed_costs": _ZERO,
        "variable_costs": _ZERO,
        "loss_total": _ZERO,
        "cost_structure": {},
    }

    if is_pro:
        # Compras del período (Purchase.total_amount) = gasto en insumos.
        purchases = _scope(
            Purchase.objects.for_tenant(tenant)
            .filter(date__range=(period_start, period_end))
            .exclude(status=Purchase.Status.CANCELADA),
            facility,
        )
        data["supply_expenses"] = _sum(purchases, "total_amount")
        data["production_costs"] = _sum(
            _scope(
                ProductionBatch.objects.for_tenant(tenant).filter(
                    date__range=(period_start, period_end), cost__isnull=False
                ),
                facility,
            ),
            "cost",
        )
        data["tool_expenses"] = _sum(
            _scope(
                Tool.objects.for_tenant(tenant).filter(
                    last_maintenance__range=(period_start, period_end),
                    maintenance_cost__isnull=False,
                ),
                facility,
            ),
            "maintenance_cost",
        )

    if is_enterprise:
        data["loss_total"] = _sum(
            _scope(
                LossRecord.objects.for_tenant(tenant).filter(
                    occurred_at__range=(period_start, period_end),
                    deleted_at__isnull=True,
                ),
                facility,
            ),
            "estimated_value",
        )
        # fixed_costs / variable_costs no tienen fuente de datos todavía
        # (no hay modelo de estructura de costos). Quedan en 0, editables a futuro.

    expenses_total = (
        data["health_expenses"]
        + data["supply_expenses"]
        + data["production_costs"]
        + data["tool_expenses"]
        + data["fixed_costs"]
        + data["variable_costs"]
        + data["loss_total"]
    )
    data["expenses_total"] = expenses_total
    data["net_profit"] = revenue_total - expenses_total
    return data


def generate_statement(
    tenant, period_start, period_end, plan_level, persist=False, facility=None, user=None
):
    """
    Construye el FinancialStatement del período. persist=False (default) lo
    devuelve sin guardar (uso on-demand del summary). persist=True hace
    update_or_create por (tenant, período, tipo) y actualiza los valores.

    Un statement acotado a una sede nunca se persiste: la tabla tiene una fila
    por (tenant, período) sin columna de sede, así que guardarlo pisaría el
    histórico consolidado con el de una sola sede.
    """
    if persist and facility is not None:
        raise ValueError(
            "Un statement por sede no se persiste: el histórico es consolidado."
        )
    # Mismo motivo para el recorte por permisos: lo que ve un usuario limitado
    # a una sede es un subconjunto, y persistirlo dejaría el histórico de la
    # empresa con las cifras de una sola sede.
    if persist and permitted_facility_ids(user) is not None:
        raise ValueError("Un statement acotado por permisos de sede no se persiste.")

    data = build_statement_data(
        tenant, period_start, period_end, plan_level, facility=facility, user=user
    )
    if not persist:
        return FinancialStatement(tenant=tenant, **data)

    defaults = {k: v for k, v in data.items() if k not in ("period_start", "period_end")}
    stmt, _created = FinancialStatement.objects.update_or_create(
        tenant=tenant,
        period_start=period_start,
        period_end=period_end,
        period_type=FinancialStatement.PeriodType.MENSUAL,
        defaults=defaults,
    )
    return stmt


# ── LoteCost: costo y margen por lote ──────────────────────────────────────


def _supplies_cost(batch):
    """Suma quantity × unit_cost de cada insumo en supplies_used (JSON)."""
    items = [item for item in (batch.supplies_used or []) if isinstance(item, dict)]

    # Resolve every referenced supply in one query instead of one per item. The
    # backfill in LoteCostViewSet.list calls this once per batch, so the old
    # per-item lookup made a single GET cost O(batches x supplies) queries.
    supply_ids = {item.get("supply_id") for item in items if item.get("supply_id")}
    unit_costs = {}
    if supply_ids:
        # Keys are normalised to str: the DB returns UUID objects while
        # supplies_used is JSON, where the id arrives as a string.
        unit_costs = {
            str(pk): cost
            for pk, cost in Supply.objects.for_tenant(batch.tenant)
            .filter(pk__in=supply_ids)
            .values_list("pk", "unit_cost")
        }

    total = _ZERO
    for item in items:
        try:
            qty = Decimal(str(item.get("quantity") or 0))
        except (TypeError, ValueError):
            continue
        supply_id = item.get("supply_id")
        unit_cost = unit_costs.get(str(supply_id)) if supply_id else None
        if unit_cost is None:
            unit_cost = item.get("unit_cost")
        if unit_cost is None:
            continue
        total += qty * Decimal(str(unit_cost))
    return total


def compute_lote_cost(batch):
    """Devuelve el dict de campos calculados para un ProductionBatch."""
    supplies_cost = _supplies_cost(batch)
    # health_cost queda en 0: no hay relación en el modelo entre VaccineRecord y
    # ProductionBatch (los animales se vacunan, los lotes se producen), así que no
    # se puede imputar costo de salud a un lote. Editable a futuro si se crea el vínculo.
    health_cost = _ZERO
    labor_cost = _ZERO  # sin tarifa por hora definida
    other_cost = _ZERO
    total_cost = supplies_cost + labor_cost + health_cost + other_cost

    revenue = _ZERO
    if batch.sale_price is not None and batch.quantity is not None:
        revenue = Decimal(str(batch.quantity)) * Decimal(str(batch.sale_price))

    margin = revenue - total_cost
    margin_pct = None
    if revenue > _ZERO:
        margin_pct = (margin / revenue * Decimal("100")).quantize(Decimal("0.01"))

    return {
        "supplies_cost": supplies_cost,
        "labor_cost": labor_cost,
        "health_cost": health_cost,
        "other_cost": other_cost,
        "total_cost": total_cost,
        "revenue": revenue,
        "margin": margin,
        "margin_pct": margin_pct,
        "is_over_budget": total_cost > revenue,
    }


def generate_lote_cost(batch):
    """update_or_create del LoteCost del batch. Devuelve (instance, previous_over)."""
    data = compute_lote_cost(batch)
    existing = LoteCost.objects.filter(batch=batch).first()
    previous_over = existing.is_over_budget if existing else False
    cost, _created = LoteCost.objects.update_or_create(
        batch=batch, defaults={"tenant": batch.tenant, **data}
    )
    return cost, previous_over
