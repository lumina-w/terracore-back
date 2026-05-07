from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from rest_framework import viewsets
from django.db import IntegrityError
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import Supply, Tool
from .serializers import SupplySerializer, ToolSerializer
from .services import get_supply_queryset, get_tool_queryset


@extend_schema_view(
    list=extend_schema(
        tags=["Inventory"],
        parameters=[
            OpenApiParameter("low_stock", OpenApiTypes.STR, required=False,
                enum=["true"], description="Return only supplies below min_quantity."),
        ],
    ),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class SupplyViewSet(viewsets.ModelViewSet):
    serializer_class = SupplySerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Supply.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_supply_queryset(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe un insumo con este código."}
            )
        log_action(self.request.user, "CREATE", "Supply", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Supply", instance.pk)
        super().perform_destroy(instance)


@extend_schema_view(
    list=extend_schema(tags=["Inventory"]),
    create=extend_schema(tags=["Inventory"]),
    retrieve=extend_schema(tags=["Inventory"]),
    update=extend_schema(tags=["Inventory"]),
    partial_update=extend_schema(tags=["Inventory"]),
    destroy=extend_schema(tags=["Inventory"]),
)
class ToolViewSet(viewsets.ModelViewSet):
    serializer_class = ToolSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Tool.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_tool_queryset(tenant)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe una herramienta con este código."}
            )
        log_action(self.request.user, "CREATE", "Tool", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Tool", instance.pk)
        super().perform_destroy(instance)
