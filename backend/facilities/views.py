from django.db import IntegrityError
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import mixins, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core import plan_limits as plan_limits_module
from core.audit import log_action
from core.mixins import VersionedUpdateMixin, next_version
from core.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from facilities.models import Facility, Location, UserFacilityPermission
from facilities.serializers import (
    FacilitySerializer,
    LocationSerializer,
    UserFacilityPermissionSerializer,
)
from facilities.services import (
    delete_facility,
    resolve_facility,
    save_facility,
    save_location,
    scope_to_permitted_facilities,
)

# Tope de sedes por plan: vive en `core.plan_limits` (semilla 1, profesional 5,
# enterprise sin límite). Se re-exporta aquí porque los tests y otros módulos lo
# importan desde este archivo.
FACILITY_LIMITS = plan_limits_module.FACILITY_LIMITS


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
        body = plan_limits_module.limit_reached_body(tenant, plan_limits_module.RESOURCE_FACILITIES)
        if body is not None:
            return Response(body, status=400)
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
        delete_facility(instance)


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


@extend_schema_view(
    list=extend_schema(tags=["Facilities"]),
    create=extend_schema(tags=["Facilities"]),
    retrieve=extend_schema(tags=["Facilities"]),
    update=extend_schema(tags=["Facilities"]),
    partial_update=extend_schema(tags=["Facilities"]),
    destroy=extend_schema(tags=["Facilities"]),
)
class LocationViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    """Places inside each facility (Potrero 1, Gallinero 2), shared by Animales,
    Cultivos, Insumos and Producción. Renaming one renames it in every record
    (`save_location`); deleting one only takes it off the list."""

    serializer_class = LocationSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = Location.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        qs = Location.objects.for_tenant(tenant).filter(
            deleted_at__isnull=True, facility__deleted_at__isnull=True
        )
        qs = scope_to_permitted_facilities(qs, self.request.user)
        facility = resolve_facility(tenant, self.request.query_params)
        if facility is not None:
            qs = qs.filter(facility=facility)
        return qs

    def perform_create(self, serializer):
        instance = save_location(serializer, tenant=self.request.tenant)
        log_action(self.request.user, "CREATE", "Location", instance.pk)

    def perform_update(self, serializer):
        instance = save_location(serializer, version=next_version())
        log_action(self.request.user, "UPDATE", "Location", instance.pk)

    def perform_destroy(self, instance):
        instance.soft_delete()
        log_action(self.request.user, "DELETE", "Location", instance.pk)
