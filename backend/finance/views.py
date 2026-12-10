from datetime import datetime
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.http import Http404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_action
from core.mixins import VersionedUpdateMixin
from core.pagination import FlexiblePageNumberPagination
from core.permissions import (
    IsAdminRole,
    IsOperatorOrAbove,
    IsProfessionalOrEnterprise,
    IsSafeMethodOnly,
    IsSemillaOrAbove,
)
from facilities.services import (
    permitted_facility_ids,
    resolve_facility,
    scope_to_permitted_facilities,
)
from finance.ledger import DETAIL_FIGURE_MIN_LEVEL, DETAIL_FIGURES, detail_rows
from finance.models import (
    Expense,
    FinancialStatement,
    LossRecord,
    LoteCost,
    Payment,
    Purchase,
    Sale,
    Supplier,
    Worker,
    WorkLog,
)
from finance.serializers import (
    ExpenseSerializer,
    FinancialStatementSerializer,
    LossRecordSerializer,
    LoteCostSerializer,
    PaymentSerializer,
    PurchaseSerializer,
    SaleSerializer,
    SupplierSerializer,
    WorkerSerializer,
    WorkLogSerializer,
)
from finance.services import (
    animal_profitability,
    crop_profitability,
    current_month_bounds,
    deny_unreadable_statement,
    generate_statement,
    month_label,
    readable_statements,
    refresh_current_statement,
    statement_history_rows,
    statement_history_scope,
    summary_extra_metrics,
    summary_methodology,
    tenant_plan_level,
    tools_apply,
)

_WRITE_PERMS = IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly

_SUPPLIER_NAME_TAKEN = "Ya existe un proveedor con este nombre."


def _f(value):
    return float(value or 0)


class FinanceSummaryView(APIView):
    """
    P&L del mes en curso, calculado on-demand (no persiste): un GET nunca
    escribe. El histórico persistido vive en /statements/. El payload escala
    según el plan: semilla ve el bloque básico, el desglose de gastos por
    categoría y el patrimonio; profesional añade herramientas y pérdidas;
    enterprise añade costos fijos/variables.
    """

    throttle_scope = "costly_read"

    permission_classes = [IsAuthenticated, IsSemillaOrAbove]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        today = timezone.localdate()
        period_start, period_end = _summary_period(request.query_params, today)
        level = tenant_plan_level(tenant)
        facility = resolve_facility(tenant, request.query_params)
        stmt = generate_statement(
            tenant,
            period_start,
            period_end,
            level,
            persist=False,
            facility=facility,
            user=request.user,
        )

        extra = summary_extra_metrics(
            tenant, period_start, period_end, facility=facility, user=request.user
        )
        lot_sales = Sale.objects.for_tenant(tenant).filter(
            deleted_at__isnull=True, date__range=(period_start, period_end), batch__isnull=False
        )
        lot_sales = scope_to_permitted_facilities(lot_sales, request.user)
        if facility is not None:
            lot_sales = lot_sales.filter(facility=facility)
        pecuaria_sales = (
            lot_sales.filter(batch__branch="pecuaria").aggregate(total=Sum("total"))["total"] or 0
        )
        agricola_sales = (
            lot_sales.filter(batch__branch="agricola").aggregate(total=Sum("total"))["total"] or 0
        )

        payload = {
            "mes": month_label(period_start),
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "plan_level": level,
            "facility": str(facility.id) if facility else None,
            "ingresos_mes": _f(stmt.revenue_total),
            # `ingresos_mes` includes sales of production lots, animals, supplies and tools.
            "ingresos_insumos": _f(stmt.revenue_by_product.get("insumos", 0)),
            "ingresos_herramientas": _f(stmt.revenue_by_product.get("herramientas", 0)),
            "ingresos_produccion": _f(
                stmt.revenue_total
                - stmt.animal_sales
                - Decimal(str(stmt.revenue_by_product.get("insumos", 0)))
                - Decimal(str(stmt.revenue_by_product.get("herramientas", 0)))
            ),
            "ingresos_lotes_pecuarios": _f(pecuaria_sales),
            "ingresos_lotes_agricolas": _f(agricola_sales),
            "ingresos_animales": _f(stmt.animal_sales),
            "ingresos_detalle": {k: float(v) for k, v in stmt.revenue_by_product.items()},
            "gastos_salud_mes": _f(stmt.health_expenses),
            "utilidad_estimada": _f(stmt.net_profit),
            "valor_inventario": _f(stmt.inventory_value),
            "valor_herramientas": _f(stmt.tools_value),
            # false en Semilla: el plan no incluye Herramientas, el valor no aplica.
            "herramientas_aplica": tools_apply(level),
            "valor_hato": _f(stmt.livestock_value),
            "valor_produccion": _f(extra["valor_produccion"]),
            "patrimonio_estimado": _f(stmt.estimated_equity),
            "horas_trabajadas": _f(extra["horas_trabajadas"]),
            "entradas_inventario": _f(extra["entradas_inventario"]),
        }

        # Gastos del mes por categoría. Semilla: animales, insumos, salud, cultivos y
        # producción; Profesional y Enterprise suman además herramientas.
        gastos = {
            "animales": _f(stmt.animal_expenses),
            "insumos": _f(stmt.supply_expenses),
            "salud": _f(stmt.health_expenses),
            "cultivos": _f(stmt.crop_expenses),
            "produccion": _f(stmt.production_costs),
            "personal": _f(stmt.personnel_expenses),
            "otros": _f(stmt.other_expenses),
        }
        if level in (
            FinancialStatement.PlanLevel.PROFESIONAL,
            FinancialStatement.PlanLevel.ENTERPRISE,
        ):
            gastos["herramientas"] = _f(stmt.tool_expenses)
            payload["perdidas"] = _f(stmt.loss_total)
        gastos["total"] = _f(stmt.expenses_total)
        payload["gastos"] = gastos

        if level == FinancialStatement.PlanLevel.ENTERPRISE:
            payload["costos_fijos"] = _f(stmt.fixed_costs)
            payload["costos_variables"] = _f(stmt.variable_costs)

        # Three figures that never mix: the result above, the cash movement and
        # the balances still owed at the end of the period.
        payload["caja"] = {
            "cobros": _f(stmt.cash_in),
            "pagos": _f(stmt.cash_out),
            "neto": _f(stmt.cash_in - stmt.cash_out),
        }
        payload["saldos"] = {
            "por_cobrar": _f(stmt.receivable),
            "por_pagar": _f(stmt.payable),
        }

        # Cómo se obtiene cada valor que este plan muestra.
        payload["calculo"] = summary_methodology(level)

        return Response(payload)


def _summary_period(params, today):
    """`?start=&end=` when both are given (same limits as the range view), else
    the current month."""
    if not params.get("start") and not params.get("end"):
        return current_month_bounds(today)
    start = _parse_range_date(params, "start")
    end = _parse_range_date(params, "end")
    if end < start:
        raise ValidationError({"end": "La fecha final no puede ser anterior a la inicial."})
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise ValidationError({"end": f"El rango no puede pasar de {MAX_RANGE_DAYS} días."})
    return start, end


_LEVELS = ("semilla", "profesional", "enterprise")


def _level_reaches(level, minimum):
    return _LEVELS.index(level) >= _LEVELS.index(minimum)


class SummaryDetailView(APIView):
    """The records behind one figure of the summary (`?figure=`), with the same
    period (`?start=&end=`, the current month by default) and facility scope.
    Each row names its model and id so the client can open the source record."""

    throttle_scope = "costly_read"

    permission_classes = [IsAuthenticated, IsSemillaOrAbove]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        figure = request.query_params.get("figure")
        if figure not in DETAIL_FIGURES:
            raise ValidationError({"figure": f"Usa una de: {', '.join(DETAIL_FIGURES)}."})
        min_level = DETAIL_FIGURE_MIN_LEVEL.get(figure)
        if min_level is not None and not _level_reaches(tenant_plan_level(tenant), min_level):
            raise PermissionDenied("Esta cifra no está incluida en tu plan.")
        period_start, period_end = _summary_period(request.query_params, timezone.localdate())
        facility = resolve_facility(tenant, request.query_params)
        user = request.user

        def scoped(qs, field="facility"):
            qs = qs.filter(tenant=tenant)
            if field == "animal__facility":
                if facility is not None:
                    qs = qs.filter(
                        Q(facility=facility) | Q(facility__isnull=True, animal__facility=facility)
                    )
                allowed = permitted_facility_ids(user)
                if allowed is not None:
                    qs = qs.filter(
                        Q(facility_id__in=allowed)
                        | Q(facility__isnull=True, animal__facility_id__in=allowed)
                    )
                return qs
            if facility is not None:
                qs = qs.filter(**{field: facility})
            return scope_to_permitted_facilities(qs, user, field)

        rows = detail_rows(figure, scoped, period_start, period_end)
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        return Response(
            {
                "figure": figure,
                "period_start": period_start.isoformat(),
                "period_end": period_end.isoformat(),
                "count": len(rows),
                "total": round(sum(r["amount"] for r in rows), 2),
                "results": page,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
            }
        )


class CropProfitabilityView(APIView):
    """Rentabilidad por cultivo, disponible desde Profesional y acotada por sede igual
    que el resumen. Solo lectura. Fórmula en `finance.services.crop_profitability`."""

    throttle_scope = "costly_read"

    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        facility = resolve_facility(tenant, request.query_params)
        rows = crop_profitability(tenant, facility=facility, user=request.user)
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        results = [
            {
                "crop": str(row["crop"].pk),
                "code": row["crop"].code,
                "type": row["crop"].type,
                "name": row["crop"].name,
                "variety": row["crop"].variety,
                "location": row["crop"].location,
                "status": row["crop"].status,
                "close_reason": row["crop"].close_reason,
                "closed_at": (row["crop"].closed_at.isoformat() if row["crop"].closed_at else None),
                "loss_cause": row["crop"].loss_cause,
                "planting_date": row["crop"].planting_date.isoformat(),
                "area_hectares": _f(row["crop"].area_hectares),
                "facility": str(row["crop"].facility_id) if row["crop"].facility_id else None,
                "batches": row["batches"],
                "ingresos": _f(row["revenue"]),
                "costo_siembra": _f(row["planting_cost"]),
                "costo_mantenimiento": _f(row["maintenance_cost"]),
                "costo_insumos": _f(row["supplies_cost"]),
                "costos_total": _f(row["total_cost"]),
                "utilidad": _f(row["profit"]),
                "margen_pct": None if row["margin_pct"] is None else _f(row["margin_pct"]),
            }
            for row in page
        ]
        return Response(
            {
                "facility": str(facility.id) if facility else None,
                "count": len(rows),
                "results": results,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
                "calculo": (
                    "Ingresos: las ventas registradas de los lotes de producción ligados "
                    "al cultivo. Costos: siembra + mantenimiento + insumos consumidos en esos "
                    "lotes. Utilidad: ingresos menos costos."
                ),
            }
        )


class AnimalProfitabilityView(APIView):
    """Rentabilidad de animales vendidos, disponible desde Profesional."""

    throttle_scope = "costly_read"

    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        facility = resolve_facility(tenant, request.query_params)
        rows = animal_profitability(tenant, facility=facility, user=request.user)
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        results = [
            {
                "animal": str(row["animal"].pk),
                "code": row["animal"].code,
                "name": row["animal"].name,
                "type": row["animal"].type,
                "breed": row["animal"].breed,
                "acquired_at": (
                    row["animal"].acquired_at.isoformat() if row["animal"].acquired_at else None
                ),
                "exited_at": (
                    row["animal"].exited_at.isoformat() if row["animal"].exited_at else None
                ),
                "facility": str(row["animal"].facility_id) if row["animal"].facility_id else None,
                "ingresos": _f(row["revenue"]),
                "costo_compra": _f(row["purchase_cost"]),
                "costo_salud": _f(row["health_cost"]),
                "costos_total": _f(row["total_cost"]),
                "utilidad": _f(row["profit"]),
                "margen_pct": None if row["margin_pct"] is None else _f(row["margin_pct"]),
            }
            for row in page
        ]
        return Response(
            {
                "facility": str(facility.id) if facility else None,
                "count": len(rows),
                "results": results,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
                "calculo": (
                    "Solo animales vendidos. Ingresos: el valor de venta. Costos: el precio "
                    "de compra más insumos, costo extra y gastos vinculados de sus eventos de salud."
                ),
            }
        )


MAX_RANGE_DAYS = 366

_EQUITY_NOTE = (
    "El inventario, el hato, las herramientas y la producción en stock (patrimonio) son el "
    "valor de hoy, no el del "
    "último día del rango. Ingresos, gastos y utilidad sí son los del rango."
)


def _parse_range_date(params, name):
    raw = params.get(name)
    if not raw:
        raise ValidationError({name: "Este campo es obligatorio (formato YYYY-MM-DD)."})
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError({name: "Fecha inválida. Usa el formato YYYY-MM-DD."}) from None


class StatementRangeView(APIView):
    """P&L de un rango de fechas, calculado on-demand y nunca persistido. Mismo plan,
    rol y alcance que `/finance/statements/`: sin `?facility=` es el consolidado, que un
    usuario acotado a sedes no recibe, y con `?facility=` es el de esa sede, para quien
    puede verla (`statement_history_scope`)."""

    throttle_scope = "costly_read"

    permission_classes = [IsAuthenticated, IsSemillaOrAbove]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        facility = statement_history_scope(tenant, request.user, request.query_params)

        start = _parse_range_date(request.query_params, "start")
        end = _parse_range_date(request.query_params, "end")
        if end < start:
            raise ValidationError({"end": "La fecha final no puede ser anterior a la inicial."})
        if end > timezone.localdate():
            raise ValidationError({"end": "La fecha final no puede ser futura."})
        if (end - start).days + 1 > MAX_RANGE_DAYS:
            raise ValidationError({"end": f"El rango no puede pasar de {MAX_RANGE_DAYS} días."})

        level = tenant_plan_level(tenant)
        # El permiso ya pasó; el recorte de `user` va igual, como segunda barrera:
        # con una sede permitida no cambia ninguna cifra.
        stmt = generate_statement(
            tenant, start, end, level, persist=False, facility=facility, user=request.user
        )
        stmt.period_type = FinancialStatement.PeriodType.PERSONALIZADO
        data = FinancialStatementSerializer(stmt, context={"request": request}).data
        return Response(
            {
                **data,
                "equity_as_of": "today",
                "equity_note": _EQUITY_NOTE,
                "calculo": summary_methodology(level),
            }
        )


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
)
class FinancialStatementViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Histórico persistido de P&L: el consolidado de la empresa (sin `?facility=`)
    o el de una sede (`?facility=`), que son dos listas que nunca se mezclan. Al
    listar, genera/actualiza el statement del mes en curso de ese histórico
    (update_or_create por sede y período) para que siempre haya al menos el
    actual; los meses anteriores existen si se consultaron antes. El nivel de
    detalle se deriva del tenant, no del usuario que llama, para que el dato
    persistido sea estable. La generación proactiva de todos los meses queda
    para un command/cron futuro.

    Quién lee qué lo decide `finance.services` (`statement_history_scope`,
    `readable_statements`): un usuario acotado a sedes recibe el histórico de
    cada una de las suyas y nunca el consolidado.
    """

    throttle_scope = "costly_read"
    serializer_class = FinancialStatementSerializer
    permission_classes = [IsAuthenticated, IsSemillaOrAbove]
    queryset = FinancialStatement.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def _history_scope(self):
        """La sede del histórico pedido (`None` = consolidado), con su permiso ya
        comprobado. Una vez por request: lo usan `list` y `get_queryset`."""
        if not hasattr(self, "_scope"):
            self._scope = statement_history_scope(
                self._tenant(), self.request.user, self.request.query_params
            )
        return self._scope

    def _asks_by_id_only(self):
        return self.action == "retrieve" and not self.request.query_params.get("facility")

    def get_queryset(self):
        tenant = self._tenant()
        if self._asks_by_id_only():
            return readable_statements(tenant, self.request.user)
        # El listado, y el detalle con `?facility=`: solo las filas de ese
        # histórico, así que una fila nunca sale bajo la sede de otra.
        return statement_history_rows(tenant, self._history_scope())

    def get_object(self):
        try:
            return super().get_object()
        except Http404:
            if self._asks_by_id_only():
                deny_unreadable_statement(self.request.user)
            raise

    def list(self, request, *args, **kwargs):
        refresh_current_statement(self._tenant(), request.user, self._history_scope())
        return super().list(request, *args, **kwargs)


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
)
class LoteCostViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Ranking de rentabilidad por lote (Profesional+), ordenado por margen.
    Solo lectura: el LoteCost de cada lote lo genera la señal post_save de
    ProductionBatch. El backfill de lotes previos a esa señal es puntual y vive
    en el command `backfill_lote_costs`, no en este GET (una lectura no debe
    escribir, y hacerlo por lote costaba O(lotes) escrituras por request).
    """

    serializer_class = LoteCostSerializer
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise]
    queryset = LoteCost.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        tenant = self._tenant()
        qs = (
            LoteCost.objects.for_tenant(tenant)
            .select_related("batch")
            .order_by(F("margin_pct").desc(nulls_last=True))
        )
        # El costo por lote hereda la sede del lote, no la guarda aparte.
        qs = scope_to_permitted_facilities(qs, self.request.user, field="batch__facility")
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(batch__facility=facility)
        return qs


class _TenantSoftDeleteViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    """Base CRUD multitenant con soft-delete, log_action y `version` que sube en cada
    update. get_queryset lo fijan las subclases."""

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def perform_update(self, serializer):
        super().perform_update(serializer)
        log_action(
            self.request.user, "UPDATE", type(serializer.instance).__name__, serializer.instance.pk
        )

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", type(instance).__name__, instance.pk)
        instance.soft_delete()


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    create=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
    update=extend_schema(tags=["Finance"]),
    partial_update=extend_schema(tags=["Finance"]),
    destroy=extend_schema(tags=["Finance"]),
)
class SupplierViewSet(_TenantSoftDeleteViewSet):
    """
    Catálogo de proveedores del tenant. No acepta `?facility=`: un proveedor se
    contrata a nivel de empresa y se le compra desde cualquier sede, así que no
    tiene columna de sede que filtrar. La sede vive en la compra (`Purchase`),
    que sí se acota.
    """

    serializer_class = SupplierSerializer
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, _WRITE_PERMS]
    queryset = Supplier.objects.none()

    def get_queryset(self):
        return Supplier.objects.for_tenant(self._tenant()).filter(deleted_at__isnull=True)

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                instance = serializer.save(tenant=self._tenant())
        except IntegrityError:
            raise ValidationError({"name": _SUPPLIER_NAME_TAKEN}) from None
        log_action(self.request.user, "CREATE", "Supplier", instance.pk)

    def perform_update(self, serializer):
        # Mismo choque que al crear: (tenant, name) es único entre los proveedores
        # vigentes. Sin esto, renombrar un proveedor con el nombre de otro
        # terminaba en un 500. El savepoint deja la conexión usable para responder
        # el 400.
        try:
            with transaction.atomic():
                super().perform_update(serializer)
        except IntegrityError:
            raise ValidationError({"name": _SUPPLIER_NAME_TAKEN}) from None


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    create=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
    update=extend_schema(tags=["Finance"]),
    partial_update=extend_schema(tags=["Finance"]),
    destroy=extend_schema(tags=["Finance"]),
)
class PurchaseViewSet(_TenantSoftDeleteViewSet):
    serializer_class = PurchaseSerializer
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, _WRITE_PERMS]
    queryset = Purchase.objects.none()

    def get_queryset(self):
        tenant = self._tenant()
        qs = (
            Purchase.objects.for_tenant(tenant)
            .filter(deleted_at__isnull=True)
            .select_related("supplier")
            .prefetch_related("items", "payments")
        )
        qs = scope_to_permitted_facilities(qs, self.request.user)
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(facility=facility)
        return qs

    def perform_create(self, serializer):
        instance = serializer.save(tenant=self._tenant(), created_by=self.request.user)
        log_action(self.request.user, "CREATE", "Purchase", instance.pk)


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    create=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
    update=extend_schema(tags=["Finance"]),
    partial_update=extend_schema(tags=["Finance"]),
    destroy=extend_schema(tags=["Finance"]),
)
class LossRecordViewSet(_TenantSoftDeleteViewSet):
    serializer_class = LossRecordSerializer
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, _WRITE_PERMS]
    queryset = LossRecord.objects.none()

    def get_queryset(self):
        tenant = self._tenant()
        qs = (
            LossRecord.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
            # LossRecordSerializer exposes recorded_by.full_name; without this
            # the list view issues one extra query per row.
            .select_related("recorded_by")
        )
        qs = scope_to_permitted_facilities(qs, self.request.user)
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(facility=facility)
        return qs

    def perform_create(self, serializer):
        instance = serializer.save(tenant=self._tenant(), recorded_by=self.request.user)
        log_action(self.request.user, "CREATE", "LossRecord", instance.pk)


_CRUD_SCHEMA = extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    create=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
    update=extend_schema(tags=["Finance"]),
    partial_update=extend_schema(tags=["Finance"]),
    destroy=extend_schema(tags=["Finance"]),
)


class _ScopedRecordViewSet(_TenantSoftDeleteViewSet):
    """Semilla money records: live rows of the tenant, cut to the user's
    facilities and to `?facility=`. `creator_field` is set from the request."""

    permission_classes = [IsAuthenticated, IsSemillaOrAbove, _WRITE_PERMS]
    model = None
    audit_name = ""
    creator_field = "created_by"
    select = ()
    prefetch = ()

    def get_queryset(self):
        tenant = self._tenant()
        qs = self.model.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
        if self.select:
            qs = qs.select_related(*self.select)
        if self.prefetch:
            qs = qs.prefetch_related(*self.prefetch)
        qs = scope_to_permitted_facilities(qs, self.request.user)
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(facility=facility)
        return qs

    def perform_create(self, serializer):
        extra = {"tenant": self._tenant()}
        if self.creator_field:
            extra[self.creator_field] = self.request.user
        instance = serializer.save(**extra)
        log_action(self.request.user, "CREATE", self.audit_name, instance.pk)


@_CRUD_SCHEMA
class WorkerViewSet(_ScopedRecordViewSet):
    serializer_class = WorkerSerializer
    queryset = Worker.objects.none()
    model = Worker
    audit_name = "Worker"
    creator_field = None


@_CRUD_SCHEMA
class ExpenseViewSet(_ScopedRecordViewSet):
    serializer_class = ExpenseSerializer
    queryset = Expense.objects.none()
    model = Expense
    audit_name = "Expense"
    select = ("worker",)
    prefetch = ("payments", "health_events")


@_CRUD_SCHEMA
class WorkLogViewSet(_ScopedRecordViewSet):
    serializer_class = WorkLogSerializer
    queryset = WorkLog.objects.none()
    model = WorkLog
    audit_name = "WorkLog"
    creator_field = None
    select = ("worker",)


@_CRUD_SCHEMA
class SaleViewSet(_ScopedRecordViewSet):
    serializer_class = SaleSerializer
    queryset = Sale.objects.none()
    model = Sale
    audit_name = "Sale"
    select = ("batch",)
    prefetch = ("payments",)


@_CRUD_SCHEMA
class PaymentViewSet(_ScopedRecordViewSet):
    """`?sale=`, `?expense=` or `?purchase=` list the payments of one record."""

    serializer_class = PaymentSerializer
    queryset = Payment.objects.none()
    model = Payment
    audit_name = "Payment"

    def get_queryset(self):
        qs = super().get_queryset()
        for name in ("sale", "expense", "purchase"):
            value = self.request.query_params.get(name)
            if value:
                qs = qs.filter(**{name: value})
        return qs
