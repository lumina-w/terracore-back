from django.db.models import F
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from .models import Supply, Tool
from .serializers import SupplySerializer, ToolSerializer


class SupplyViewSet(viewsets.ModelViewSet):
    serializer_class = SupplySerializer
    queryset = Supply.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = Supply.objects.for_tenant(tenant)
        if self.request.query_params.get('low_stock') == 'true':
            qs = qs.filter(quantity__lt=F('min_quantity'))
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        serializer.save(tenant=tenant)


class ToolViewSet(viewsets.ModelViewSet):
    serializer_class = ToolSerializer
    queryset = Tool.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        return Tool.objects.for_tenant(tenant)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        serializer.save(tenant=tenant)
