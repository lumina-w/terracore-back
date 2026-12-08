import logging

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from core.audit import log_action
from core.permissions import IsAdminOrOperator, IsAdminRole, IsProfessionalOrEnterprise
from exports.models import ExportRequest
from exports.services import self_approved_export
from notifications.models import Notification

logger = logging.getLogger(__name__)

_VALID_MODULES = {"animales", "cultivos", "insumos", "herramientas", "produccion", "salud"}

_MODULE_LABELS = {
    "animales": "animales",
    "cultivos": "cultivos",
    "insumos": "insumos",
    "herramientas": "herramientas",
    "produccion": "producción",
    "salud": "registros de salud",
}


def _notify_admins_export_pending(tenant, requester, export_request):
    actor_name = requester.full_name or requester.email
    label = _MODULE_LABELS.get(export_request.module, export_request.module)
    message = f"{actor_name} solicitó exportar {label} ({export_request.row_count} registros)"
    admins = User.objects.filter(tenant=tenant, role="admin", is_active=True)
    Notification.objects.bulk_create(
        [
            Notification(
                tenant=tenant,
                recipient=admin,
                actor=requester,
                type=Notification.Type.EXPORT_REQUEST_PENDING,
                titulo=f"Solicitud de exportación: {label}",
                message=message,
                metadata={
                    "export_id": str(export_request.id),
                    "module": export_request.module,
                    "row_count": export_request.row_count,
                    "requester": actor_name,
                },
            )
            for admin in admins
        ]
    )


def _notify_requester(tenant, admin, export_request, approved: bool):
    label = _MODULE_LABELS.get(export_request.module, export_request.module)
    if approved:
        ntype = Notification.Type.EXPORT_REQUEST_APPROVED
        titulo = f"Exportación aprobada: {label}"
        message = f"Tu solicitud de exportar {label} fue aprobada"
    else:
        ntype = Notification.Type.EXPORT_REQUEST_REJECTED
        titulo = f"Exportación rechazada: {label}"
        message = f"Tu solicitud de exportar {label} fue rechazada"
    Notification.objects.create(
        tenant=tenant,
        recipient=export_request.requested_by,
        actor=admin,
        type=ntype,
        titulo=titulo,
        message=message,
        metadata={
            "export_id": str(export_request.id),
            "module": export_request.module,
        },
    )


@extend_schema(tags=["Exports"])
class ExportRequestView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, IsAdminOrOperator]

    def post(self, request):
        module = request.data.get("module", "")
        row_count = request.data.get("row_count", 0)

        if module not in _VALID_MODULES:
            return Response(
                {
                    "detail": f'El campo "module" no es válido. Opciones: {", ".join(_VALID_MODULES)}.'
                },
                status=400,
            )
        try:
            row_count = int(row_count)
            if row_count < 0:
                raise ValueError
        except TypeError, ValueError:
            return Response(
                {"detail": 'El campo "row_count" debe ser un número entero positivo.'},
                status=400,
            )

        # A Profesional or Enterprise administrator needs nobody's approval: the request is
        # born approved and no administrator is notified.
        approved = self_approved_export(request.tenant, request.user, module, row_count)
        if approved is not None:
            log_action(
                request.user,
                "EXPORT_REQUEST",
                "ExportRequest",
                approved.pk,
                detail={"module": module, "self_approved": True},
            )
            return Response({"id": str(approved.id), "approved": True}, status=201)

        export_req = ExportRequest.objects.create(
            tenant=request.tenant,
            requested_by=request.user,
            module=module,
            row_count=row_count,
            status=ExportRequest.Status.PENDING,
        )
        log_action(
            request.user,
            "EXPORT_REQUEST",
            "ExportRequest",
            export_req.pk,
            detail={"module": module},
        )

        try:
            _notify_admins_export_pending(request.tenant, request.user, export_req)
        except Exception:
            logger.exception(
                "Error al notificar admins por solicitud de exportación %s", export_req.id
            )

        return Response({"id": str(export_req.id), "approved": False}, status=201)


@extend_schema(tags=["Exports"])
class ExportApproveView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, IsAdminRole]

    def patch(self, request, pk):
        try:
            export_req = ExportRequest.objects.select_related("requested_by").get(
                pk=pk, tenant=request.tenant
            )
        except ExportRequest.DoesNotExist:
            return Response({"detail": "Solicitud no encontrada."}, status=404)

        if export_req.status != ExportRequest.Status.PENDING:
            return Response(
                {"detail": "Solo se pueden aprobar solicitudes en estado pendiente."},
                status=400,
            )

        export_req.status = ExportRequest.Status.APPROVED
        export_req.approved_at = timezone.now()
        export_req.save(update_fields=["status", "approved_at"])
        log_action(
            request.user,
            "EXPORT_APPROVE",
            "ExportRequest",
            export_req.pk,
            detail={"module": export_req.module},
        )

        try:
            _notify_requester(request.tenant, request.user, export_req, approved=True)
        except Exception:
            logger.exception("Error al notificar aprobación de exportación %s", pk)

        return Response({"detail": "Exportación aprobada."})


@extend_schema(tags=["Exports"])
class ExportRejectView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, IsAdminRole]

    def patch(self, request, pk):
        try:
            export_req = ExportRequest.objects.select_related("requested_by").get(
                pk=pk, tenant=request.tenant
            )
        except ExportRequest.DoesNotExist:
            return Response({"detail": "Solicitud no encontrada."}, status=404)

        if export_req.status != ExportRequest.Status.PENDING:
            return Response(
                {"detail": "Solo se pueden rechazar solicitudes en estado pendiente."},
                status=400,
            )

        export_req.status = ExportRequest.Status.REJECTED
        export_req.save(update_fields=["status"])
        log_action(
            request.user,
            "EXPORT_REJECT",
            "ExportRequest",
            export_req.pk,
            detail={"module": export_req.module},
        )

        try:
            _notify_requester(request.tenant, request.user, export_req, approved=False)
        except Exception:
            logger.exception("Error al notificar rechazo de exportación %s", pk)

        return Response({"detail": "Exportación rechazada."})


@extend_schema(tags=["Exports"])
class ExportCheckView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, IsAdminOrOperator]

    def get(self, request):
        module = request.query_params.get("module", "")
        if module not in _VALID_MODULES:
            return Response(
                {
                    "detail": f'El campo "module" no es válido. Opciones: {", ".join(_VALID_MODULES)}.'
                },
                status=400,
            )

        export_req = (
            ExportRequest.objects.filter(
                tenant=request.tenant,
                requested_by=request.user,
                module=module,
                status=ExportRequest.Status.APPROVED,
            )
            .order_by("-approved_at")
            .first()
        )

        # The client asks this before downloading: an export that needs no
        # approval (a Profesional or Enterprise administrator) gets its approved row here, so
        # the client downloads right away with no request step.
        if export_req is None:
            export_req = self_approved_export(request.tenant, request.user, module)

        if export_req:
            return Response({"approved": True, "id": str(export_req.id)})
        return Response({"approved": False, "id": None})


@extend_schema(tags=["Exports"])
class ExportConsumeView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated, IsProfessionalOrEnterprise, IsAdminOrOperator]

    def post(self, request, pk):
        # Conditional UPDATE: two concurrent consumes of one approval cannot both succeed.
        consumed = ExportRequest.objects.filter(
            pk=pk,
            tenant=request.tenant,
            requested_by=request.user,
            status=ExportRequest.Status.APPROVED,
        ).update(status=ExportRequest.Status.CONSUMED)
        if not consumed:
            return Response({"detail": "Solicitud no encontrada o ya consumida."}, status=404)
        log_action(request.user, "EXPORT_CONSUME", "ExportRequest", pk)

        return Response({"detail": "Exportación consumida."})
