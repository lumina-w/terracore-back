"""
Generación del P&L (FinancialStatement) a partir de datos operativos.

El summary usa esto on-demand (sin persistir): un GET nunca escribe un
statement, se calcula al vuelo, igual que hacía FinanceSummaryView. El
endpoint /statements/ sí persiste (get_or_create) el período consultado para
dar histórico inspeccionable, pero eso vive en el ViewSet, no aquí.
"""

from calendar import monthrange
from decimal import Decimal

from django.db.models import DecimalField, F, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from animals.models import Animal
from facilities.services import permitted_facility_ids, scope_to_permitted_facilities
from health.models import VaccineRecord
from inventory.models import Supply, Tool
from production.models import ProductionBatch

from .models import FinancialStatement, LossRecord, LoteCost, Purchase

_ZERO = Decimal("0")
_DEC = DecimalField(max_digits=16, decimal_places=2)

# Orden de detalle por nivel de plan. Semilla es el subconjunto base.
# `Tenant.plan` no tiene valor `trial`, así que no hace falta mapearlo aquí.
_LEVEL_BY_PLAN = {
    "semilla": FinancialStatement.PlanLevel.SEMILLA,
    "profesional": FinancialStatement.PlanLevel.PROFESIONAL,
    "enterprise": FinancialStatement.PlanLevel.ENTERPRISE,
}


def plan_to_level(plan):
    """Mapea el plan del tenant al nivel de detalle del statement."""
    return _LEVEL_BY_PLAN.get(plan, FinancialStatement.PlanLevel.SEMILLA)


def tools_apply(plan_level):
    """El valor de herramientas solo existe donde el plan abre el módulo."""
    return plan_level != FinancialStatement.PlanLevel.SEMILLA


# Cómo se obtiene cada valor del resumen, por campo y con el nivel mínimo en que
# aparece. `GET /finance/summary/` lo publica en `calculo` (solo lo que aplica al
# plan) para que el cliente explique cada cifra sin duplicar las reglas.
_METHODOLOGY = (
    (
        "ingresos_mes",
        "semilla",
        "Ingresos del mes",
        "Suma de cantidad x precio de venta de los lotes de producción del mes "
        "que tienen precio de venta. Los lotes sin precio no suman.",
    ),
    (
        "gastos_salud_mes",
        "semilla",
        "Gastos de salud",
        "Suma del costo de tratamiento de los registros de vacunación aplicados en el mes.",
    ),
    (
        "utilidad_estimada",
        "semilla",
        "Utilidad estimada",
        "Ingresos del mes menos los gastos que tu plan calcula: en Semilla solo "
        "los de salud; en Profesional suma insumos, producción y mantenimiento "
        "de herramientas; en Enterprise suma además las pérdidas.",
    ),
    (
        "valor_inventario",
        "semilla",
        "Valor del inventario",
        "Suma de cantidad x costo unitario de los insumos vigentes hoy, sin " "importar el mes.",
    ),
    (
        "valor_hato",
        "semilla",
        "Valor del hato",
        "Suma del precio de compra de los animales vigentes hoy, sin importar el mes.",
    ),
    (
        "valor_herramientas",
        "profesional",
        "Valor de herramientas",
        "Suma del costo de adquisición de las herramientas vigentes hoy. Solo "
        "aplica en Profesional y Enterprise, que incluyen el módulo Herramientas.",
    ),
    (
        "patrimonio_estimado",
        "semilla",
        "Patrimonio estimado",
        "Inventario + hato + herramientas (esta última solo si tu plan incluye " "Herramientas).",
    ),
    (
        "gastos.insumos",
        "profesional",
        "Gasto en insumos",
        "Total de las compras del mes, sin contar las canceladas.",
    ),
    (
        "gastos.produccion",
        "profesional",
        "Costos de producción",
        "Suma del costo registrado en los lotes de producción del mes.",
    ),
    (
        "gastos.herramientas",
        "profesional",
        "Mantenimiento de herramientas",
        "Suma del costo de mantenimiento de las herramientas cuyo último "
        "mantenimiento fue en el mes.",
    ),
    (
        "gastos.total",
        "profesional",
        "Total de gastos",
        "Salud + insumos + producción + mantenimiento de herramientas.",
    ),
    (
        "perdidas",
        "enterprise",
        "Pérdidas",
        "Suma del valor estimado de las pérdidas registradas con fecha del mes.",
    ),
    (
        "costos_fijos",
        "enterprise",
        "Costos fijos",
        "Todavía no hay una fuente de datos para costos fijos: se muestra en 0.",
    ),
    (
        "costos_variables",
        "enterprise",
        "Costos variables",
        "Todavía no hay una fuente de datos para costos variables: se muestra en 0.",
    ),
)

_LEVEL_ORDER = {"semilla": 0, "profesional": 1, "enterprise": 2}


def summary_methodology(plan_level):
    """`{campo: {label, formula}}` de los valores que el plan muestra."""
    rank = _LEVEL_ORDER.get(plan_level, 0)
    return {
        key: {"label": label, "formula": formula}
        for key, min_level, label, formula in _METHODOLOGY
        if _LEVEL_ORDER[min_level] <= rank
    }


def tenant_plan_level(tenant):
    """Nivel de detalle canónico del tenant, según `Tenant.plan` (única fuente)."""
    return plan_to_level(tenant.plan)


# Nombres de mes propios: `strftime("%B")` depende del locale del contenedor, que
# no es el español, y sacaba "September 2026" en el resumen.
_MONTH_NAMES_ES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


def current_month_bounds(today=None):
    """Primer y último día del mes de `today`; por defecto, el de hoy en la zona
    del proyecto (`settings.TIME_ZONE`, America/Bogota) y no la del contenedor:
    cerca de la medianoche UTC el mes de Colombia todavía es el anterior."""
    today = today or timezone.localdate()
    start = today.replace(day=1)
    end = today.replace(day=monthrange(today.year, today.month)[1])
    return start, end


def month_label(day):
    """Mes en español para mostrar, en minúscula como se escribe: "septiembre 2026"."""
    return f"{_MONTH_NAMES_ES[day.month - 1]} {day.year}"


def _sum(qs, expr):
    return qs.aggregate(total=Coalesce(Sum(expr, output_field=_DEC), _ZERO, output_field=_DEC))[
        "total"
    ]


def _scope(qs, facility, user, field="facility"):
    """Acota un queryset a la sede pedida y a las que el usuario tiene permitidas.

    Son dos recortes distintos: `facility` es lo que pide el cliente y `user`
    es lo que le deja ver `UserFacilityPermission`. Se aplican los dos, así que
    pedir una sede ajena devuelve vacío en vez de datos de otra. `user` es
    obligatorio a propósito: con un valor por defecto, un bloque que lo olvidaba
    le servía el consolidado del tenant a un usuario acotado a una sede.
    """
    qs = scope_to_permitted_facilities(qs, user, field=field)
    return qs if facility is None else qs.filter(**{field: facility})


def _live(model, tenant):
    """Registros vigentes del tenant: lo borrado (suave) no cuenta en el P&L."""
    return model.objects.for_tenant(tenant).filter(deleted_at__isnull=True)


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
        _live(ProductionBatch, tenant).filter(
            date__range=(period_start, period_end), sale_price__isnull=False
        ),
        facility,
        user,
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
        _live(VaccineRecord, tenant).filter(applied_at__date__range=(period_start, period_end)),
        facility,
        user,
        field="animal__facility",
    )
    health_expenses = _sum(vaccines, "treatment_cost")

    # Patrimonio: valuación actual del stock, no acotada al período.
    inventory_value = _sum(
        _scope(_live(Supply, tenant), facility, user),
        F("quantity") * F("unit_cost"),
    )
    # Semilla no incluye el módulo Herramientas: su valor no aplica y no suma al
    # patrimonio (aunque queden filas de un plan anterior).
    tools_value = (
        _sum(_scope(_live(Tool, tenant), facility, user), "purchase_cost")
        if tools_apply(plan_level)
        else _ZERO
    )
    livestock_value = _sum(_scope(_live(Animal, tenant), facility, user), "purchase_price")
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
            _live(Purchase, tenant)
            .filter(date__range=(period_start, period_end))
            .exclude(status=Purchase.Status.CANCELADA),
            facility,
            user,
        )
        data["supply_expenses"] = _sum(purchases, "total_amount")
        data["production_costs"] = _sum(
            _scope(
                _live(ProductionBatch, tenant).filter(
                    date__range=(period_start, period_end), cost__isnull=False
                ),
                facility,
                user,
            ),
            "cost",
        )
        data["tool_expenses"] = _sum(
            _scope(
                _live(Tool, tenant).filter(
                    last_maintenance__range=(period_start, period_end),
                    maintenance_cost__isnull=False,
                ),
                facility,
                user,
            ),
            "maintenance_cost",
        )

    if is_enterprise:
        data["loss_total"] = _sum(
            _scope(
                _live(LossRecord, tenant).filter(occurred_at__range=(period_start, period_end)),
                facility,
                user,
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
        raise ValueError("Un statement por sede no se persiste: el histórico es consolidado.")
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
        except TypeError, ValueError:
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
