from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from rest_framework import viewsets
from django.db import IntegrityError
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import Animal
from .serializers import AnimalSerializer
from .services import get_filtered_animals


@extend_schema_view(
    list=extend_schema(
        tags=["Animals"],
        parameters=[
            OpenApiParameter("type", OpenApiTypes.STR, required=False,
                enum=["bovino", "porcino", "ovino", "caprino", "equino", "avicola", "otro"]),
            OpenApiParameter("health_status", OpenApiTypes.STR, required=False,
                enum=["sano", "enfermo", "en_tratamiento", "cuarentena", "fallecido"]),
        ],
    ),
    create=extend_schema(tags=["Animals"]),
    retrieve=extend_schema(tags=["Animals"]),
    update=extend_schema(tags=["Animals"]),
    partial_update=extend_schema(tags=["Animals"]),
    destroy=extend_schema(tags=["Animals"]),
)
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
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(
                {"code": "Ya existe un animal con este código en esta finca."}
            )
        log_action(self.request.user, "CREATE", "Animal", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Animal", instance.pk)
        super().perform_destroy(instance)
