from django.db import IntegrityError
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import mixins, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.audit import log_action
from core.mixins import VersionedUpdateMixin, next_version
from core.permissions import IsAdminRole, IsSafeMethodOnly

from .models import Facility, UserFacilityPermission
from .serializers import FacilitySerializer, UserFacilityPermissionSerializer
from .services import save_facility

# Tope de sedes por plan. enterprise no aparece: sin límite. `Tenant.plan` no
# tiene valor `trial`, así que no hace falta esa clave aquí.
FACILITY_LIMITS = {"semilla": 1, "profesional": 5}


@extend_schema_view(
    list=extend_schema(tags=["Facilities"]),
    create=extend_schema(tags=["Facilities"]),
    retrieve=extend_schema(tags=["Facilities"]),
    update=extend_schema(tags=["Facilities"]),
    partial_update=extend_schema(tags=["Facilities"]),
    destroy=extend_schema(tags=["Facilities"]),
)
class FacilityViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    """CRUD de sedes. Lectura para cualquier usuario del tenant; escritura solo
    admin. Al crear se valida el tope por plan (semilla 1, profesional 5,
    enterprise sin límite)."""

    serializer_class = FacilitySerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsSafeMethodOnly]
    queryset = Facility.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        return Facility.objects.for_tenant(self._tenant()).filter(deleted_at__isnull=True)

    def create(self, request, *args, **kwargs):
        tenant = self._tenant()
        plan = tenant.plan
        limit = FACILITY_LIMITS.get(plan)
        if limit is not None:
            count = Facility.objects.for_tenant(tenant).filter(deleted_at__isnull=True).count()
            if count >= limit:
                return Response(
                    {
                        "detail": (
                            f"Alcanzaste el límite de {limit} "
                            f"sede{'s' if limit != 1 else ''} en tu plan "
                            f"{plan.upper()}. Mejora tu plan para agregar más."
                        ),
                        "current_count": count,
                        "limit": limit,
                        "plan": plan.upper(),
                        "upgrade_url": "https://terracoreapp.co/#precios",
                    },
                    status=400,
                )
        return super().create(request, *args, **kwargs)

    def perform_create(self, serializer):
        instance = save_facility(serializer, tenant=self._tenant())
        log_action(self.request.user, "CREATE", "Facility", instance.pk)

    def perform_update(self, serializer):
        # Sin esto, renombrar a un nombre ya usado llegaba a la base como
        # IntegrityError y respondía 500. `version` sube como en cualquier update.
        save_facility(serializer, version=next_version())

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Facility", instance.pk)
        instance.soft_delete()


@extend_schema_view(
    list=extend_schema(tags=["Facilities"]),
    create=extend_schema(tags=["Facilities"]),
    retrieve=extend_schema(tags=["Facilities"]),
    destroy=extend_schema(tags=["Facilities"]),
)
class UserFacilityPermissionViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Asignar/quitar acceso de un usuario a una sede. Solo admin. Sin update:
    para cambiar el acceso se borra y se recrea (el `role` no se usa aún para
    autorización, ver UserFacilityPermission)."""

    serializer_class = UserFacilityPermissionSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    queryset = UserFacilityPermission.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        return UserFacilityPermission.objects.for_tenant(self._tenant())

    def perform_create(self, serializer):
        try:
            instance = serializer.save(tenant=self._tenant())
        except IntegrityError:
            raise ValidationError({"detail": "Este usuario ya tiene acceso a esta sede."}) from None
        log_action(self.request.user, "CREATE", "UserFacilityPermission", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "UserFacilityPermission", instance.pk)
        instance.delete()
