import logging
from datetime import timedelta

from django.db.models import Q
from django.http import HttpResponse
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from core.audit import log_action
from core.pagination import FlexiblePageNumberPagination
from notifications import whatsapp
from notifications.labels import MODULE_LABELS
from notifications.models import TENANT_WIDE, Notification, notify_admins
from notifications.serializers import NotificationSerializer
from notifications.services import (
    apply_whatsapp_statuses,
    ensure_notification_plan_access,
    serialize_preferences,
    subscribe_webpush,
    unsubscribe_webpush,
    update_preferences,
)

logger = logging.getLogger(__name__)

_MODULE_LABELS = MODULE_LABELS

# Una importación que el propio backend ya registró (`/animals/import/`,
# `/crops/import/`) no se vuelve a registrar si el cliente, que antes lo hacía
# solo, llama a `log-csv` justo después.
_DEDUPE_WINDOW = timedelta(minutes=2)

_VALID_ACTIONS = {"exportacion", "importacion"}


def _enrich_metadata(notification):
    """
    For notifications with sparse metadata (old format), fetch live object state.
    New notifications already carry full snapshots; old ones only had name/id.
    Returns the best available metadata dict.
    """
    meta = notification.metadata or {}
    # Already rich (new format has 6+ keys)
    if len(meta) > 5:
        return meta

    model = meta.get("model", "")
    obj_id = meta.get("id") or (
        str(notification.referencia_id) if notification.referencia_id else None
    )

    if not obj_id or not model:
        return meta

    tenant = notification.tenant

    try:
        if model == "animal":
            from animals.models import Animal

            obj = Animal.objects.get(pk=obj_id, tenant=tenant)
            return {
                **meta,
                "nombre": obj.name,
                "codigo": obj.code,
                "tipo": obj.type,
                "raza": obj.breed,
                "peso_kg": str(obj.weight_kg),
                "estado_salud": obj.health_status,
                "ubicacion": obj.location,
                "fecha_nacimiento": str(obj.birth_date),
                "precio_compra": str(obj.purchase_price),
                "nota": obj.note or "",
            }
        elif model == "supply":
            from inventory.models import Supply

            obj = Supply.objects.get(pk=obj_id, tenant=tenant)
            return {
                **meta,
                "nombre": obj.name,
                "codigo": obj.code,
                "categoria": obj.category,
                "cantidad": str(obj.quantity),
                "cantidad_minima": str(obj.min_quantity),
                "unidad": obj.unit,
                "proveedor": obj.supplier or "",
                "costo_unitario": str(obj.unit_cost) if obj.unit_cost is not None else None,
                "ultima_compra": str(obj.last_purchase) if obj.last_purchase else None,
            }
        elif model == "tool":
            from inventory.models import Tool

            obj = Tool.objects.get(pk=obj_id, tenant=tenant)
            return {
                **meta,
                "nombre": obj.name,
                "codigo": obj.code,
                "condicion": obj.condition,
                "ultimo_mantenimiento": str(obj.last_maintenance) if obj.last_maintenance else None,
                "costo_adquisicion": (
                    str(obj.purchase_cost) if obj.purchase_cost is not None else None
                ),
                "notas": obj.notes or "",
            }
        elif model == "batch":
            from production.models import ProductionBatch

            obj = ProductionBatch.objects.get(pk=obj_id, tenant=tenant)
            return {
                **meta,
                "codigo_lote": obj.batch_code,
                "fecha": str(obj.date),
                "tipo_producto": obj.product_type,
                "cantidad": str(obj.quantity),
                "unidad": obj.unit,
                "costo": str(obj.cost) if obj.cost is not None else None,
                "precio_venta": str(obj.sale_price) if obj.sale_price is not None else None,
                "notas": obj.notes or "",
            }
        elif model in ("vaccine", "vaccine_record"):
            from health.models import VaccineRecord

            obj = VaccineRecord.objects.select_related("animal").get(pk=obj_id, tenant=tenant)
            return {
                **meta,
                "vacuna": obj.vaccine_name,
                "codigo": obj.code,
                "animal": obj.animal.name,
                "animal_codigo": obj.animal.code,
                "fecha_aplicacion": str(obj.applied_at),
                "fecha_vencimiento": str(obj.expires_at),
                "proxima_dosis_aplicada": obj.next_dose_applied,
                "dosis": str(obj.dose) if obj.dose is not None else None,
                "unidad": obj.unit,
                "resultado": obj.result,
                "costo_tratamiento": (
                    str(obj.treatment_cost) if obj.treatment_cost is not None else None
                ),
            }
    except Exception:
        pass

    return meta


# Notificaciones que el usuario sí ve en su bandeja personal aunque él mismo sea
# el actor (alertas críticas, borrados, sistema, facturación y verificación). Las
# ediciones rutinarias propias quedan en el historial global (`?global=true`).
_IMPORTANT_SELF_TYPES = frozenset(
    {
        Notification.Type.ANIMAL_DELETED,
        Notification.Type.ANIMAL_ENFERMO,
        Notification.Type.SUPPLY_DELETED,
        Notification.Type.STOCK_LOW,
        Notification.Type.STOCK_CRITICO,
        Notification.Type.TOOL_DELETED,
        Notification.Type.BATCH_DELETED,
        Notification.Type.LOTE_SOBRECOSTO,
        Notification.Type.VACCINE_DELETED,
        Notification.Type.VACUNA_HOY,
        Notification.Type.VACUNA_VENCIDA,
        Notification.Type.CROP_DELETED,
        Notification.Type.FACILITY_DELETED,
        Notification.Type.USER_DELETED,
        Notification.Type.SUPPLIER_DELETED,
        Notification.Type.PURCHASE_DELETED,
        Notification.Type.LOSS_DELETED,
        Notification.Type.TRIAL_10_DAYS,
        Notification.Type.TRIAL_5_DAYS,
        Notification.Type.TRIAL_EXPIRED,
        Notification.Type.PLAN_RECOMMENDED,
        Notification.Type.WELCOME,
        Notification.Type.CSV_EXPORT_COMPLETADO,
        Notification.Type.CSV_IMPORT_APPROVED,
        Notification.Type.CSV_IMPORT_REJECTED,
        Notification.Type.EXPORT_REQUEST_PENDING,
        Notification.Type.EXPORT_REQUEST_APPROVED,
        Notification.Type.EXPORT_REQUEST_REJECTED,
        Notification.Type.PLAN_CHANGED,
        Notification.Type.PAYMENT_METHOD_UPDATED,
        Notification.Type.PAYMENT_APPROVED,
        Notification.Type.PAYMENT_DECLINED,
        Notification.Type.VERIFICATION_APPROVED,
        Notification.Type.VERIFICATION_REJECTED,
    }
)


def _user_notifications_qs(user, tenant):
    return (
        Notification.objects.filter(recipient=user, tenant=tenant)
        .exclude(Q(actor=user) & ~Q(type__in=_IMPORTANT_SELF_TYPES))
        .select_related("actor")
        .order_by("read", "-created_at")
    )


@extend_schema(tags=["Notifications"])
class NotificationListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        global_flag = request.query_params.get("global", "false").lower() == "true"

        # El feed global (todas las notificaciones del tenant) es solo para admin.
        # A otro rol se le ignora el flag y recibe sus propias notificaciones, así
        # los consumidores que lo piden para cualquier rol (actividad reciente del
        # dashboard) siguen funcionando sin exponer las de otros usuarios.
        if global_flag and getattr(request.user, "role", None) == User.Role.ADMIN:
            # Una fila por evento: cada evento se guarda una vez por destinatario
            # (`event_id` común), así que se toman las del propio admin y,
            # además, las que no tienen `event_id` (anteriores a esa columna).
            qs = (
                Notification.objects.filter(tenant=request.tenant)
                .filter(Q(recipient=request.user) | Q(event_id__isnull=True))
                .select_related("actor")
                .order_by("-created_at")
            )
            count = qs.count()
        else:
            qs = _user_notifications_qs(request.user, request.tenant)
            count = qs.filter(read=False).count()
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(qs, request, view=self)
        return Response(
            {
                "count": count,
                "total": paginator.page.paginator.count,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
                "notifications": NotificationSerializer(page, many=True).data,
            }
        )


@extend_schema(tags=["Notifications"])
class NotificationRecentView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = _user_notifications_qs(request.user, request.tenant)
        unread_count = qs.filter(read=False).count()
        paginator = FlexiblePageNumberPagination()
        paginator.page_size = 10
        paginator.max_page_size = 10
        page = paginator.paginate_queryset(qs, request, view=self)
        data = NotificationSerializer(page, many=True).data
        # `count` es el tamaño de `results` (máx. 10) y se conserva por compatibilidad;
        # `unread_count` es el total real de no leídas del usuario.
        return Response(
            {
                "results": data,
                "count": len(data),
                "unread_count": unread_count,
                "next": paginator.get_next_link(),
                "previous": paginator.get_previous_link(),
            }
        )


@extend_schema(tags=["Notifications"])
class MarkReadView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        ids = request.data.get("ids", [])
        now = timezone.now()
        if ids:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                id__in=ids,
                read=False,
            ).update(read=True, leida_at=now)
        else:
            Notification.objects.filter(
                recipient=request.user,
                tenant=request.tenant,
                read=False,
            ).update(read=True, leida_at=now)
        return Response({"detail": "ok"})


@extend_schema(tags=["Notifications"])
class NotificationDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def _get_notification(self, request, pk):
        try:
            return Notification.objects.get(
                pk=pk,
                recipient=request.user,
                tenant=request.tenant,
            )
        except Notification.DoesNotExist:
            return None

    def get(self, request, pk):
        n = self._get_notification(request, pk)
        if n is None:
            return Response({"detail": "No encontrado."}, status=404)
        ensure_notification_plan_access(request, n)
        data = NotificationSerializer(n).data
        data["metadata"] = _enrich_metadata(n)
        return Response(data)

    def patch(self, request, pk):
        n = self._get_notification(request, pk)
        if n is None:
            return Response({"detail": "No encontrado."}, status=404)
        if not n.read:
            n.read = True
            n.leida_at = timezone.now()
            n.save(update_fields=["read", "leida_at"])
        return Response(NotificationSerializer(n).data)

    def delete(self, request, pk):
        n = self._get_notification(request, pk)
        if n is None:
            return Response({"detail": "No encontrado."}, status=404)
        n.delete()
        return Response(status=204)


def _export_was_approved(tenant, user, module) -> bool:
    from exports.models import ExportRequest
    from exports.services import needs_approval

    if not needs_approval(tenant, user):
        return True
    return ExportRequest.objects.filter(
        tenant=tenant,
        requested_by=user,
        module=module,
        status__in=[ExportRequest.Status.APPROVED, ExportRequest.Status.CONSUMED],
        approved_at__gte=timezone.now() - timedelta(days=1),
    ).exists()


@extend_schema(tags=["Notifications"])
class LogCsvActivityView(APIView):
    throttle_scope = "export"
    permission_classes = [IsAuthenticated]

    def post(self, request):
        action = request.data.get("action", "")
        module = request.data.get("module", "")
        row_count = request.data.get("row_count")
        created = request.data.get("created")
        updated = request.data.get("updated")

        if action not in _VALID_ACTIONS:
            return Response(
                {"detail": 'El campo "action" debe ser "exportacion" o "importacion".'},
                status=400,
            )
        if module not in _MODULE_LABELS:
            return Response(
                {
                    "detail": f'El campo "module" no es válido. Opciones: {", ".join(_MODULE_LABELS)}.'
                },
                status=400,
            )

        def _as_count(value):
            number = int(value)
            if number < 0:
                raise ValueError
            return number

        try:
            created = _as_count(created) if created is not None else None
            updated = _as_count(updated) if updated is not None else None
            if row_count is None and (created is not None or updated is not None):
                row_count = (created or 0) + (updated or 0)
            row_count = _as_count(row_count)
        except TypeError, ValueError:
            return Response(
                {"detail": 'El campo "row_count" debe ser un número entero positivo.'},
                status=400,
            )

        user = request.user
        actor_name = user.full_name or user.email
        label = _MODULE_LABELS[module]

        if (
            action == "importacion"
            and Notification.objects.filter(
                tenant=request.tenant,
                actor=user,
                recipient=user,
                type=Notification.Type.CSV_IMPORT_REQUEST,
                metadata__module=module,
                metadata__source="server",
                created_at__gte=timezone.now() - _DEDUPE_WINDOW,
            ).exists()
        ):
            return Response({"detail": "Actividad ya registrada."}, status=200)

        if action == "exportacion":
            log_action(
                user,
                "EXPORT",
                label,
                detail={
                    "module": module,
                    "row_count": row_count,
                    "approved": _export_was_approved(request.tenant, user, module),
                },
            )
            ntype = Notification.Type.CSV_EXPORT_COMPLETADO
            titulo = f"Exportación CSV: {label}"
            message = f"{actor_name} exportó {row_count} filas de {label}"
        else:
            ntype = Notification.Type.CSV_IMPORT_REQUEST
            titulo = f"Importación CSV: {label}"
            message = f"{actor_name} importó {row_count} registros en {label}"
            if created is not None or updated is not None:
                parts = []
                if created:
                    parts.append(f"{created} creados")
                if updated:
                    parts.append(f"{updated} actualizados")
                if parts:
                    message += f" ({', '.join(parts)})"

        try:
            notify_admins(
                tenant=request.tenant,
                actor=user,
                ntype=ntype,
                message=message,
                titulo=titulo,
                metadata={
                    "action": action,
                    "module": module,
                    "row_count": row_count,
                    **({"created": created} if created is not None else {}),
                    **({"updated": updated} if updated is not None else {}),
                },
                facility_id=TENANT_WIDE,
            )
        except Exception:
            logger.exception("Error al registrar actividad CSV para tenant %s", request.tenant_id)
            return Response({"detail": "Error interno al registrar la actividad."}, status=500)

        return Response({"detail": "Actividad registrada."}, status=201)


@extend_schema(tags=["Notifications"])
class NotificationPreferencesView(APIView):
    """Preferencias de aviso del propio usuario (WhatsApp, opt-in)."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(serialize_preferences(request.user))

    def patch(self, request):
        return Response(update_preferences(request.user, request.data))


@extend_schema(tags=["Notifications"])
class WebPushSubscribeView(APIView):
    """Registra la suscripción Web Push del navegador/PWA del usuario."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        user_agent = request.headers.get("User-Agent", "")
        return Response(
            subscribe_webpush(request.user, request.data, user_agent=user_agent),
            status=201,
        )


@extend_schema(tags=["Notifications"])
class WebPushUnsubscribeView(APIView):
    """Elimina la suscripción Web Push del navegador/PWA del usuario."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        return Response(unsubscribe_webpush(request.user, request.data), status=200)


@extend_schema(tags=["Notifications"])
class WhatsAppWebhookView(APIView):
    """Webhook de Meta para verificación de suscripción (`GET`) y estados de entrega (`POST`)."""

    authentication_classes = []
    permission_classes = []
    # Public endpoint: capped per IP. Generous, since Meta posts every delivery status.
    throttle_scope = "whatsapp_webhook"

    def get(self, request):
        challenge = whatsapp.verify_webhook_challenge(
            request.query_params.get("hub.mode"),
            request.query_params.get("hub.verify_token"),
            request.query_params.get("hub.challenge"),
        )
        if challenge is None:
            logger.warning("WhatsApp webhook: invalid challenge verification")
            return Response({"detail": "Verificación inválida."}, status=403)
        return HttpResponse(challenge, content_type="text/plain", status=200)

    def post(self, request):
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not whatsapp.verify_webhook_signature(signature, request.body):
            logger.warning("WhatsApp webhook: invalid signature")
            return Response({"detail": "Firma inválida."}, status=403)
        updated = apply_whatsapp_statuses(request.data)
        return Response({"detail": "OK.", "updated": updated}, status=200)
