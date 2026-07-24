from datetime import date

from django.db import IntegrityError
from django.db.models import F
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_action
from core.permissions import (
    IsAdminRole,
    IsEnterprise,
    IsOperatorOrAbove,
    IsProfessionalOrEnterprise,
    IsSafeMethodOnly,
    IsSemillaOrAbove,
)
from production.models import ProductionBatch

from .models import FinancialStatement, LossRecord, LoteCost, Purchase, Supplier
from .serializers import (
    FinancialStatementSerializer,
    LossRecordSerializer,
    LoteCostSerializer,
    PurchaseSerializer,
    SupplierSerializer,
)
from .services import (
    current_month_bounds,
    generate_lote_cost,
    generate_statement,
    tenant_plan_level,
)

_WRITE_PERMS = IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly


def _f(value):
    return float(value or 0)


class FinanceSummaryView(APIView):
    """
    P&L del mes en curso, calculado on-demand (no persiste): un GET nunca
    escribe. El histórico persistido vive en /statements/. El payload escala
    según el plan: trial/semilla ven el bloque básico + patrimonio; profesional
    añade el desglose de gastos; enterprise añade costos fijos/variables y
    pérdidas.
    """

    permission_classes = [IsAuthenticated, IsSemillaOrAbove]

    @extend_schema(tags=["Finance"])
    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        today = date.today()
        period_start, period_end = current_month_bounds(today)
        level = tenant_plan_level(tenant)
        stmt = generate_statement(tenant, period_start, period_end, level, persist=False)

        payload = {
            "mes": today.strftime("%B %Y"),
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "plan_level": level,
            "ingresos_mes": _f(stmt.revenue_total),
            "ingresos_detalle": {
                k: float(v) for k, v in stmt.revenue_by_product.items()
            },
            "gastos_salud_mes": _f(stmt.health_expenses),
            "utilidad_estimada": _f(stmt.net_profit),
            "valor_inventario": _f(stmt.inventory_value),
            "valor_herramientas": _f(stmt.tools_value),
            "valor_hato": _f(stmt.livestock_value),
            "patrimonio_estimado": _f(stmt.estimated_equity),
        }

        if level in (
            FinancialStatement.PlanLevel.PROFESIONAL,
            FinancialStatement.PlanLevel.ENTERPRISE,
        ):
            payload["gastos"] = {
                "salud": _f(stmt.health_expenses),
                "insumos": _f(stmt.supply_expenses),
                "produccion": _f(stmt.production_costs),
                "herramientas": _f(stmt.tool_expenses),
                "total": _f(stmt.expenses_total),
            }

        if level == FinancialStatement.PlanLevel.ENTERPRISE:
            payload["costos_fijos"] = _f(stmt.fixed_costs)
            payload["costos_variables"] = _f(stmt.variable_costs)
            payload["perdidas"] = _f(stmt.loss_total)

        return Response(payload)


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
)
class FinancialStatementViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Histórico persistido de P&L. Al listar, genera/actualiza el statement del
    mes en curso (update_or_create por período) para que siempre haya al menos el
    actual; los meses anteriores existen si se consultaron antes. El nivel de
    detalle se deriva del tenant, no del usuario que llama, para que el dato
    persistido sea estable. La generación proactiva de todos los meses queda
    para un command/cron futuro.
    """

    serializer_class = FinancialStatementSerializer
    permission_classes = [IsAuthenticated, IsSemillaOrAbove]
    queryset = FinancialStatement.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        return FinancialStatement.objects.for_tenant(self._tenant())

    def list(self, request, *args, **kwargs):
        tenant = self._tenant()
        period_start, period_end = current_month_bounds()
        level = tenant_plan_level(tenant)
        generate_statement(tenant, period_start, period_end, level, persist=True)
        return super().list(request, *args, **kwargs)


@extend_schema_view(
    list=extend_schema(tags=["Finance"]),
    retrieve=extend_schema(tags=["Finance"]),
)
class LoteCostViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Ranking de rentabilidad por lote (Profesional+), ordenado por margen. Al
    listar hace backfill: genera el LoteCost de los lotes que aún no lo tienen
    (lotes previos a la señal del Paso 7). El recálculo en caliente lo hace la
    señal post_save de ProductionBatch.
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
        return (
            LoteCost.objects.for_tenant(self._tenant())
            .select_related("batch")
            .order_by(F("margin_pct").desc(nulls_last=True))
        )

    def list(self, request, *args, **kwargs):
        tenant = self._tenant()
        missing = ProductionBatch.objects.for_tenant(tenant).filter(
            cost_detail__isnull=True, deleted_at__isnull=True
        )
        for batch in missing:
            generate_lote_cost(batch)
        return super().list(request, *args, **kwargs)


class _TenantSoftDeleteViewSet(viewsets.ModelViewSet):
    """Base CRUD multitenant con soft-delete y log_action. get_queryset lo fijan las subclases."""

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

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
    serializer_class = SupplierSerializer
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, _WRITE_PERMS]
    queryset = Supplier.objects.none()

    def get_queryset(self):
        return Supplier.objects.for_tenant(self._tenant()).filter(
            deleted_at__isnull=True
        )

    def perform_create(self, serializer):
        try:
            instance = serializer.save(tenant=self._tenant())
        except IntegrityError:
            raise ValidationError({"name": "Ya existe un proveedor con este nombre."})
        log_action(self.request.user, "CREATE", "Supplier", instance.pk)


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
        return (
            Purchase.objects.for_tenant(self._tenant())
            .filter(deleted_at__isnull=True)
            .select_related("supplier")
            .prefetch_related("items")
        )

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
    permission_classes = [IsAuthenticated, IsEnterprise, _WRITE_PERMS]
    queryset = LossRecord.objects.none()

    def get_queryset(self):
        return (
            LossRecord.objects.for_tenant(self._tenant())
            .filter(deleted_at__isnull=True)
            # LossRecordSerializer exposes recorded_by.full_name; without this
            # the list view issues one extra query per row.
            .select_related("recorded_by")
        )

    def perform_create(self, serializer):
        instance = serializer.save(
            tenant=self._tenant(), recorded_by=self.request.user
        )
        log_action(self.request.user, "CREATE", "LossRecord", instance.pk)
