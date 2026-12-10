import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from billing import services, wompi_service
from billing.models import Payment, PaymentMethod, WompiEvent
from billing.serializers import PaymentMethodSerializer, PaymentSerializer
from core import plan_limits
from core.audit import log_action
from core.models import Tenant
from core.permissions import IsAdminRole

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
        #
        # Solo para el admin, igual que `payment-method/` y `payments/`: este
        # endpoint lo lee todo rol (plan, topes y módulos salen de aquí), así
        # que a los demás les llega la respuesta completa menos los datos de
        # la tarjeta y los pagos (`null`, `null` y lista vacía, con las mismas
        # claves, para que un cliente anterior no se rompa).
        sees_payment_details = IsAdminRole().has_permission(request, self)
        payment_method = PaymentMethod.objects.filter(tenant=tenant).first()
        # Solo cuenta como método de pago la tarjeta que se puede cobrar. Una
        # guardada antes de las fuentes de pago de Wompi no se puede: para el
        # cliente es "sin tarjeta" (`has_payment_method=false`, como la trata
        # el cobro) y `payment_method_needs_update` le dice a la pantalla que
        # pida ingresarla de nuevo. La marca y los últimos 4 siguen viajando
        # para poder nombrarla.
        chargeable = payment_method is not None and payment_method.is_chargeable
        card = payment_method if sees_payment_details else None
        recent = (
            Payment.objects.filter(tenant=tenant).order_by("-created_at")[:3]
            if sees_payment_details
            else []
        )

        return Response(
            {
                "plan": tenant.plan,
                "operation_type": tenant.operation_type,
                # Topes y uso actual de usuarios y sedes, y el plan al que hay
                # que subir para ampliarlos (`next_plan`, null en enterprise).
                "limits": plan_limits.plan_limits(tenant),
                # El módulo Herramientas solo existe en profesional y enterprise.
                "tools_enabled": plan_limits.tools_enabled(tenant.plan),
                # Plans that can be activated today; the client hides the upgrade offers of the rest.
                "sellable_plans": [p.strip().lower() for p in settings.SELLABLE_PLANS],
                "is_trial": is_trial,
                "trial_ends_at": trial_ends,
                "trial_expired": expired,
                "days_remaining": days_left,
                "active": tenant.active,
                "billing_status": tenant.billing_status,
                "next_billing_date": tenant.next_billing_date,
                "has_payment_method": chargeable,
                "payment_method_needs_update": payment_method is not None and not chargeable,
                "last_four": card.last_four if card else None,
                "card_brand": card.card_brand if card else None,
                "cancellation_requested_at": tenant.cancellation_requested_at,
                "cancellation_effective_at": tenant.cancellation_effective_at,
                # Solo el código: el nombre del vendedor no se expone al cliente.
                "referral_code": tenant.referral_code,
                "referral_editable": services.referral_editable(tenant),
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
                {"detail": f"Tipo de operación inválido. Opciones: {', '.join(valid)}."},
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

        raw_code = request.data.get("license_code", "")
        code_str = raw_code.strip().upper() if isinstance(raw_code, str) else ""
        if not code_str:
            return Response({"detail": "Código requerido."}, status=400)

        try:
            license_code = services.redeem_license(request.tenant, code_str)
        except services.PlanNotSellable as exc:
            return Response({"detail": exc.detail, "code": "plan_not_available"}, status=400)
        if license_code is None:
            return Response({"detail": "Código inválido o ya utilizado."}, status=400)

        return Response(
            {
                "detail": f"Plan {license_code.plan} activado correctamente.",
                "plan": license_code.plan,
            }
        )


@extend_schema(tags=["Billing"])
class ReferralCodeView(APIView):
    """Fija el código de referido del tenant (set-once, solo admin).

    Lo usa el onboarding de Google (cuenta recién creada, sin código) y la
    pantalla de Suscripción para quien se registró sin código. El tenant sale
    del JWT. Una vez hay un pago aprobado ya no se puede fijar: la comisión de
    ese pago se calculó sin código.
    """

    permission_classes = [IsAuthenticated, IsAdminRole]
    throttle_scope = "billing_referral"

    def post(self, request):
        raw_code = request.data.get("referral_code", "")
        code = raw_code.strip() if isinstance(raw_code, str) else ""
        if not code:
            return Response(
                {
                    "detail": "Escribe un código de referido.",
                    "errors": {"referral_code": ["Escribe un código de referido."]},
                },
                status=400,
            )

        tenant = request.tenant
        if tenant.referral_code != code.upper() and not services.referral_editable(tenant):
            if tenant.referral_code:
                return Response({"detail": services.REFERRAL_ALREADY_SET_MSG}, status=400)
            return Response(
                {"detail": "Ya tienes pagos aprobados: no puedes agregar un código de referido."},
                status=400,
            )

        try:
            saved = services.apply_referral_code(tenant, code)
        except ValidationError as exc:
            # El handler global resume los errores de campo en un `detail`
            # genérico; aquí el cliente necesita leer el motivo concreto.
            message = services.REFERRAL_INVALID_MSG
            if isinstance(exc.detail, dict) and "detail" in exc.detail:
                message = str(exc.detail["detail"])
            return Response({"detail": message, "errors": {"referral_code": [message]}}, status=400)
        log_action(request.user, "UPDATE", "Tenant", tenant.pk)
        return Response(
            {"detail": "Código de referido guardado.", "referral_code": saved}, status=200
        )


_ACCEPTANCE_TOKEN_MAX_LENGTH = 4000


def _text(value) -> str:
    """El campo como texto sin espacios, o vacío si no vino como texto."""
    return value.strip() if isinstance(value, str) else ""


@extend_schema(tags=["Billing"])
class PaymentMethodView(APIView):
    # También la lectura: la marca y los últimos 4 de la tarjeta son del
    # administrador, no de cualquier rol del tenant.
    permission_classes = [IsAuthenticated, IsAdminRole]
    throttle_scope = "billing_payment_method"

    def get_throttles(self):
        # Solo el alta tiene cupo: cada POST crea una fuente de pago en Wompi
        # con la llave privada del comercio, y sin tope serviría para probar
        # tarjetas ajenas a nuestra costa. Leer y quitar no llaman a nadie con
        # datos del usuario.
        if self.request.method != "POST":
            return []
        return super().get_throttles()

    def get(self, request):
        try:
            pm = request.tenant.payment_method
        except PaymentMethod.DoesNotExist:
            return Response({"detail": "No tienes método de pago registrado."}, status=404)
        return Response(PaymentMethodSerializer(pm).data)

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        wompi_token = _text(data.get("wompi_token"))
        last_four = _text(data.get("last_four"))
        card_brand = _text(data.get("card_brand"))
        acceptance_token = _text(data.get("acceptance_token"))
        accept_personal_auth = _text(data.get("accept_personal_auth"))

        errors = {}
        if not wompi_token:
            errors["wompi_token"] = ["Este campo es requerido."]
        elif len(wompi_token) > 100:
            errors["wompi_token"] = ["El token de la tarjeta no es válido."]
        if len(last_four) != 4 or not last_four.isdigit():
            errors["last_four"] = ["Debe tener exactamente 4 dígitos."]
        if not card_brand:
            errors["card_brand"] = ["Este campo es requerido."]
        elif len(card_brand) > 20:
            errors["card_brand"] = ["La marca de la tarjeta no es válida."]
        # El pagador debe aceptar en pantalla los dos documentos de Wompi; sin
        # sus tokens Wompi no crea la fuente de pago. Son JWT de unos cientos de
        # caracteres: el tope evita reenviarle a Wompi un cuerpo arbitrario.
        if not acceptance_token or len(acceptance_token) > _ACCEPTANCE_TOKEN_MAX_LENGTH:
            errors["acceptance_token"] = ["Debes aceptar los términos y condiciones de Wompi."]
        if not accept_personal_auth or len(accept_personal_auth) > _ACCEPTANCE_TOKEN_MAX_LENGTH:
            errors["accept_personal_auth"] = [
                "Debes autorizar el tratamiento de tus datos personales."
            ]
        if errors:
            return Response({"detail": "Datos de tarjeta inválidos.", "errors": errors}, status=400)

        # Crea la fuente de pago en Wompi y solo guarda si queda usable; el
        # resto de casos sale como `PaymentMethodError` (ver el servicio).
        pm = services.register_payment_method(
            request.tenant,
            wompi_token,
            last_four,
            card_brand,
            acceptance_token,
            accept_personal_auth,
        )
        return Response(PaymentMethodSerializer(pm).data, status=201)

    def delete(self, request):
        tenant = request.tenant
        try:
            pm = tenant.payment_method
        except PaymentMethod.DoesNotExist:
            return Response({"detail": "No tienes método de pago registrado."}, status=404)
        # Cuándo pasa a moroso (y cuándo no) vive en el servicio.
        services.remove_payment_method(tenant, pm)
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
    permission_classes = [IsAuthenticated, IsAdminRole]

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

        return self._handle(event, tx, reference, wompi_status, wompi_tx_id)

    @transaction.atomic
    def _handle(self, event, tx, reference, wompi_status, wompi_tx_id):
        """Stored and applied together: a failure leaves no half-recorded event."""
        stored, created = WompiEvent.objects.get_or_create(
            transaction_id=str(wompi_tx_id),
            status=str(wompi_status),
            event_timestamp=int(event.get("timestamp") or 0),
            defaults={
                "event": event["event"],
                "reference": str(reference),
                "amount_in_cents": tx.get("amount_in_cents"),
                "currency": str(tx.get("currency") or ""),
                "environment": str(event.get("environment") or ""),
                "outcome": WompiEvent.Outcome.IGNORED,
            },
        )
        if not created:
            logger.info("Wompi webhook: repeated event for transaction %s", wompi_tx_id)
            return Response({"detail": "OK."}, status=200)

        def finish(outcome, detail="", payment=None):
            stored.outcome, stored.detail, stored.payment = outcome, detail[:200], payment
            stored.save(update_fields=["outcome", "detail", "payment"])

        try:
            payment = Payment.objects.select_related("tenant").get(wompi_reference=reference)
        except Payment.DoesNotExist:
            logger.warning("Wompi webhook: payment not found")
            finish(WompiEvent.Outcome.UNKNOWN_PAYMENT)
            return Response({"detail": "Pago no encontrado."}, status=200)

        environment = event.get("environment")
        mismatch = services.transaction_mismatch(payment, tx)
        if environment and environment != wompi_service.expected_environment():
            mismatch = f"environment {environment} != {wompi_service.expected_environment()}"
        if mismatch:
            # Signed but not about this charge: never applied. 200 so Wompi stops retrying.
            logger.error("Wompi webhook: event does not match charge %s: %s", reference, mismatch)
            finish(WompiEvent.Outcome.MISMATCH, mismatch, payment)
            return Response({"detail": "El evento no coincide con el cobro."}, status=200)

        services.apply_wompi_transaction(payment, wompi_status, wompi_tx_id)
        finish(WompiEvent.Outcome.APPLIED, payment=payment)
        return Response({"detail": "OK."}, status=200)
