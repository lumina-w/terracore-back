"""
Generación del P&L (FinancialStatement) a partir de datos operativos.

El summary usa esto on-demand (sin persistir): un GET nunca escribe un
statement, se calcula al vuelo, igual que hacía FinanceSummaryView. El
endpoint /statements/ sí persiste (update_or_create) el mes en curso del
histórico que se lista, el consolidado o el de una sede: ver
`statement_history_scope` y `refresh_current_statement`.
"""

from calendar import monthrange
from decimal import Decimal

from django.db.models import DecimalField, F, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from animals.models import Animal
from crops.models import Crop
from facilities.services import (
    permitted_facility_ids,
    resolve_facility,
    scope_to_permitted_facilities,
)
from finance import ledger
from finance.models import (
    Expense,
    FinancialStatement,
    LossRecord,
    LoteCost,
    Payment,
    Purchase,
    Sale,
)
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool, ToolMaintenance
from production.models import ProductionBatch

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
        "Ingresos del período",
        "Suma de las ventas registradas con fecha en el período, a su precio real "
        "(cantidad x precio unitario), más el valor de venta de los animales vendidos con "
        "fecha de salida en el período. El precio de venta de un lote es un estimado: no "
        "cuenta como ingreso.",
    ),
    (
        "gastos.animales",
        "semilla",
        "Compra de animales",
        "Suma del precio de compra de los animales cuya fecha de adquisición cae en el "
        "período. Un animal sin fecha de adquisición no cuenta. Un animal que nació en la "
        "finca y se registró con precio 0 no suma.",
    ),
    (
        "gastos.insumos",
        "semilla",
        "Insumos consumidos",
        "Insumos que salieron del stock en el período sin ir a un lote ni a un evento de "
        "salud, a su costo unitario. Comprarlos no es un gasto: es un pago, y lo que "
        "consume un lote entra en su costo.",
    ),
    (
        "gastos_salud_mes",
        "semilla",
        "Gastos de salud",
        "Suma del costo de los eventos de salud del período: los insumos consumidos más "
        "el costo extra escrito en cada evento.",
    ),
    (
        "gastos.salud",
        "semilla",
        "Gastos de salud",
        "Suma del costo de los eventos de salud del período: los insumos consumidos más "
        "el costo extra escrito en cada evento. Los honorarios y otros gastos ligados a un "
        "evento cuentan en su propia categoría, una sola vez.",
    ),
    (
        "gastos.cultivos",
        "semilla",
        "Gastos de cultivos",
        "Costo de siembra + costo de mantenimiento de los cultivos cuya fecha de siembra "
        "cae en el período. Se reconoce completo en el mes de siembra, aunque el ciclo "
        "dure más.",
    ),
    (
        "gastos.produccion",
        "semilla",
        "Costo de lo vendido",
        "Costo de las unidades vendidas en el período, al costo por unidad de su lote. "
        "El costo de un lote son los insumos que consumió, su costo adicional y los "
        "gastos ligados a él (por ejemplo, un jornal de cosecha).",
    ),
    (
        "gastos.personal",
        "semilla",
        "Gastos de personal",
        "Salarios, jornales y pagos a contratistas con fecha en el período que no están "
        "ligados a un lote. Las horas registradas no suman aparte: el pago ya cuenta aquí.",
    ),
    (
        "gastos.otros",
        "semilla",
        "Otros gastos",
        "Servicios veterinarios, diagnóstico, transporte, hospitalización y gastos "
        "generales con fecha en el período que no están ligados a un lote.",
    ),
    (
        "gastos.total",
        "semilla",
        "Total de gastos",
        {
            "semilla": (
                "Compra de animales + insumos + salud + cultivos + costo de lo vendido + "
                "personal + otros gastos."
            ),
            "profesional": (
                "Compra de animales + insumos + salud + cultivos + costo de lo vendido + "
                "personal + otros gastos + mantenimiento de herramientas + pérdidas."
            ),
            "enterprise": (
                "Compra de animales + insumos + salud + cultivos + costo de lo vendido + "
                "personal + otros gastos + mantenimiento de herramientas + pérdidas."
            ),
        },
    ),
    (
        "utilidad_estimada",
        "semilla",
        "Resultado de la operación",
        "Ingresos del período menos el total de gastos del período.",
    ),
    (
        "caja.cobros",
        "semilla",
        "Cobros",
        "Abonos y pagos recibidos de ventas con fecha en el período, más la venta de los "
        "animales que salieron en el período.",
    ),
    (
        "caja.pagos",
        "semilla",
        "Pagos",
        {
            "semilla": "Pagos de gastos con fecha en el período, parciales o totales.",
            "profesional": "Pagos de gastos y compras con fecha en el período, parciales o totales.",
        },
    ),
    (
        "caja.neto",
        "semilla",
        "Movimiento de caja",
        "Cobros menos pagos del período. No es el resultado: una venta sin cobrar suma al "
        "resultado y no a la caja.",
    ),
    (
        "saldos.por_cobrar",
        "semilla",
        "Por cobrar",
        "Lo que falta cobrar de las ventas hasta el último día del período.",
    ),
    (
        "saldos.por_pagar",
        "semilla",
        "Por pagar",
        {
            "semilla": "Lo que falta pagar de los gastos hasta el último día del período.",
            "profesional": (
                "Lo que falta pagar de los gastos y de las compras no canceladas hasta el último "
                "día del período."
            ),
        },
    ),
    (
        "valor_inventario",
        "semilla",
        "Valor del inventario",
        "Suma de cantidad x costo unitario de los insumos vigentes hoy, sin importar el mes.",
    ),
    (
        "valor_hato",
        "semilla",
        "Valor del hato",
        "Suma del precio de compra de los animales que siguen en el hato hoy. Los "
        "vendidos, muertos o dados de baja no cuentan. Sin importar el mes.",
    ),
    (
        "valor_herramientas",
        "profesional",
        "Valor de herramientas",
        "Suma del costo de adquisición de las herramientas vigentes hoy. Solo "
        "aplica en Profesional y Enterprise, que incluyen el módulo Herramientas.",
    ),
    (
        "valor_produccion",
        "semilla",
        "Producción en stock",
        "Costo de producción de las unidades disponibles hoy en lotes vigentes, "
        "al costo por unidad de cada lote. Sin importar el mes.",
    ),
    (
        "patrimonio_estimado",
        "semilla",
        "Patrimonio estimado",
        {
            "semilla": "Inventario + hato + producción en stock.",
            "profesional": "Inventario + hato + producción en stock + herramientas.",
        },
    ),
    (
        "horas_trabajadas",
        "semilla",
        "Horas registradas",
        "Suma de las horas trabajadas registradas en Producción y Salud Animal del período. "
        "Es un dato informativo: no suma aparte en gastos.",
    ),
    (
        "entradas_inventario",
        "semilla",
        "Entradas de inventario",
        "Valor de las entradas de insumos al stock en el período. Es un dato "
        "informativo: solo cuenta como gasto cuando el insumo se consume.",
    ),
    (
        "gastos.herramientas",
        "profesional",
        "Mantenimiento de herramientas",
        "Suma del costo de cada mantenimiento de herramientas registrado con fecha del mes.",
    ),
    (
        "perdidas",
        "profesional",
        "Pérdidas",
        "Suma del valor estimado de las pérdidas registradas con fecha del mes.",
    ),
    (
        "costos_fijos",
        "enterprise",
        "Costos fijos",
        "Lo que se paga aunque la producción cambie: salarios, gastos generales y "
        "mantenimiento de herramientas del mes. Es una parte del total de gastos, "
        "no se suma otra vez.",
    ),
    (
        "costos_variables",
        "enterprise",
        "Costos variables",
        "El resto de los gastos del mes, que suben o bajan con la producción "
        "(animales, cultivos, salud, insumos, lotes, jornales y servicios), sin "
        "las pérdidas. Es una parte del total de gastos, no se suma otra vez.",
    ),
)

_LEVEL_ORDER = {"semilla": 0, "profesional": 1, "enterprise": 2}


def summary_methodology(plan_level):
    """`{campo: {label, formula}}` de los valores que el plan muestra."""
    rank = _LEVEL_ORDER.get(plan_level, 0)
    return {
        key: {"label": label, "formula": _formula_for(formula, rank)}
        for key, min_level, label, formula in _METHODOLOGY
        if _LEVEL_ORDER[min_level] <= rank
    }


def _formula_for(formula, rank):
    """Un texto fijo, o `{nivel: texto}` cuando la regla cambia con el plan: se
    toma el del nivel más alto que no pase el del plan."""
    if isinstance(formula, str):
        return formula
    best = max((lvl for lvl in formula if _LEVEL_ORDER[lvl] <= rank), key=_LEVEL_ORDER.get)
    return formula[best]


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

    # Revenue: only registered sales, at their real price, in the month of
    # their date. The batch's `sale_price` is an estimate, never revenue.
    sales = _scope(
        _live(Sale, tenant).filter(date__range=(period_start, period_end), batch__isnull=False),
        facility,
        user,
    )
    production_revenue = _sum(sales, "total")
    revenue_by_product = {
        row["product"]: str(row["total_sum"])
        for row in sales.values("product").annotate(
            total_sum=Coalesce(Sum("total", output_field=_DEC), _ZERO, output_field=_DEC)
        )
    }

    # Ventas de animales: el valor de venta cuenta en el mes de la fecha de salida.
    animal_sales = _sum(
        _scope(
            _live(Animal, tenant).filter(
                exit_reason=Animal.ExitReason.VENTA,
                exited_at__range=(period_start, period_end),
            ),
            facility,
            user,
        ),
        "sale_value",
    )
    supply_sales = _sum(
        _scope(
            StockMovement.objects.for_tenant(tenant).filter(
                reason=StockMovement.StockReason.VENTA, sale_date__range=(period_start, period_end)
            ),
            facility,
            user,
            field="supply__facility",
        ),
        "sale_total",
    )
    tool_sales = _sum(
        _scope(
            _live(Tool, tenant).filter(
                exit_reason=Tool.ExitReason.VENTA, exited_at__range=(period_start, period_end)
            ),
            facility,
            user,
        ),
        "sale_value",
    )
    if animal_sales:
        revenue_by_product["animales"] = str(
            Decimal(revenue_by_product.get("animales", "0")) + animal_sales
        )
    if supply_sales:
        revenue_by_product["insumos"] = str(supply_sales)
    if tool_sales:
        revenue_by_product["herramientas"] = str(tool_sales)
    revenue_total = production_revenue + animal_sales + supply_sales + tool_sales

    # Compra de animales: el precio cuenta en el mes de la fecha de adquisición (el
    # animal que salió del hato también se compró). Sin fecha de adquisición no cuenta.
    animal_expenses = _sum(
        _scope(
            _live(Animal, tenant).filter(acquired_at__range=(period_start, period_end)),
            facility,
            user,
        ),
        "purchase_price",
    )

    # Cultivos: siembra + mantenimiento, completos en el mes de la fecha de siembra.
    crop_expenses = _sum(
        _scope(
            _live(Crop, tenant).filter(planting_date__range=(period_start, period_end)),
            facility,
            user,
        ),
        Coalesce("planting_cost", _ZERO, output_field=_DEC)
        + Coalesce("maintenance_cost", _ZERO, output_field=_DEC),
    )

    # Cost of sales: the batch cost of the units sold in the month. A batch's
    # supplies and linked expenses wait in its cost until it is sold.
    production_costs = ledger.cost_of_sales(sales)

    # Expenses not linked to a batch, in the month of their date.
    expenses = _scope(
        _live(Expense, tenant).filter(date__range=(period_start, period_end), batch__isnull=True),
        facility,
        user,
    )
    personnel_expenses = _sum(expenses.filter(category__in=Expense.PERSONNEL), "amount")
    other_expenses = _sum(expenses.exclude(category__in=Expense.PERSONNEL), "amount")

    # Health events take the facility the animal was in that day; the older
    # records without one fall back to the animal's.
    events = _live(VaccineRecord, tenant).filter(applied_at__date__range=(period_start, period_end))
    if facility is not None:
        events = events.filter(
            Q(facility=facility) | Q(facility__isnull=True, animal__facility=facility)
        )
    allowed = permitted_facility_ids(user)
    if allowed is not None:
        events = events.filter(
            Q(facility_id__in=allowed) | Q(facility__isnull=True, animal__facility_id__in=allowed)
        )
    health_expenses = ledger.health_expenses(events)

    # Supplies consumed outside a batch or a health event, at their unit cost.
    supply_expenses = ledger.consumption_expense(
        _scope(
            StockMovement.objects.for_tenant(tenant).filter(
                created_at__date__range=(period_start, period_end)
            ),
            facility,
            user,
            field="supply__facility",
        )
    )

    # Cash: collections minus payments of the month. An animal sold on exit is
    # collected on its exit date.
    payments = _scope(
        ledger.live_payments(
            Payment.objects.for_tenant(tenant).filter(date__range=(period_start, period_end))
        ),
        facility,
        user,
    )
    cash_in = (
        _sum(payments.filter(direction=Payment.Direction.COBRO), "amount")
        + animal_sales
        + supply_sales
        + tool_sales
    )
    cash_out = _sum(payments.filter(direction=Payment.Direction.PAGO), "amount")

    # Balances still owed at the end of the period.
    receivable = ledger.outstanding(
        _scope(_live(Sale, tenant).filter(date__lte=period_end), facility, user),
        "sale",
        "total",
        until=period_end,
    )
    payable = ledger.outstanding(
        _scope(_live(Expense, tenant).filter(date__lte=period_end), facility, user),
        "expense",
        "amount",
        until=period_end,
    ) + ledger.outstanding(
        ledger.payable_purchases(
            _scope(_live(Purchase, tenant).filter(date__lte=period_end), facility, user)
        ),
        "purchase",
        "total_amount",
        until=period_end,
    )

    # Patrimonio: valuación actual del stock, no acotada al período.
    inventory_value = _sum(
        _scope(_live(Supply, tenant), facility, user),
        F("quantity") * F("unit_cost"),
    )
    # Semilla no incluye el módulo Herramientas: su valor no aplica y no suma al
    # patrimonio (aunque queden filas de un plan anterior).
    tools_value = (
        _sum(
            _scope(_live(Tool, tenant).filter(exit_reason__isnull=True), facility, user),
            "purchase_cost",
        )
        if tools_apply(plan_level)
        else _ZERO
    )
    # Solo los animales que siguen en el hato: ni vendidos o dados de baja (salida) ni
    # fallecidos.
    livestock_value = _sum(
        _scope(
            _live(Animal, tenant).filter(Animal.in_herd_q()),
            facility,
            user,
        ),
        "purchase_price",
    )
    # Same definition as the summary's `patrimonio_estimado` (see `_METHODOLOGY`):
    # the persisted row and `/finance/summary/` must report the same equity.
    production_stock_value = _production_stock_value(
        _scope(_live(ProductionBatch, tenant), facility, user)
    )
    estimated_equity = inventory_value + tools_value + livestock_value + production_stock_value

    data = {
        "period_start": period_start,
        "period_end": period_end,
        "plan_level": plan_level,
        "revenue_total": revenue_total,
        "revenue_by_product": revenue_by_product,
        "animal_sales": animal_sales,
        "animal_expenses": animal_expenses,
        "crop_expenses": crop_expenses,
        "health_expenses": health_expenses,
        "inventory_value": inventory_value,
        "tools_value": tools_value,
        "livestock_value": livestock_value,
        "estimated_equity": estimated_equity,
        "supply_expenses": supply_expenses,
        "production_costs": production_costs,
        "personnel_expenses": personnel_expenses,
        "other_expenses": other_expenses,
        "cash_in": cash_in,
        "cash_out": cash_out,
        "receivable": receivable,
        "payable": payable,
        "tool_expenses": _ZERO,
        "fixed_costs": _ZERO,
        "variable_costs": _ZERO,
        "loss_total": _ZERO,
        "cost_structure": {},
    }

    if is_pro:
        # Every maintenance counts in the period it happened, not only a tool's last one.
        data["tool_expenses"] = _sum(
            _scope(
                _live(ToolMaintenance, tenant).filter(
                    date__range=(period_start, period_end),
                    tool__deleted_at__isnull=True,
                ),
                facility,
                user,
                field="tool__facility",
            ),
            "cost",
        )

    if is_pro:
        data["loss_total"] = _sum(
            _scope(
                _live(LossRecord, tenant).filter(occurred_at__range=(period_start, period_end)),
                facility,
                user,
            ),
            "estimated_value",
        )
    if is_enterprise:
        salaries = _sum(expenses.filter(category=Expense.Category.SALARIO), "amount")
        general = _sum(expenses.filter(category=Expense.Category.GENERAL), "amount")
        # Strings: it is stored in a JSONField, which does not take Decimal.
        data["cost_structure"] = {
            "salarios": str(salaries),
            "gastos_generales": str(general),
            "mantenimiento_herramientas": str(data["tool_expenses"]),
        }
        data["fixed_costs"] = salaries + general + data["tool_expenses"]

    expenses_total = (
        data["animal_expenses"]
        + data["crop_expenses"]
        + data["health_expenses"]
        + data["supply_expenses"]
        + data["production_costs"]
        + data["personnel_expenses"]
        + data["other_expenses"]
        + data["tool_expenses"]
        + data["loss_total"]
    )
    data["expenses_total"] = expenses_total
    if is_enterprise:
        # Fixed and variable split the expenses (losses apart); they are not added again.
        data["variable_costs"] = expenses_total - data["fixed_costs"] - data["loss_total"]
    data["net_profit"] = revenue_total - expenses_total
    return data


def _production_stock_value(batches):
    """Production cost of the units still available today in the given batches."""
    value = _ZERO
    for batch in batches:
        if (batch.quantity or 0) <= 0:
            continue
        avail = ledger.available_quantity(batch)
        if avail > 0:
            value += avail * ledger.batch_unit_cost(batch)
    return ledger.money(value)


def summary_extra_metrics(tenant, period_start, period_end, facility=None, user=None):
    """Métricas adicionales del Resumen para Semilla que no alteran el P&L persistido."""
    batches = _scope(_live(ProductionBatch, tenant), facility, user)
    production_stock_value = _production_stock_value(batches)

    production_hours = _sum(
        batches.filter(date__range=(period_start, period_end)),
        "hours_worked",
    )
    health_events = _live(VaccineRecord, tenant).filter(
        applied_at__date__range=(period_start, period_end)
    )
    if facility is not None:
        health_events = health_events.filter(
            Q(facility=facility) | Q(facility__isnull=True, animal__facility=facility)
        )
    allowed = permitted_facility_ids(user)
    if allowed is not None:
        health_events = health_events.filter(
            Q(facility_id__in=allowed) | Q(facility__isnull=True, animal__facility_id__in=allowed)
        )
    # Both operational modules are the source of work: manual finance logs are
    # reconciliation records and must not be added here a second time.
    hours_worked = production_hours + _sum(health_events, "hours_worked")

    inventory_entries = _sum(
        _scope(
            StockMovement.objects.for_tenant(tenant).filter(
                tipo=StockMovement.Tipo.ENTRADA,
                supply__deleted_at__isnull=True,
                created_at__date__range=(period_start, period_end),
            ),
            facility,
            user,
            field="supply__facility",
        ),
        F("cantidad")
        * Coalesce("unit_cost", "applied_unit_cost", "supply__unit_cost", _ZERO, output_field=_DEC),
    )

    return {
        "valor_produccion": ledger.money(production_stock_value),
        "horas_trabajadas": hours_worked,
        "entradas_inventario": ledger.money(inventory_entries),
    }


def generate_statement(
    tenant, period_start, period_end, plan_level, persist=False, facility=None, user=None
):
    """
    Construye el FinancialStatement del período. persist=False (default) lo
    devuelve sin guardar (uso on-demand del summary y de los rangos).
    persist=True hace update_or_create por (tenant, sede, período, tipo) y
    actualiza los valores.

    `facility` decide de quién es la fila que se guarda: sin sede es el
    consolidado de la empresa y con sede, el histórico de esa sede. Cada llamada
    toca solo la suya: la del consolidado nunca escribe una fila de sede y la de
    una sede nunca escribe el consolidado ni la de otra sede.

    Un statement que se persiste se calcula siempre con la sede (o la empresa)
    entera a la vista, nunca recortado por los permisos de quien lo pide: la fila
    la leen después todos los que pueden ver esa sede. Por eso al persistir no se
    aplica el recorte de `user`; quien llama comprueba antes que el usuario puede
    ver ese histórico (`statement_history_scope`).
    """
    # Segunda barrera, por si quien llama se saltó el permiso: nunca se guarda un
    # histórico a nombre de un usuario que no lo puede ver (el consolidado para
    # uno acotado a sedes, o una sede que no es de las suyas). Falla cerrado.
    if persist:
        permitted = permitted_facility_ids(user)
        if permitted is not None and (facility is None or facility.pk not in permitted):
            raise ValueError("No se persiste un histórico que el usuario no puede ver.")

    data = build_statement_data(
        tenant,
        period_start,
        period_end,
        plan_level,
        facility=facility,
        user=None if persist else user,
    )
    if not persist:
        return FinancialStatement(tenant=tenant, facility=facility, **data)

    defaults = {k: v for k, v in data.items() if k not in ("period_start", "period_end")}
    stmt, _created = FinancialStatement.objects.update_or_create(
        tenant=tenant,
        facility=facility,
        period_start=period_start,
        period_end=period_end,
        period_type=FinancialStatement.PeriodType.MENSUAL,
        defaults=defaults,
    )
    return stmt


# ── Histórico: consolidado o por sede ──────────────────────────────────────

# Mismo texto para el listado, el detalle y el rango: es la misma regla, y quien
# la recibe en /statements/{id}/ necesita la misma salida que en el listado.
STATEMENTS_SCOPED_USER_DENIED = (
    "El histórico consolidado es de toda la empresa y tu usuario está limitado "
    "a ciertas sedes. Usa ?facility= con una de tus sedes para ver su histórico."
)

STATEMENTS_FACILITY_NOT_PERMITTED = (
    "No tienes acceso al histórico de esta sede. Usa ?facility= con una de tus sedes."
)


def statement_history_scope(tenant, user, params):
    """De quién es el histórico que pide el request: `None` es el consolidado y
    una `Facility`, el de esa sede. Es el permiso del listado, del detalle con
    `?facility=` y del rango, y va antes de calcular o guardar nada.

    - `?facility=` se valida contra el tenant (`resolve_facility`: una sede
      desconocida, de otro tenant o eliminada es un 400).
    - Sin sede se pide el consolidado, que un usuario acotado a sedes no recibe
      (403): incluye sedes que no le corresponden y los registros sin sede.
    - Con sede, un usuario acotado tiene que tenerla entre las suyas (403 si no).
      Uno acotado sin ninguna sede (`set()`) no pasa por ninguna.
    """
    facility = resolve_facility(tenant, params)
    permitted = permitted_facility_ids(user)
    if facility is None:
        if permitted is not None:
            raise PermissionDenied(STATEMENTS_SCOPED_USER_DENIED)
        return None
    if permitted is not None and facility.pk not in permitted:
        raise PermissionDenied(STATEMENTS_FACILITY_NOT_PERMITTED)
    return facility


def statement_history_rows(tenant, facility):
    """Filas persistidas de un histórico y solo de ese: las del consolidado
    (`facility IS NULL`) o las de una sede, nunca mezcladas."""
    rows = FinancialStatement.objects.for_tenant(tenant)
    if facility is None:
        return rows.filter(facility__isnull=True)
    return rows.filter(facility=facility)


def refresh_current_statement(tenant, user, facility):
    """Genera o actualiza la fila del mes en curso del histórico que se va a
    listar. Es lo que hace que el histórico de una sede empiece el mes en que se
    lista por primera vez, igual que siempre pasó con el consolidado; los meses
    anteriores existen solo si se listaron mientras eran el mes en curso.

    `facility` viene de `statement_history_scope`, que ya comprobó el permiso de
    `user`. La fila se calcula con la sede entera a la vista, sin su recorte.
    """
    period_start, period_end = current_month_bounds()
    return generate_statement(
        tenant,
        period_start,
        period_end,
        tenant_plan_level(tenant),
        persist=True,
        facility=facility,
        user=user,
    )


def readable_statements(tenant, user):
    """Filas que el usuario puede leer por id, sin `?facility=`.

    Sin restricción de sedes: el consolidado y el histórico de cada sede vigente.
    Acotado a sedes: solo el histórico de las suyas, nunca el consolidado. Una
    sede eliminada (borrado suave) no se lee, igual que `?facility=` la da por
    no encontrada; sus filas quedan guardadas.
    """
    rows = FinancialStatement.objects.for_tenant(tenant)
    permitted = permitted_facility_ids(user)
    if permitted is None:
        return rows.filter(Q(facility__isnull=True) | Q(facility__deleted_at__isnull=True))
    return rows.filter(facility__in=permitted, facility__deleted_at__isnull=True)


def deny_unreadable_statement(user):
    """Qué recibe quien pide por id, sin `?facility=`, una fila que no está entre
    las que puede leer. A un usuario acotado a sedes se le responde el mismo 403
    que en el listado, sea la fila el consolidado, la de otra sede o no exista:
    es la regla de siempre para él y no le dice cuál de las tres es. Para el
    resto no hace nada y el detalle responde su 404."""
    if permitted_facility_ids(user) is not None:
        raise PermissionDenied(STATEMENTS_SCOPED_USER_DENIED)


# ── LoteCost: costo y margen por lote ──────────────────────────────────────


def _supplies_cost(batch):
    """Suma quantity × unit_cost de cada insumo en supplies_used (JSON), al costo
    aplicado al consumir (`unit_cost` de la línea) o, en líneas anteriores, al
    costo actual del insumo."""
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
        # The cost frozen on the line when it was consumed wins; the supply's
        # current cost only prices a line saved before costs were frozen.
        supply_id = item.get("supply_id")
        unit_cost = item.get("unit_cost")
        if unit_cost is None and supply_id:
            unit_cost = unit_costs.get(str(supply_id))
        if unit_cost is None:
            continue
        total += qty * Decimal(str(unit_cost))
    return total


def compute_lote_cost(batch):
    """Devuelve el dict de campos calculados para un ProductionBatch.

    Batch cost = supplies consumed + the expenses linked to it (personnel in
    `labor_cost`, the rest plus `batch.cost` in `other_cost`). Revenue is what
    its sales brought in; until something is sold, the projected price
    (`sale_price`) stands in so the over-budget alert still has a reference.
    """
    from finance.ledger import batch_expenses

    supplies_cost = _supplies_cost(batch)
    # Sin vínculo entre un evento de salud y un lote: los animales se atienden,
    # los lotes se producen.
    health_cost = _ZERO
    linked_personnel, linked_other = batch_expenses(batch) if batch.pk else (_ZERO, _ZERO)
    labor_cost = linked_personnel
    other_cost = (Decimal(str(batch.cost)) if batch.cost is not None else _ZERO) + linked_other
    total_cost = supplies_cost + labor_cost + health_cost + other_cost

    revenue = _ZERO
    if batch.pk:
        revenue = _sum(batch.sales.filter(deleted_at__isnull=True), "total")
    if not revenue and batch.sale_price is not None and batch.quantity is not None:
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


# ── Rentabilidad por cultivo ───────────────────────────────────────────────


def crop_profitability(tenant, facility=None, user=None):
    """Una fila por cultivo vigente: lo que dejó el cultivo menos lo que costó.

    - `ingresos`: las ventas registradas de los lotes de producción vigentes que
      apuntan al cultivo (`ProductionBatch.crop`), de toda la vida del cultivo.
    - `costos`: costo de siembra + costo de mantenimiento + insumos consumidos en esos
      lotes (`supplies_used`, a su costo unitario). Los insumos son un costo
      asignado al cultivo para esta cuenta, no un gasto nuevo: ya se gastaron al
      entrar al stock. El `cost` de los lotes no entra: es del lote, no del cultivo.
    - `utilidad` = ingresos - costos; `margen_pct` = utilidad / ingresos, o `None` si
      no hay ingresos.
    """
    crops = list(_scope(_live(Crop, tenant), facility, user).order_by("-planting_date", "code"))
    batches_by_crop = {}
    batches = _scope(
        _live(ProductionBatch, tenant).filter(crop_id__in=[c.pk for c in crops]),
        facility,
        user,
    )
    for batch in batches:
        batches_by_crop.setdefault(batch.crop_id, []).append(batch)

    # Revenue: the registered sales of the crop's batches, at their real price.
    sales_by_batch = {
        row["batch_id"]: row["t"]
        for row in _scope(
            _live(Sale, tenant).filter(batch__crop_id__in=[c.pk for c in crops]),
            facility,
            user,
        )
        .values("batch_id")
        .annotate(t=Sum("total"))
    }
    rows = []
    for crop in crops:
        linked = batches_by_crop.get(crop.pk, [])
        revenue = _ZERO
        supplies = _ZERO
        for batch in linked:
            revenue += sales_by_batch.get(batch.pk) or _ZERO
            supplies += _supplies_cost(batch)
        planting = crop.planting_cost or _ZERO
        maintenance = crop.maintenance_cost or _ZERO
        costs = planting + maintenance + supplies
        profit = revenue - costs
        margin_pct = None
        if revenue > _ZERO:
            margin_pct = (profit / revenue * Decimal("100")).quantize(Decimal("0.01"))
        rows.append(
            {
                "crop": crop,
                "batches": len(linked),
                "revenue": revenue,
                "planting_cost": planting,
                "maintenance_cost": maintenance,
                "supplies_cost": supplies,
                "total_cost": costs,
                "profit": profit,
                "margin_pct": margin_pct,
            }
        )
    return rows


# ── Rentabilidad por animal ───────────────────────────────────────────────


def animal_profitability(tenant, facility=None, user=None):
    """Una fila por animal vendido, con sus costos de compra y salud.

    La producción del animal y su alimentación no entran: esos registros no se
    vinculan a un animal individual. Es el mismo contrato que usa el cálculo
    local para mantener disponibles las cifras fuera de línea.
    """
    animals = (
        _scope(_live(Animal, tenant), facility, user)
        .filter(exit_reason=Animal.ExitReason.VENTA)
        .order_by("-exited_at", "code")
    )
    events = list(
        _live(VaccineRecord, tenant).filter(animal_id__in=[animal.pk for animal in animals])
    )
    event_costs = ledger.health_event_costs(events)
    health_by_animal = {}
    for event in events:
        health_by_animal[event.animal_id] = (
            health_by_animal.get(event.animal_id, _ZERO) + event_costs[event.pk]["direct"]
        )
    rows = []
    for animal in animals:
        revenue = animal.sale_value or _ZERO
        purchase = animal.purchase_price or _ZERO
        health = health_by_animal.get(animal.pk, _ZERO)
        total = purchase + health
        profit = revenue - total
        rows.append(
            {
                "animal": animal,
                "revenue": revenue,
                "purchase_cost": purchase,
                "health_cost": health,
                "total_cost": total,
                "profit": profit,
                "margin_pct": (
                    (profit / revenue * Decimal("100")).quantize(Decimal("0.01"))
                    if revenue > _ZERO
                    else None
                ),
            }
        )
    return rows
