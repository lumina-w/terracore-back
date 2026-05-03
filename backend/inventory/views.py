from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated

from .models import Supply, Tool
from .serializers import SupplySerializer, ToolSerializer
from .services import get_supply_queryset, get_tool_queryset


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
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, "CREATE", "Supply", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Supply", instance.pk)
        super().perform_destroy(instance)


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
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, "CREATE", "Tool", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Tool", instance.pk)
        super().perform_destroy(instance)
