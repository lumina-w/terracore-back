import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from animals.models import Animal
from core.audit import log_action
from core.mixins import VersionedUpdateMixin
from core.spreadsheet import import_records
from facilities.models import Facility
from notifications.activity import activity_batch

from .models import DosisVacunacion, RegistroVacunacion, VaccineRecord, Vacuna
from .permissions import (
    IsAdminOrOperator,
    IsAdminRole,
    IsOperatorOrAbove,
    IsSafeMethodOnly,
    IsSemillaOrAbove,
)
from .serializers import (
    DosisVacunacionSerializer,
    RegistroVacunacionSerializer,
    VaccineRecordSerializer,
    VacunaSerializer,
)
from .services import (
    apply_health_event,
    apply_status_change,
    delete_vaccine_record,
    get_filtered_dosis_vacunacion,
    get_filtered_registros_vacunacion,
    get_filtered_vaccine_records,
    link_previous_dose,
)

logger = logging.getLogger(__name__)


# "System", not "Health": this is the infrastructure liveness probe that nginx and
# the deploy poll, not an animal-health resource like VaccineRecord.
@extend_schema(tags=["System"])
class HealthCheckView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        from django.db import connection

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        except Exception:
            logger.exception("Health check: base de datos no disponible")
            return Response({"status": "db_error"}, status=503)
        return Response({"status": "ok"})


# Columnas del CSV de historiales sanitarios. El animal viaja por código, no por
# UUID: es el único identificador que quien llena la plantilla tiene a la vista.
# `event_type` vacío es una vacunación. `facility`/`location` vacías se deducen
# del historial de ubicaciones del animal en `applied_at`.
# `responsible` is the user id; the web client resolves it from the vet's name.
IMPORT_COLUMNS = [
    "animal_code",
    "event_type",
    "vaccine_name",
    "applied_at",
    "facility_name",
    "location",
    "expires_at",
    "dose",
    "unit",
    "result",
    "next_dose_applied",
    "responsible",
    "treatment_cost",
    "notes",
    "batch_lot",
    "findings",
    "health_status_after",
]

IMPORT_EXAMPLE_ROW = [
    "ANI-001",
    "vacunacion",
    "Aftosa",
    "2025-03-14",
    "",
    "",
    "2026-03-14",
    "2",
    "ml",
    "exitoso",
    "No",
    "",
    "25000",
    "Sin novedad",
    "L-2025-03",
    "",
    "",
]

_FIELD_LABELS = {
    "animal": "Animal",
    "vaccine_name": "Vacuna",
    "applied_at": "Fecha de aplicación",
    "expires_at": "Fecha de vencimiento",
    "dose": "Dosis",
    "unit": "Unidad",
    "result": "Resultado",
    "treatment_cost": "Costo",
    "next_dose_applied": "Próxima dosis aplicada",
    "notes": "Notas",
    "event_type": "Tipo de evento",
    "facility": "Sede",
    "location": "Ubicación",
    "batch_lot": "Lote",
    "findings": "Hallazgos",
    "health_status_after": "Estado nuevo",
    "responsible": "Veterinario",
}

_EVENT_TYPE_ALIASES = {
    "": VaccineRecord.EventType.VACUNACION,
    "vacuna": VaccineRecord.EventType.VACUNACION,
    "vacunación": VaccineRecord.EventType.VACUNACION,
    "tratamiento": VaccineRecord.EventType.TRATAMIENTO,
    "revisión": VaccineRecord.EventType.REVISION,
    "cambio de estado": VaccineRecord.EventType.CAMBIO_ESTADO,
    "cambio de estado de salud": VaccineRecord.EventType.CAMBIO_ESTADO,
}

_RESULT_DISPLAY = [label for _, label in VaccineRecord.Result.choices]


def _format_import_errors(serializer_errors, record):
    """Return {field: [detail_message, ...]} for serializer validation errors."""
    fields = {}
    for field, field_errors in serializer_errors.items():
        label = _FIELD_LABELS.get(field, field)
        value = record.get(field, "")
        messages = []
        for error in field_errors:
            code = getattr(error, "code", "invalid")
            if code in ("required", "null", "blank"):
                detail = f"Campo '{label}' es requerido"
            elif code == "invalid_choice":
                accepted = {
                    "result": ", ".join(_RESULT_DISPLAY),
                    "event_type": ", ".join(VaccineRecord.EventType.values),
                }.get(field, str(error))
                detail = f"'{value}' no es válido para '{label}'. Valores aceptados: {accepted}"
            elif code == "invalid":
                if field in ("applied_at", "expires_at"):
                    if value == "":
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es una fecha válida (formato: YYYY-MM-DD)"
                elif field == "next_dose_applied":
                    detail = f"Campo '{label}': '{value}' no es válido. Usa Sí o No"
                elif field in ("dose", "treatment_cost"):
                    if value == "":
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es un número decimal válido"
                else:
                    detail = f"Campo '{label}': tipo de dato incorrecto"
            else:
                detail = f"Campo '{label}': {str(error)}"
            messages.append(detail)
        fields[field] = messages
    return fields


@extend_schema_view(
    list=extend_schema(
        tags=["Health"],
        parameters=[
            OpenApiParameter(
                "expired",
                OpenApiTypes.STR,
                required=False,
                enum=["true"],
                description="Return only expired vaccine records.",
            ),
            OpenApiParameter(
                "due_soon",
                OpenApiTypes.STR,
                required=False,
                enum=["true"],
                description="Return records expiring within 30 days.",
            ),
            OpenApiParameter(
                "animal_id", OpenApiTypes.UUID, required=False, description="Filter by animal UUID."
            ),
        ],
    ),
    create=extend_schema(tags=["Health"]),
    retrieve=extend_schema(tags=["Health"]),
    update=extend_schema(tags=["Health"]),
    partial_update=extend_schema(tags=["Health"]),
    destroy=extend_schema(tags=["Health"]),
)
class VaccineRecordViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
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
        return get_filtered_vaccine_records(tenant, self.request.query_params, self.request.user)

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        save_kwargs = {"tenant": tenant}
        if request.user.role != "admin":
            save_kwargs["responsible"] = request.user

        with transaction.atomic():
            try:
                instance = serializer.save(**save_kwargs)
            except IntegrityError:
                raise ValidationError({"code": "Ya existe un registro con este código."}) from None
            log_action(request.user, "CREATE", "VaccineRecord", instance.pk)

            supply_info, dose_info = apply_health_event(tenant, instance, request.user)

        response_data = dict(self.get_serializer(instance).data)
        if supply_info:
            response_data["supply_decreased"] = supply_info
        if dose_info:
            response_data["dose_decreased"] = dose_info

        return Response(response_data, status=status.HTTP_201_CREATED)

    def update(self, request, *args, **kwargs):
        if request.user.role != "admin" and "responsible" in request.data:
            raise PermissionDenied("Solo Admin puede cambiar el responsable.")
        return super().update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        # Borra y devuelve al insumo lo que el create descontó, en una transacción.
        delete_vaccine_record(self.request.tenant, instance, self.request.user)

    @extend_schema(
        tags=["Health"],
        responses={(200, "text/csv"): OpenApiTypes.STR},
        description=(
            "CSV template with the columns the vaccine-record import expects, "
            "plus one example row."
        ),
    )
    @action(
        detail=False,
        methods=["get"],
        url_path="import-template",
        permission_classes=[IsAuthenticated, IsSemillaOrAbove, IsAdminRole],
    )
    def import_template(self, request):
        body = ",".join(IMPORT_COLUMNS) + "\n" + ",".join(IMPORT_EXAMPLE_ROW) + "\n"
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            'attachment; filename="plantilla_historiales_sanitarios.csv"'
        )
        return response

    @extend_schema(tags=["Health"])
    @action(
        detail=False,
        methods=["post"],
        url_path="import",
        permission_classes=[IsAuthenticated, IsSemillaOrAbove, IsAdminRole],
    )
    def bulk_import(self, request):
        records = import_records(
            request, self.get_serializer(), extra_columns=("animal_code", "facility_name")
        )

        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        # El animal se identifica por su código, que es lo que un CSV llenado a
        # mano puede traer. El UUID se acepta igual para quien exporte y
        # reimporte sin editar.
        animal_codes = {r.get("animal_code", "") for r in records if isinstance(r, dict)}
        animals_by_code = {
            a.code: a
            for a in Animal.objects.filter(
                tenant=tenant, code__in=animal_codes, deleted_at__isnull=True
            )
        }

        facilities_by_name = {
            f.name.casefold(): f
            for f in Facility.objects.filter(tenant=tenant, deleted_at__isnull=True)
        }

        # Fase 1: validar todas las filas sin crear nada
        errors = []
        prepared = []
        for i, record in enumerate(records):
            row = i + 1

            if not isinstance(record, dict):
                errors.append({"row": row, "fields": {"detail": ["La fila no es un objeto."]}})
                prepared.append(None)
                continue

            row_fields = {}
            payload = {k: v for k, v in record.items() if k not in ("animal_code", "facility_name")}
            raw_type = str(payload.get("event_type") or "").strip().lower()
            payload["event_type"] = _EVENT_TYPE_ALIASES.get(raw_type, raw_type)
            # El producto no se descuenta al importar (ver abajo): fuera de la fila.
            if payload.get("dose_supply"):
                row_fields["dose_supply"] = [
                    "La importación de historiales no descuenta insumos. "
                    "Quita la columna 'dose_supply'."
                ]
            facility_name = str(record.get("facility_name") or "").strip()
            if facility_name:
                facility = facilities_by_name.get(facility_name.casefold())
                if facility is None:
                    row_fields["facility"] = [
                        f"Campo 'Sede': '{facility_name}' no existe en tu finca"
                    ]
                else:
                    payload["facility"] = str(facility.pk)

            # Importar historiales no puede mover el stock de hoy: ese consumo
            # ya ocurrió y descontarlo ahora falsearía el inventario actual.
            if any(record.get(f) for f in ("supply_used", "quantity_used")):
                row_fields["supply_used"] = [
                    "La importación de historiales no descuenta insumos. "
                    "Quita las columnas 'supply_used' y 'quantity_used'."
                ]

            animal_code = record.get("animal_code", "")
            if animal_code:
                animal = animals_by_code.get(animal_code)
                if animal is None:
                    row_fields["animal"] = [
                        f"Campo 'Animal': '{animal_code}' no existe en tu finca"
                    ]
                else:
                    payload["animal"] = str(animal.pk)
            elif not payload.get("animal"):
                row_fields["animal"] = ["Campo 'Animal' es requerido"]

            serializer = self.get_serializer(data=payload)
            if not serializer.is_valid():
                row_fields.update(_format_import_errors(serializer.errors, record))

            if row_fields:
                errors.append({"row": row, "fields": row_fields})
                prepared.append(None)
            else:
                prepared.append(payload)

        # Fase 2: un solo error tumba el archivo entero
        if errors:
            return Response(
                {
                    "status": "VALIDATION_FAILED",
                    "total_rows": len(records),
                    "error_count": len(errors),
                    "error_rows": [e["row"] for e in errors],
                    "errors": errors,
                    "message": (
                        f"Archivo contiene errores en {len(errors)} filas. "
                        "Por favor corrige y vuelve a intentar."
                    ),
                },
                status=400,
            )

        # Fase 3: todas válidas, se crean de forma atómica
        with activity_batch(import_module="salud"), transaction.atomic():
            created = []
            for payload in prepared:
                serializer = self.get_serializer(data=payload)
                serializer.is_valid(raise_exception=True)
                instance = serializer.save(tenant=tenant)
                # History rows: the status change and the next-dose link apply,
                # the stock does not move (see phase 1).
                apply_status_change(instance)
                instance.save(update_fields=["health_status_before", "updated_at"])
                link_previous_dose(tenant, instance)
                created.append(instance)

        return Response(
            {
                "status": "SUCCESS",
                "created": len(created),
                # El backend ya dejó la entrada de actividad: el cliente no
                # necesita llamar a /notifications/log-csv/.
                "activity_logged": True,
                "message": f"{len(created)} registros sanitarios importados exitosamente",
            },
            status=201,
        )


@extend_schema_view(
    list=extend_schema(tags=["Vaccination (Legacy)"]),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    update=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class VacunaViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    Vaccination in the product runs on VaccineRecord (`/api/v1/health/vaccines/`).
    This parallel subsystem never had a consumer in the frontend. The class is
    kept so re-registering the route is a one-line change if that call is
    reversed; the models and their tables are untouched. See the TODO in
    config/api_router.py about deleting them for good.
    """

    serializer_class = VacunaSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = Vacuna.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return Vacuna.objects.for_tenant(tenant)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer.save(tenant=tenant)

    def perform_update(self, serializer):
        serializer.save()

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Vacuna", instance.pk)
        instance.delete()


@extend_schema_view(
    list=extend_schema(
        tags=["Vaccination (Legacy)"],
        parameters=[
            OpenApiParameter(
                "animal_id",
                OpenApiTypes.UUID,
                required=False,
                description="Filtrar por UUID de animal.",
            ),
        ],
    ),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class RegistroVacunacionViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    See VacunaViewSet above for why.
    """

    serializer_class = RegistroVacunacionSerializer
    permission_classes = [IsAuthenticated, IsAdminOrOperator | IsSafeMethodOnly]
    queryset = RegistroVacunacion.objects.none()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_registros_vacunacion(tenant, self.request.query_params)

    def _check_edit_window(self, instance):
        if self.request.user.role == "admin":
            return
        if timezone.now() - instance.created_at > timedelta(minutes=10):
            raise PermissionDenied("Ventana de edición cerrada")

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save(tenant=tenant)
        log_action(request.user, "CREATE", "RegistroVacunacion", instance.pk)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_edit_window(instance)
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(request.user, "UPDATE", "RegistroVacunacion", instance.pk)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        self._check_edit_window(instance)
        log_action(self.request.user, "DELETE", "RegistroVacunacion", instance.pk)
        instance.delete()


@extend_schema_view(
    list=extend_schema(
        tags=["Vaccination (Legacy)"],
        parameters=[
            OpenApiParameter(
                "animal_id",
                OpenApiTypes.UUID,
                required=False,
                description="Filtrar por UUID de animal.",
            ),
            OpenApiParameter(
                "fecha_desde",
                OpenApiTypes.DATE,
                required=False,
                description="Fecha programada desde (YYYY-MM-DD).",
            ),
            OpenApiParameter(
                "fecha_hasta",
                OpenApiTypes.DATE,
                required=False,
                description="Fecha programada hasta (YYYY-MM-DD).",
            ),
            OpenApiParameter(
                "estado",
                OpenApiTypes.STR,
                required=False,
                enum=["programada", "aplicada", "cancelada"],
                description="Filtrar por estado.",
            ),
        ],
    ),
    create=extend_schema(tags=["Vaccination (Legacy)"]),
    retrieve=extend_schema(tags=["Vaccination (Legacy)"]),
    partial_update=extend_schema(tags=["Vaccination (Legacy)"]),
    destroy=extend_schema(tags=["Vaccination (Legacy)"]),
)
class DosisVacunacionViewSet(viewsets.ModelViewSet):
    """DEPRECATED: unregistered from config/api_router.py, no route reaches it.

    See VacunaViewSet above for why.
    """

    serializer_class = DosisVacunacionSerializer
    permission_classes = [IsAuthenticated, IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly]
    queryset = DosisVacunacion.objects.none()
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_dosis_vacunacion(tenant, self.request.query_params)

    def create(self, request, *args, **kwargs):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = serializer.save(tenant=tenant)
        log_action(request.user, "CREATE", "DosisVacunacion", instance.pk)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def partial_update(self, request, *args, **kwargs):
        kwargs["partial"] = True
        instance = self.get_object()
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        log_action(request.user, "UPDATE", "DosisVacunacion", instance.pk)
        return Response(serializer.data)

    def perform_destroy(self, instance):
        if instance.estado == DosisVacunacion.Estado.APLICADA:
            raise ValidationError({"detail": "No se puede eliminar una dosis ya aplicada."})
        log_action(self.request.user, "DELETE", "DosisVacunacion", instance.pk)
        instance.delete()
