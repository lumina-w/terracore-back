from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsReadOnlyOrAbove
from .models import Animal
from .serializers import AnimalSerializer


class AnimalViewSet(viewsets.ModelViewSet):
    serializer_class = AnimalSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsReadOnlyOrAbove]
    queryset = Animal.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        qs = Animal.objects.for_tenant(tenant)
        type_filter = self.request.query_params.get('type')
        health_filter = self.request.query_params.get('health_status')
        if type_filter:
            qs = qs.filter(type=type_filter)
        if health_filter:
            qs = qs.filter(health_status=health_filter)
        return qs

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied('Tenant no identificado.')
        serializer.save(tenant=tenant)
