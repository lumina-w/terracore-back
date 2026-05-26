from django.utils import timezone
from core.audit import log_action
from .permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from drf_spectacular.types import OpenApiTypes
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated

from .models import Animal
from .serializers import AnimalSerializer
from .services import get_filtered_animals

_FIELD_LABELS = {
    'code': 'Código',
    'name': 'Nombre',
    'type': 'Tipo',
    'breed': 'Raza',
    'birth_date': 'Fecha de nacimiento',
    'weight_kg': 'Peso',
    'health_status': 'Estado de salud',
    'location': 'Ubicación',
    'purchase_price': 'Precio',
}

_TYPE_DISPLAY = [label for _, label in Animal.Type.choices]
_HEALTH_DISPLAY = [label for _, label in Animal.HealthStatus.choices]


def _format_import_errors(serializer_errors, row, record):
    result = []
    for field, field_errors in serializer_errors.items():
        label = _FIELD_LABELS.get(field, field)
        value = record.get(field, '')
        for error in field_errors:
            code = getattr(error, 'code', 'invalid')
            if code in ('required', 'null', 'blank'):
                detail = f"Campo '{label}' es requerido"
            elif code == 'invalid_choice':
                if field == 'type':
                    accepted = ', '.join(_TYPE_DISPLAY)
                elif field == 'health_status':
                    accepted = ', '.join(_HEALTH_DISPLAY)
                else:
                    accepted = str(error)
                detail = f"'{value}' no es válido para '{label}'. Valores aceptados: {accepted}"
            elif code == 'invalid':
                if field == 'birth_date':
                    if value == '':
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es una fecha válida (formato: YYYY-MM-DD)"
                elif field in ('weight_kg', 'purchase_price'):
                    if value == '':
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es un número decimal válido"
                else:
                    detail = f"Campo '{label}': tipo de dato incorrecto"
            else:
                detail = f"Campo '{label}': {str(error)}"
            result.append({'row': row, 'field': field, 'detail': detail})
    return result


@extend_schema_view(
    list=extend_schema(
        tags=["Animals"],
        parameters=[
            OpenApiParameter("type", OpenApiTypes.STR, required=False,
                enum=["bovino", "porcino", "ovino", "caprino", "equino", "avicola", "otro"]),
            OpenApiParameter("health_status", OpenApiTypes.STR, required=False,
                enum=["sano", "enfermo", "en_tratamiento", "cuarentena", "fallecido"]),
            OpenApiParameter("location", OpenApiTypes.STR, required=False),
            OpenApiParameter("weight_min", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("weight_max", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("price_min", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("price_max", OpenApiTypes.DECIMAL, required=False),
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
        queryset = get_filtered_animals(tenant, self.request.query_params)

        if self.request.query_params.get('new_month') == 'true':
            now = timezone.now()
            queryset = queryset.filter(
                created_at__year=now.year,
                created_at__month=now.month,
            )

        if self.request.query_params.get('exclude_dead') == 'true':
            queryset = queryset.exclude(health_status='fallecido')

        return queryset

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

    @action(detail=False, methods=['post'], url_path='import')
    def bulk_import(self, request):
        records = request.data.get('records', [])
        if not isinstance(records, list) or not records:
            return Response({'detail': 'Se requiere una lista de registros.'}, status=400)

        created = 0
        errors = []

        with transaction.atomic():
            savepoint = transaction.savepoint()
            for i, record in enumerate(records):
                row = i + 1
                serializer = self.get_serializer(data=record)
                if serializer.is_valid():
                    try:
                        with transaction.atomic():
                            serializer.save(tenant=request.tenant)
                        created += 1
                    except IntegrityError:
                        value = record.get('code', '')
                        errors.append({
                            'row': row,
                            'field': 'code',
                            'detail': f"Campo 'Código': '{value}' ya existe",
                        })
                    except Exception as e:
                        errors.append({'row': row, 'field': None, 'detail': str(e)})
                else:
                    errors.extend(_format_import_errors(serializer.errors, row, record))

            if errors and created == 0:
                transaction.savepoint_rollback(savepoint)
            else:
                transaction.savepoint_commit(savepoint)

        return Response({
            'created': created,
            'errors': errors,
            'total': len(records),
        }, status=201 if created > 0 else 400)
