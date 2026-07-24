from core.audit import log_action
from core.permissions import IsAdminRole, IsSafeMethodOnly
from django.db import IntegrityError
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import mixins, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .models import Sede, UserSedePermission
from .serializers import SedeSerializer, UserSedePermissionSerializer

# Tope de sedes por plan. enterprise no aparece: sin límite.
SEDE_LIMITS = {"trial": 1, "semilla": 1, "profesional": 5}


@extend_schema_view(
    list=extend_schema(tags=["Sedes"]),
    create=extend_schema(tags=["Sedes"]),
    retrieve=extend_schema(tags=["Sedes"]),
    update=extend_schema(tags=["Sedes"]),
    partial_update=extend_schema(tags=["Sedes"]),
    destroy=extend_schema(tags=["Sedes"]),
)
class SedeViewSet(viewsets.ModelViewSet):
    """CRUD de sedes. Lectura para cualquier usuario del tenant; escritura solo
    admin. Al crear se valida el tope por plan (semilla/trial 1, profesional 5,
    enterprise sin límite)."""

    serializer_class = SedeSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsSafeMethodOnly]
    queryset = Sede.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        return Sede.objects.for_tenant(self._tenant()).filter(deleted_at__isnull=True)

    def create(self, request, *args, **kwargs):
        plan = request.user.plan
        limit = SEDE_LIMITS.get(plan)
        if limit is not None:
            count = Sede.objects.for_tenant(self._tenant()).filter(
                deleted_at__isnull=True
            ).count()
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
        try:
            instance = serializer.save(tenant=self._tenant())
        except IntegrityError:
            raise ValidationError({"nombre": "Ya existe una sede con este nombre."})
        log_action(self.request.user, "CREATE", "Sede", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Sede", instance.pk)
        instance.soft_delete()


@extend_schema_view(
    list=extend_schema(tags=["Sedes"]),
    create=extend_schema(tags=["Sedes"]),
    retrieve=extend_schema(tags=["Sedes"]),
    destroy=extend_schema(tags=["Sedes"]),
)
class UserSedePermissionViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Asignar/quitar acceso de un usuario a una sede. Solo admin. Sin update:
    para cambiar el acceso se borra y se recrea (el `role` no se usa aún para
    autorización, ver UserSedePermission)."""

    serializer_class = UserSedePermissionSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    queryset = UserSedePermission.objects.none()

    def _tenant(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return tenant

    def get_queryset(self):
        return UserSedePermission.objects.for_tenant(self._tenant())

    def perform_create(self, serializer):
        try:
            instance = serializer.save(tenant=self._tenant())
        except IntegrityError:
            raise ValidationError(
                {"detail": "Este usuario ya tiene acceso a esta sede."}
            )
        log_action(self.request.user, "CREATE", "UserSedePermission", instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "UserSedePermission", instance.pk)
        instance.delete()
