from core.audit import log_action
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from rest_framework import viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAuthenticated

from .models import VaccineRecord
from .serializers import VaccineRecordSerializer
from .services import get_filtered_vaccine_records


class VaccineRecordViewSet(viewsets.ModelViewSet):
    serializer_class = VaccineRecordSerializer
    permission_classes = [
        IsAuthenticated,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = VaccineRecord.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_vaccine_records(tenant, self.request.query_params)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        instance = serializer.save(tenant=tenant)
        log_action(self.request.user, "CREATE", "VaccineRecord", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "VaccineRecord", instance.pk)
        super().perform_destroy(instance)
