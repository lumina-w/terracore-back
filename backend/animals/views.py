from collections import Counter
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from animals.models import Animal
from animals.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly
from animals.serializers import AnimalSerializer
from animals.services import get_filtered_animals
from core.audit import log_action
from core.mixins import VersionedUpdateMixin
from core.pagination import FlexiblePageNumberPagination
from core.spreadsheet import BoundedImportJSONParser, import_records
from facilities.services import (
    apply_import_facility,
    resolve_facility,
    scope_to_permitted_facilities,
)
from notifications.activity import activity_batch

# Reused by perform_create and perform_update: both hit the same
# `animal_tenant_code_live_uniq` constraint (live animals only) on IntegrityError.
DUPLICATE_CODE_ERROR = {"code": "Ya existe un animal con este código en esta finca."}

_FIELD_LABELS = {
    "facility": "Sede",
    "code": "Código",
    "name": "Nombre",
    "type": "Tipo",
    "breed": "Raza",
    "birth_date": "Fecha de nacimiento",
    "weight_kg": "Peso",
    "health_status": "Estado de salud",
    "location": "Ubicación",
    "purchase_price": "Precio",
    "acquired_at": "Fecha de adquisición",
    "exit_reason": "Motivo de salida",
    "sale_value": "Valor de venta",
    "exited_at": "Fecha de salida",
    "mother": "Madre",
}

_TYPE_DISPLAY = [label for _, label in Animal.Type.choices]
_HEALTH_DISPLAY = [label for _, label in Animal.HealthStatus.choices]


def _earlier(code, index, validated):
    """The validated data of the first row before `index` with that code, or None."""
    for data in validated[:index]:
        if data is not None and data.get("code") == code:
            return data
    return None


def _file_mother_error(code, index, validated):
    """Why a mother that is not registered cannot come from the file, or None."""
    mother = _earlier(code, index, validated)
    if mother is None:
        return f"{code} no está registrada en Animales ni en una fila anterior del archivo."
    if mother.get("sex") != Animal.Sex.HEMBRA:
        return f"{code} no es hembra."
    return None


def _calf_error(code, calf, mother):
    """The rules the serializer applies to a registered mother, for one in the file."""
    if mother is None:
        return None
    if mother.get("type") != calf.get("type"):
        return f"{code} no es del mismo tipo que la cría."
    birth, mother_birth = calf.get("birth_date"), mother.get("birth_date")
    if birth and mother_birth and mother_birth >= birth:
        return f"{code} no puede haber nacido después de su cría."
    return None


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
                if field == "type":
                    accepted = ", ".join(_TYPE_DISPLAY)
                elif field == "health_status":
                    accepted = ", ".join(_HEALTH_DISPLAY)
                else:
                    accepted = str(error)
                detail = f"'{value}' no es válido para '{label}'. Valores aceptados: {accepted}"
            elif code == "invalid":
                if field in ("birth_date", "acquired_at", "exited_at"):
                    if value == "":
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es una fecha válida (formato: YYYY-MM-DD)"
                elif field in ("weight_kg", "purchase_price", "sale_value"):
                    if value == "":
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es un número decimal válido"
                elif field == "mother":
                    # The rules of `AnimalSerializer.validate` (female, same type, older).
                    detail = f"Campo '{label}': {error}"
                else:
                    detail = f"Campo '{label}': tipo de dato incorrecto"
            else:
                detail = f"Campo '{label}': {str(error)}"
            messages.append(detail)
        fields[field] = messages
    return fields


@extend_schema_view(
    list=extend_schema(
        tags=["Animals"],
        parameters=[
            OpenApiParameter(
                "type",
                OpenApiTypes.STR,
                required=False,
                enum=["bovino", "porcino", "ovino", "caprino", "equino", "avicola", "otro"],
            ),
            OpenApiParameter(
                "health_status",
                OpenApiTypes.STR,
                required=False,
                enum=["sano", "enfermo", "en_tratamiento", "cuarentena", "fallecido"],
            ),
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
class AnimalViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    throttle_scope = None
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
        queryset = get_filtered_animals(tenant, self.request.query_params, self.request.user)

        if self.request.query_params.get("new_month") == "true":
            now = timezone.now()
            queryset = queryset.filter(
                created_at__year=now.year,
                created_at__month=now.month,
            )

        if self.request.query_params.get("exclude_dead") == "true":
            queryset = queryset.exclude(health_status="fallecido")

        return queryset

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError(DUPLICATE_CODE_ERROR) from None
        log_action(self.request.user, "CREATE", "Animal", instance.pk)

    def perform_update(self, serializer):
        try:
            super().perform_update(serializer)
        except IntegrityError:
            raise ValidationError(DUPLICATE_CODE_ERROR) from None
        log_action(self.request.user, "UPDATE", "Animal", serializer.instance.pk)

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Animal", instance.pk)
        instance.soft_delete()

    @extend_schema(
        tags=["Animals"],
        parameters=[
            OpenApiParameter(
                "date", OpenApiTypes.DATE, required=False, description="Day (default today)."
            )
        ],
        description="Facility and location the animal was in on `date`, from its location history.",
    )
    @action(detail=True, methods=["get"], url_path="location-at")
    def location_at(self, request, pk=None):
        animal = self.get_object()
        raw = request.query_params.get("date")
        try:
            day = date.fromisoformat(raw) if raw else timezone.localdate()
        except ValueError:
            raise ValidationError({"date": "Fecha inválida (formato: YYYY-MM-DD)."}) from None
        facility_id, location = animal.location_on(day)
        return Response(
            {
                "date": day.isoformat(),
                "facility": str(facility_id) if facility_id else None,
                "location": location,
            }
        )

    @extend_schema(tags=["Animals"])
    @action(
        detail=False,
        methods=["post"],
        url_path="import",
        parser_classes=[BoundedImportJSONParser, MultiPartParser],
        throttle_scope="bulk_import",
        permission_classes=[IsAuthenticated, IsAdminRole],
    )
    def bulk_import(self, request):
        records = import_records(request, self.get_serializer(), extra_columns=("mother_code",))
        records = apply_import_facility(records, request.data.get("facility"))

        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        # Pre-compute duplicate codes within the CSV
        csv_codes = [r.get("code", "") for r in records if r.get("code", "")]
        code_counts = Counter(csv_codes)
        csv_code_duplicates = {c for c, n in code_counts.items() if n > 1}

        # Pre-compute codes already taken by a live animal of this tenant: a
        # deleted one frees its code.
        existing_codes = set(
            Animal.objects.filter(
                tenant=tenant, code__in=csv_codes, deleted_at__isnull=True
            ).values_list("code", flat=True)
        )

        # The mother by code (`mother_code`): a live animal of the tenant, or a row
        # earlier in the file, which only gets its id when phase 3 creates it.
        mother_codes = {
            r["mother_code"] for r in records if isinstance(r, dict) and r.get("mother_code")
        }
        db_mothers = {
            a.code: a
            for a in Animal.objects.filter(
                tenant=tenant, code__in=mother_codes, deleted_at__isnull=True
            )
        }
        file_mothers = {}  # row index -> code of a mother earlier in the file
        validated = []

        # Phase 1: validate ALL rows without creating anything
        errors = []
        for i, record in enumerate(records):
            row = i + 1
            row_fields = {}

            mother_code, mother_error = "", None
            if isinstance(record, dict):
                record = {k: v for k, v in record.items() if k != "mother_code"}
                mother_code = (records[i].get("mother_code") or "").strip()
                if mother_code in db_mothers:
                    record["mother"] = str(db_mothers[mother_code].pk)
                elif mother_code:
                    record.pop("mother", None)
                    mother_error = _file_mother_error(mother_code, i, validated)
                    if mother_error is None:
                        file_mothers[i] = mother_code
                records[i] = record

            serializer = self.get_serializer(data=record)
            if not serializer.is_valid():
                row_fields = _format_import_errors(serializer.errors, record)
            validated.append(serializer.validated_data if not row_fields else None)
            if mother_error is None and i in file_mothers and validated[i] is not None:
                mother_error = _calf_error(
                    mother_code, validated[i], _earlier(mother_code, i, validated)
                )
                if mother_error:
                    file_mothers.pop(i)
            if mother_error and "mother" not in row_fields:
                row_fields["mother"] = [mother_error]

            code = record.get("code", "")
            if "code" not in row_fields:
                if code in existing_codes:
                    row_fields["code"] = [f"Campo 'Código': '{code}' ya existe"]
                elif code in csv_code_duplicates:
                    row_fields["code"] = [f"Campo 'Código': '{code}' está duplicado en el archivo"]

            if row_fields:
                errors.append({"row": row, "fields": row_fields})

        # Phase 2: reject entire import if any row has errors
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

        # Phase 3: all rows valid — create everything atomically
        with activity_batch(import_module="animales"), transaction.atomic():
            created = []
            by_code = {}
            for i, record in enumerate(records):
                if i in file_mothers:
                    record = {**record, "mother": str(by_code[file_mothers[i]].pk)}
                serializer = self.get_serializer(data=record)
                serializer.is_valid(raise_exception=True)
                animal = serializer.save(tenant=tenant)
                created.append(animal)
                by_code.setdefault(animal.code, animal)

        return Response(
            {
                "status": "SUCCESS",
                "created": len(created),
                # El backend ya dejó la entrada de actividad: el cliente no
                # necesita llamar a /notifications/log-csv/.
                "activity_logged": True,
                "message": f"{len(created)} animales importados exitosamente",
            },
            status=201,
        )


@extend_schema(tags=["Animals"])
class AnimalHealthView(APIView):
    throttle_scope = "costly_read"
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        qs = Animal.objects.for_tenant(tenant).filter(deleted_at__isnull=True)
        qs = scope_to_permitted_facilities(qs, request.user)
        facility = resolve_facility(tenant, request.query_params)
        if facility is not None:
            qs = qs.filter(facility=facility)
        try:
            animal = qs.get(pk=pk)
        except Animal.DoesNotExist:
            raise NotFound("Animal no encontrado.") from None

        today = timezone.localdate()
        vaccinations = []
        upcoming_boosters = []

        records = (
            animal.vaccine_records.filter(deleted_at__isnull=True)
            .select_related("responsible")
            .order_by("-applied_at", "pk")
        )
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(records, request, view=self)
        for vr in page:
            vaccinations.append(
                {
                    "vaccine": vr.vaccine_name,
                    "date_applied": vr.applied_at,
                    "veterinarian": vr.responsible.full_name if vr.responsible else None,
                    "next_booster_date": vr.expires_at,
                    "next_dose_applied": vr.next_dose_applied,
                }
            )
            days_until = (vr.expires_at - today).days if vr.expires_at else None
            if days_until is not None and not vr.next_dose_applied and 0 <= days_until <= 30:
                upcoming_boosters.append(
                    {
                        "vaccine": vr.vaccine_name,
                        "days_until": days_until,
                    }
                )

        return Response(
            {
                "animal_id": animal.code,
                "name": animal.name,
                "count": paginator.page.paginator.count,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
                "vaccinations": vaccinations,
                "upcoming_boosters": upcoming_boosters,
            }
        )


@extend_schema(tags=["Animals"])
class BulkDeleteAnimalView(APIView):
    throttle_scope = "bulk_operation"
    # Solo Admin, igual que el DELETE individual (`AnimalViewSet` deja fuera a
    # Operador en ese método). Esta vista es un POST y no pasa por ese corte.
    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request):
        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        ids = request.data.get("ids")
        if not ids or not isinstance(ids, list):
            raise ValidationError({"ids": "Se requiere una lista de IDs no vacía."})

        qs = Animal.objects.filter(tenant=tenant, pk__in=ids, deleted_at__isnull=True)
        qs = scope_to_permitted_facilities(qs, request.user)
        found_ids = set(str(a.pk) for a in qs)
        requested_ids = set(str(i) for i in ids)
        # Un id de una sede fuera del alcance del usuario cae aquí igual que uno
        # inexistente o de otro tenant: mismo error, todo o nada.
        missing = requested_ids - found_ids
        if missing:
            raise ValidationError(
                {"ids": f"IDs no encontrados o no pertenecen al tenant: {sorted(missing)}"}
            )

        instances = list(qs)
        with transaction.atomic():
            for instance in instances:
                instance.soft_delete()
        # Una línea de auditoría por animal, la misma que deja el DELETE
        # individual, y solo cuando el borrado de todos ya quedó guardado.
        for instance in instances:
            log_action(request.user, "DELETE", "Animal", instance.pk)

        return Response(
            {
                "deleted_count": len(instances),
                "message": f"{len(instances)} animales eliminados",
            }
        )
