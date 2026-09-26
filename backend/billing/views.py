import logging
from datetime import timedelta

from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from core.audit import log_action
from core.models import Tenant
from core.permissions import IsAdminRole

from . import services, wompi_service
from .models import LicenseCode, Payment, PaymentMethod
from .serializers import PaymentMethodSerializer, PaymentSerializer

logger = logging.getLogger(__name__)


@extend_schema(tags=["Billing"])
class TenantStatusView(APIView):
    """Estado de la cuenta: plan, facturación y tipo de operación.

    El tipo de operación no es un dato de facturación, pero vive aquí porque
    este es el único endpoint que el cliente ya consulta para saber qué le
    corresponde ver. Publicarlo en una ruta aparte obligaría al frontend a
    pedir dos veces lo mismo antes de pintar el menú.
    """

    def get_permissions(self):
        if self.request.method == "PATCH":
            return [IsAuthenticated(), IsAdminRole()]
        return [IsAuthenticated()]

    def get(self, request):
        tenant = request.tenant
        now = timezone.now()
        trial_ends = tenant.trial_ends_at
        is_trial = trial_ends is not None
        expired = is_trial and now > trial_ends
        days_left = max(0, (trial_ends - now).days) if is_trial and not expired else None

        # La marca y los últimos 4 viajan aquí porque la pantalla de
        # Suscripción ya pinta la tarjeta con esta respuesta; sin ellos tenía
        # que pedir `payment-method/` aparte o mostrar "•••• undefined".
        payment_method = PaymentMethod.objects.filter(tenant=tenant).first()
        recent = Payment.objects.filter(tenant=tenant).order_by("-created_at")[:3]

        return Response(
            {
                "plan": tenant.plan,
                "operation_type": tenant.operation_type,
                "is_trial": is_trial,
                "trial_ends_at": trial_ends,
                "trial_expired": expired,
                "days_remaining": days_left,
                "active": tenant.active,
                "billing_status": tenant.billing_status,
                "next_billing_date": tenant.next_billing_date,
                "has_payment_method": payment_method is not None,
                "last_four": payment_method.last_four if payment_method else None,
                "card_brand": payment_method.card_brand if payment_method else None,
                "cancellation_requested_at": tenant.cancellation_requested_at,
                "cancellation_effective_at": tenant.cancellation_effective_at,
                "recent_payments": PaymentSerializer(recent, many=True).data,
            }
        )

    def patch(self, request):
        tenant = request.tenant
        operation_type = request.data.get("operation_type")

        if operation_type is None:
            return Response({"detail": 'Debes enviar el campo "operation_type".'}, status=400)

        valid = Tenant.OperationType.values
        if operation_type not in valid:
            return Response(
                {"detail": f'Tipo de operación inválido. Opciones: {", ".join(valid)}.'},
                status=400,
            )

        tenant.operation_type = operation_type
        tenant.save(update_fields=["operation_type"])
        log_action(request.user, "UPDATE", "Tenant", tenant.pk)

        return Response({"operation_type": tenant.operation_type})


@extend_schema(tags=["Billing"])
class ActivateLicenseView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.role != "admin":
            return Response(
                {"detail": "Solo el administrador puede activar licencias."}, status=403
            )

        code_str = request.data.get("license_code", "").strip().upper()
        if not code_str:
            return Response({"detail": "Código requerido."}, status=400)

        try:
            license = LicenseCode.objects.get(code=code_str, is_used=False)
        except LicenseCode.DoesNotExist:
            return Response({"detail": "Código inválido o ya utilizado."}, status=400)

        tenant = request.tenant
        services.activate_license(tenant, license.plan)

        license.is_used = True
        license.used_by = tenant
        license.used_at = timezone.now()
        license.save()

        from accounts.models import User

        User.objects.filter(tenant=tenant).update(subscription_status="active")

        return Response(
            {
                "detail": f"Plan {license.plan} activado correctamente.",
                "plan": license.plan,
            }
        )


@extend_schema(tags=["Billing"])
class PaymentMethodView(APIView):
    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsAdminRole()]

    def get(self, request):
        try:
            pm = request.tenant.payment_method
        except PaymentMethod.DoesNotExist:
            return Response({"detail": "No tienes método de pago registrado."}, status=404)
        return Response(PaymentMethodSerializer(pm).data)

    def post(self, request):
        wompi_token = request.data.get("wompi_token", "").strip()
        last_four = request.data.get("last_four", "").strip()
        card_brand = request.data.get("card_brand", "").strip()

        errors = {}
        if not wompi_token:
            errors["wompi_token"] = "Este campo es requerido."
        if not last_four or len(last_four) != 4:
            errors["last_four"] = "Debe tener exactamente 4 dígitos."
        if not card_brand:
            errors["card_brand"] = "Este campo es requerido."
        if errors:
            return Response({"detail": "Datos de tarjeta inválidos.", "errors": errors}, status=400)

        pm = services.save_payment_method(request.tenant, wompi_token, last_four, card_brand)
        return Response(PaymentMethodSerializer(pm).data, status=201)

    def delete(self, request):
        tenant = request.tenant
        try:
            pm = tenant.payment_method
        except PaymentMethod.DoesNotExist:
            return Response({"detail": "No tienes método de pago registrado."}, status=404)
        pm.delete()

        # Quitar la tarjeta es la cancelación de facto que intenta un cliente.
        # Antes no tocaba el estado de facturación, así que el plan seguía
        # 'active' y el servicio quedaba gratis de forma indefinida. Se marca
        # moroso salvo que ya haya una cancelación programada, que tiene su
        # propio calendario y no debe degradarse antes de tiempo.
        if tenant.billing_status == "active" and not tenant.has_scheduled_cancellation:
            services.mark_past_due(tenant)

        return Response(status=204)


@extend_schema(tags=["Billing"])
class SubscriptionCancelView(APIView):
    """Cancelación programada con el aviso de 30 días que prometen los Términos.

    El servicio no se corta al pedirla: sigue activo y sin cobrarse hasta la
    fecha efectiva, y hasta entonces se puede revocar.
    """

    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request):
        tenant = request.tenant

        if tenant.billing_status == "cancelled":
            return Response({"detail": "Tu suscripción ya está cancelada."}, status=400)

        already_scheduled = tenant.has_scheduled_cancellation
        services.schedule_cancellation(tenant)

        return Response(
            {
                "detail": (
                    "Tu suscripción ya estaba programada para cancelarse."
                    if already_scheduled
                    else "Cancelación programada. Conservas el servicio hasta la fecha indicada."
                ),
                "cancellation_requested_at": tenant.cancellation_requested_at,
                "cancellation_effective_at": tenant.cancellation_effective_at,
                "notice_days": services.CANCELLATION_NOTICE_DAYS,
            },
            status=200,
        )

    def delete(self, request):
        tenant = request.tenant

        if not tenant.has_scheduled_cancellation:
            return Response({"detail": "No tienes ninguna cancelación programada."}, status=404)

        if tenant.billing_status == "cancelled":
            # La cancelación ya surtió efecto: no queda nada que revocar. Antes
            # respondía "continúa con normalidad" pero dejaba `cancelled` y sin
            # fecha de cobro, o sea solo lectura para siempre.
            return Response(
                {
                    "detail": (
                        "Tu suscripción ya se canceló y no se puede revocar. "
                        "Activa una licencia o escríbenos para reactivarla."
                    )
                },
                status=400,
            )

        services.revoke_cancellation(tenant)
        return Response(
            {
                "detail": "Cancelación revocada. Tu suscripción continúa con normalidad.",
                "next_billing_date": tenant.next_billing_date,
            },
            status=200,
        )


class _PaymentPagination(PageNumberPagination):
    page_size = 20
    max_page_size = 20


@extend_schema(tags=["Billing"])
class PaymentListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        qs = Payment.objects.filter(tenant=request.tenant).order_by("-created_at")
        paginator = _PaymentPagination()
        page = paginator.paginate_queryset(qs, request)
        serializer = PaymentSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


@extend_schema(tags=["Billing"])
class WompiWebhookView(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request):
        signature = request.headers.get("X-Event-Checksum", "")
        if not wompi_service.verify_webhook_signature(signature, request.body):
            logger.warning("Wompi webhook: invalid signature")
            return Response({"detail": "Firma inválida."}, status=400)

        event = request.data
        if event.get("event") != "transaction.updated":
            return Response({"detail": "Evento ignorado."}, status=200)

        try:
            tx = event["data"]["transaction"]
            reference = tx["reference"]
            wompi_status = tx["status"]
            wompi_tx_id = tx.get("id", "")
        except KeyError, TypeError:
            logger.warning("Wompi webhook: malformed payload")
            return Response({"detail": "Payload inválido."}, status=200)

        try:
            payment = Payment.objects.select_related("tenant").get(wompi_reference=reference)
        except Payment.DoesNotExist:
            logger.warning("Wompi webhook: payment not found for reference %s", reference)
            return Response({"detail": "Pago no encontrado."}, status=200)

        tenant = payment.tenant
        today = timezone.localdate()

        if wompi_status == "APPROVED":
            payment.status = Payment.Status.APPROVED
            payment.wompi_transaction_id = wompi_tx_id
            payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
            tenant.billing_status = "active"
            tenant.next_billing_date = today + timedelta(days=30)
            tenant.trial_ends_at = None
            tenant.save(update_fields=["billing_status", "next_billing_date", "trial_ends_at"])

        elif wompi_status in ("DECLINED", "VOIDED"):
            payment.status = Payment.Status.DECLINED
            payment.wompi_transaction_id = wompi_tx_id
            payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
            tenant.billing_status = "past_due"
            tenant.save(update_fields=["billing_status"])

        return Response({"detail": "OK."}, status=200)
