import unicodedata
from collections import Counter

from django.db import IntegrityError, transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from core.audit import log_action
from core.mixins import VersionedUpdateMixin
from core.spreadsheet import BoundedImportJSONParser, import_records
from crops.models import Crop
from crops.permissions import IsAdminRole, IsOperatorOrAbove, IsSafeMethodOnly, IsSemillaOrAbove
from crops.serializers import CropSerializer
from crops.services import get_filtered_crops
from facilities.services import apply_import_facility
from notifications.activity import activity_batch

_FIELD_LABELS = {
    "facility": "Sede",
    "code": "Código",
    "type": "Tipo",
    "name": "Nombre",
    "variety": "Variedad",
    "location": "Ubicación",
    "area_hectares": "Superficie (ha)",
    "planting_date": "Fecha de siembra",
    "planting_cost": "Costo de siembra",
    "maintenance_cost": "Costo de mantenimiento",
    "status": "Estado",
    "close_reason": "Motivo de cierre",
    "closed_at": "Fecha de cierre",
    "loss_cause": "Causa de la pérdida",
    "close_note": "Notas del cierre",
    "partial_losses": "Pérdidas parciales",
}

# Mismo mensaje en create y update: el código es único entre los cultivos
# vigentes del tenant (uno borrado con borrado suave lo libera).
_DUPLICATE_CODE_MSG = "Ya existe un cultivo con este código en esta finca."

_TYPE_DISPLAY = [label for _, label in Crop.Type.choices]
_STATUS_DISPLAY = [label for _, label in Crop.Status.choices]


def _fold(text):
    """Lowercase, accent-free form used to match a `type` cell against the choices."""
    decomposed = unicodedata.normalize("NFKD", str(text).strip())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


# Labels of the six species-based types before the categories. Old files keep
# importing: the alias picks the category and, when the row has no name, the name.
_LEGACY_TYPE_ALIASES = {
    "platano": (Crop.Type.FRUTALES, "Plátano"),
    "cacao": (Crop.Type.BEBIDAS, "Cacao"),
    "maiz": (Crop.Type.CEREALES, "Maíz"),
    "cafe": (Crop.Type.BEBIDAS, "Café"),
}

_TYPE_BY_FOLDED = {
    **{_fold(value): value for value in Crop.Type.values},
    **{_fold(label): value for value, label in Crop.Type.choices},
}


def _resolve_import_type(record):
    """Map the `type` cell (value or label, any case or accents) to its category value.

    An unknown value is left as it came so the serializer reports it.
    """
    if not isinstance(record, dict) or not isinstance(record.get("type"), str):
        return record
    folded = _fold(record["type"])
    if folded in _TYPE_BY_FOLDED:
        return {**record, "type": _TYPE_BY_FOLDED[folded]}
    if folded in _LEGACY_TYPE_ALIASES:
        category, name = _LEGACY_TYPE_ALIASES[folded]
        resolved = {**record, "type": category.value}
        if not str(record.get("name") or "").strip():
            resolved["name"] = name
        return resolved
    return record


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
                elif field == "status":
                    accepted = ", ".join(_STATUS_DISPLAY)
                else:
                    accepted = str(error)
                detail = f"'{value}' no es válido para '{label}'. Valores aceptados: {accepted}"
            elif code == "invalid":
                if field == "planting_date":
                    if value == "":
                        detail = f"Campo '{label}' es requerido"
                    else:
                        detail = f"Campo '{label}': '{value}' no es una fecha válida (formato: YYYY-MM-DD)"
                elif field in ("area_hectares", "planting_cost", "maintenance_cost"):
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
        tags=["Crops"],
        parameters=[
            OpenApiParameter(
                "type",
                OpenApiTypes.STR,
                required=False,
                enum=Crop.Type.values,
            ),
            OpenApiParameter(
                "status",
                OpenApiTypes.STR,
                required=False,
                enum=["activo", "cosechado", "perdido", "otro"],
            ),
            OpenApiParameter("search", OpenApiTypes.STR, required=False),
            OpenApiParameter("facility", OpenApiTypes.UUID, required=False),
            OpenApiParameter("planting_date_min", OpenApiTypes.DATE, required=False),
            OpenApiParameter("planting_date_max", OpenApiTypes.DATE, required=False),
            OpenApiParameter("area_min", OpenApiTypes.DECIMAL, required=False),
            OpenApiParameter("area_max", OpenApiTypes.DECIMAL, required=False),
        ],
    ),
    create=extend_schema(tags=["Crops"]),
    retrieve=extend_schema(tags=["Crops"]),
    update=extend_schema(tags=["Crops"]),
    partial_update=extend_schema(tags=["Crops"]),
    destroy=extend_schema(tags=["Crops"]),
)
class CropViewSet(VersionedUpdateMixin, viewsets.ModelViewSet):
    throttle_scope = None
    serializer_class = CropSerializer
    permission_classes = [
        IsAuthenticated,
        IsSemillaOrAbove,
        IsAdminRole | IsOperatorOrAbove | IsSafeMethodOnly,
    ]
    queryset = Crop.objects.none()

    def get_queryset(self):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        return get_filtered_crops(tenant, self.request.query_params, self.request.user)

    def perform_create(self, serializer):
        tenant = self.request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")
        try:
            instance = serializer.save(tenant=tenant)
        except IntegrityError:
            raise ValidationError({"code": _DUPLICATE_CODE_MSG}) from None
        log_action(self.request.user, "CREATE", "Crop", instance.pk)

    def perform_update(self, serializer):
        # Sin este manejo, un código duplicado en PATCH/PUT salía como 500. El
        # savepoint deja la conexión usable después del IntegrityError.
        try:
            with transaction.atomic():
                super().perform_update(serializer)
        except IntegrityError:
            raise ValidationError({"code": _DUPLICATE_CODE_MSG}) from None

    def perform_destroy(self, instance):
        log_action(self.request.user, "DELETE", "Crop", instance.pk)
        instance.soft_delete()

    @extend_schema(tags=["Crops"])
    @action(
        detail=False,
        methods=["post"],
        url_path="import",
        parser_classes=[BoundedImportJSONParser, MultiPartParser],
        throttle_scope="bulk_import",
        permission_classes=[IsAuthenticated, IsSemillaOrAbove, IsAdminRole],
    )
    def bulk_import(self, request):
        records = import_records(request, self.get_serializer())
        records = apply_import_facility(records, request.data.get("facility"))
        records = [_resolve_import_type(r) for r in records]

        tenant = request.tenant
        if tenant is None:
            raise PermissionDenied("Tenant no identificado.")

        csv_codes = [r.get("code", "") for r in records if r.get("code", "")]
        code_counts = Counter(csv_codes)
        csv_code_duplicates = {c for c, n in code_counts.items() if n > 1}

        existing_codes = set(
            Crop.objects.filter(
                tenant=tenant, code__in=csv_codes, deleted_at__isnull=True
            ).values_list("code", flat=True)
        )

        # Fase 1: validar todas las filas sin crear nada
        errors = []
        for i, record in enumerate(records):
            row = i + 1
            row_fields = {}

            serializer = self.get_serializer(data=record)
            if not serializer.is_valid():
                row_fields = _format_import_errors(serializer.errors, record)

            code = record.get("code", "")
            if "code" not in row_fields:
                if code in existing_codes:
                    row_fields["code"] = [f"Campo 'Código': '{code}' ya existe"]
                elif code in csv_code_duplicates:
                    row_fields["code"] = [f"Campo 'Código': '{code}' está duplicado en el archivo"]

            if row_fields:
                errors.append({"row": row, "fields": row_fields})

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
        with activity_batch(import_module="cultivos"), transaction.atomic():
            created = []
            for record in records:
                serializer = self.get_serializer(data=record)
                serializer.is_valid(raise_exception=True)
                created.append(serializer.save(tenant=tenant))

        return Response(
            {
                "status": "SUCCESS",
                "created": len(created),
                # El backend ya dejó la entrada de actividad: el cliente no
                # necesita llamar a /notifications/log-csv/.
                "activity_logged": True,
                "message": f"{len(created)} cultivos importados exitosamente",
            },
            status=201,
        )
