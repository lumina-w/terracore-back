from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from dashboard.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from dashboard.services import get_dashboard_metrics
from facilities.services import resolve_facility


@extend_schema(
    tags=["Dashboard"],
    responses={
        200: inline_serializer(
            "DashboardMetrics",
            fields={
                "animals_active": serializers.IntegerField(),
                "animals_this_month": serializers.IntegerField(),
                "supplies_low_stock": serializers.IntegerField(),
                "vaccines_expired": serializers.IntegerField(),
                "vaccines_due_soon": serializers.IntegerField(),
                "production_this_month": serializers.DictField(child=serializers.FloatField()),
                "production_last_month": serializers.DictField(child=serializers.FloatField()),
            },
        )
    },
)
class DashboardView(APIView):
    throttle_scope = "costly_read"
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]

    def get(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        facility = resolve_facility(tenant, request.query_params)
        return Response(get_dashboard_metrics(tenant, facility, request.user))
