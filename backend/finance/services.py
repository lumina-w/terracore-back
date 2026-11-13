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

from django.db.models import Case, DecimalField, F, Q, Sum, When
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
from health.models import VaccineRecord
from inventory.models import StockMovement, Supply, Tool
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
        "Suma de dos partes. Producción: cantidad x precio de venta de los lotes del mes "
        "(un lote con precio 0 no suma). Animales: el valor de venta de los animales "
        "vendidos con fecha de salida en el mes.",
    ),
    (
        "gastos.animales",
        "semilla",
        "Compra de animales",
        "Suma del precio de compra de los animales cuya fecha de adquisición cae en el "
        "mes. Un animal sin fecha de adquisición no cuenta. Un animal que nació en la "
        "finca y se registró con precio 0 no suma.",
    ),
    (
        "gastos.insumos",
        "semilla",
        "Gasto en insumos",
        {
            "semilla": (
                "Lo que pagaste cuando entró stock: cantidad x costo unitario del insumo "
                "al crearlo (inventario inicial) y en cada entrada posterior, en el mes "
                "en que se registró. Gastar o consumir el insumo en un lote o una vacuna "
                "no lo vuelve a contar. Una entrada se devuelve restando si la inviertes."
            ),
            "profesional": (
                "Total de las compras del mes, sin contar las canceladas. Las entradas de "
                "stock no se suman aparte para no contar dos veces lo mismo que compraste."
            ),
        },
    ),
    (
        "gastos_salud_mes",
        "semilla",
        "Gastos de salud",
        "Suma del costo de tratamiento de los registros de vacunación aplicados en el mes.",
    ),
    (
        "gastos.salud",
        "semilla",
        "Gastos de salud",
        "Suma del costo de tratamiento de los registros de vacunación aplicados en el mes. "
        "Si usaste un insumo del inventario, no repitas su costo aquí: ya se contó al "
        "entrar el stock.",
    ),
    (
        "gastos.cultivos",
        "semilla",
        "Gastos de cultivos",
        "Costo de siembra + costo de mantenimiento de los cultivos cuya fecha de siembra "
        "cae en el mes. Se reconoce completo en el mes de siembra, aunque el ciclo dure más.",
    ),
    (
        "gastos.produccion",
        "semilla",
        "Costos de producción",
        "Suma del costo adicional registrado en los lotes de producción del mes (sin los "
        "insumos, que ya se contaron al entrar el stock). Un lote con costo 0 no suma.",
    ),
    (
        "gastos.total",
        "semilla",
        "Total de gastos",
        {
            "semilla": "Compra de animales + insumos + salud + cultivos + producción.",
            "profesional": (
                "Compra de animales + insumos + salud + cultivos + producción + "
                "mantenimiento de herramientas."
            ),
            "enterprise": (
                "Compra de animales + insumos + salud + cultivos + producción + "
                "mantenimiento de herramientas + pérdidas."
            ),
        },
    ),
    (
        "utilidad_estimada",
        "semilla",
        "Utilidad estimada",
        "Ingresos del mes menos el total de gastos del mes.",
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
        "patrimonio_estimado",
        "semilla",
        "Patrimonio estimado",
        "Inventario + hato + herramientas (esta última solo si tu plan incluye " "Herramientas).",
    ),
    (
        "gastos.herramientas",
        "profesional",
        "Mantenimiento de herramientas",
        "Suma del costo de mantenimiento de las herramientas cuyo último "
        "mantenimiento fue en el mes.",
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


def _stock_entry_expenses(tenant, period_start, period_end, facility, user):
    """Gasto en insumos de Semilla: lo pagado cuando entra stock.

    Cada movimiento con `unit_cost` es dinero: una entrada (inventario inicial,
    reposición) suma `cantidad x unit_cost` en el mes en que se registró, y la
    inversión de una entrada con costo (salida con `unit_cost`) lo resta. Consumir el
    insumo en un lote o una vacuna es una salida sin costo: no vuelve a ser gasto.
    Un insumo borrado (suave) deja de contar, como en el resto del P&L.
    """
    amount = F("cantidad") * F("unit_cost")
    movements = _scope(
        StockMovement.objects.for_tenant(tenant).filter(
            supply__deleted_at__isnull=True,
            unit_cost__isnull=False,
            created_at__date__range=(period_start, period_end),
        ),
        facility,
        user,
        field="supply__facility",
    )
    signed = Case(
        When(tipo=StockMovement.Tipo.ENTRADA, then=amount),
        When(tipo=StockMovement.Tipo.SALIDA, then=-amount),
        default=_ZERO,
        output_field=_DEC,
    )
    return _sum(movements, signed)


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
    production_revenue = _sum(batches, F("quantity") * F("sale_price"))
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
    if animal_sales:
        revenue_by_product["animales"] = str(animal_sales)
    revenue_total = production_revenue + animal_sales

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

    # Costos de producción: el costo adicional de los lotes del mes (los insumos ya
    # se gastaron al entrar al stock). Cuenta desde Semilla.
    production_costs = _sum(
        _scope(
            _live(ProductionBatch, tenant).filter(
                date__range=(period_start, period_end), cost__isnull=False
            ),
            facility,
            user,
        ),
        "cost",
    )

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
    estimated_equity = inventory_value + tools_value + livestock_value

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
        "supply_expenses": _stock_entry_expenses(tenant, period_start, period_end, facility, user),
        "production_costs": production_costs,
        "tool_expenses": _ZERO,
        "fixed_costs": _ZERO,
        "variable_costs": _ZERO,
        "loss_total": _ZERO,
        "cost_structure": {},
    }

    if is_pro:
        # En Profesional+ el gasto en insumos son las compras del período
        # (Purchase.total_amount): las entradas de stock no se suman aparte para no
        # contar dos veces lo mismo.
        purchases = _scope(
            _live(Purchase, tenant)
            .filter(date__range=(period_start, period_end))
            .exclude(status=Purchase.Status.CANCELADA),
            facility,
            user,
        )
        data["supply_expenses"] = _sum(purchases, "total_amount")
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
        data["animal_expenses"]
        + data["crop_expenses"]
        + data["health_expenses"]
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
    labor_cost = _ZERO  # sin tarifa por hora definida: `hours_worked` es solo informativo
    # El costo adicional que se escribe en el lote (`batch.cost`: mano de obra,
    # transporte...) va en `other_cost`; los insumos van en `supplies_cost`. Es la
    # misma base que el P&L (`production_costs`) más el consumo de insumos, que el
    # P&L ya gastó al entrar el stock.
    other_cost = Decimal(str(batch.cost)) if batch.cost is not None else _ZERO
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


# ── Rentabilidad por cultivo ───────────────────────────────────────────────


def crop_profitability(tenant, facility=None, user=None):
    """Una fila por cultivo vigente: lo que dejó el cultivo menos lo que costó.

    - `ingresos`: cantidad x precio de venta de los lotes de producción vigentes que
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
    batches = _live(ProductionBatch, tenant).filter(crop_id__in=[c.pk for c in crops])
    for batch in batches:
        batches_by_crop.setdefault(batch.crop_id, []).append(batch)

    rows = []
    for crop in crops:
        linked = batches_by_crop.get(crop.pk, [])
        revenue = _ZERO
        supplies = _ZERO
        for batch in linked:
            if batch.sale_price is not None and batch.quantity is not None:
                revenue += Decimal(str(batch.quantity)) * Decimal(str(batch.sale_price))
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
