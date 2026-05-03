from core.audit import log_action
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated

from .models import Animal
from .serializers import AnimalSerializer
from .services import get_filtered_animals


class AnimalViewSet(viewsets.ModelViewSet):
    serializer_class = AnimalSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Animal.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_animals(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, "CREATE", "Animal", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Animal", instance.pk)
        super().perform_destroy(instance)
