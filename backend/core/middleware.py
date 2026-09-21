import logging

from django.http import JsonResponse
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError

logger = logging.getLogger(__name__)


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self._jwt_auth = JWTAuthentication()

    def __call__(self, request):
        request.tenant = None
        request.authenticated_user = None
        auth_header = request.META.get("HTTP_AUTHORIZATION", "")
        if auth_header.startswith("Bearer "):
            try:
                validated = self._jwt_auth.get_validated_token(
                    self._jwt_auth.get_raw_token(self._jwt_auth.get_header(request))
                )
                tenant_id = validated.get("tenant_id")
                user_id = validated.get("user_id")
                if tenant_id and user_id:
                    try:
                        from accounts.models import User
                        from core.models import Tenant

                        user = User.objects.filter(
                            pk=user_id, tenant_id=tenant_id, is_active=True
                        ).first()
                        if user is not None:
                            request.authenticated_user = user
                            request.tenant = Tenant.objects.filter(
                                id=tenant_id, active=True
                            ).first()
                    except (ValueError, TypeError):
                        logger.warning(
                            "Malformed tenant_id or user_id in JWT payload",
                            exc_info=True,
                        )
            except (InvalidToken, TokenError):
                # Expected for expired/invalid tokens — not an error
                logger.debug("JWT validation failed in TenantMiddleware", exc_info=True)
        return self.get_response(request)


class TrialExpiredMiddleware:
    """Blocks write requests when billing_status is past_due/cancelled or trial has expired."""

    WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
    EXEMPT_PATHS = frozenset(
        {
            "/api/v1/auth/login/",
            "/api/v1/auth/register/",
            "/api/v1/auth/refresh/",
            "/api/v1/auth/confirm-email/",
            "/api/v1/auth/resend-confirmation/",
            "/api/v1/auth/google/",
            "/api/v1/auth/forgot-password/",
            "/api/v1/auth/reset-password/",
            "/api/v1/auth/logout/",
            "/api/v1/auth/users/me/change-password/",
            "/api/v1/billing/activate/",
            "/api/v1/billing/payment-method/",
            # Un moroso tiene que poder cancelar para dejar de acumular cobros, y
            # revocar esa cancelación si se pone al día.
            "/api/v1/billing/cancel/",
            "/api/v1/billing/webhook/",
            "/api/v1/health/",
            "/api/v1/waitlist/",
        }
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in self.WRITE_METHODS and request.path not in self.EXEMPT_PATHS:
            tenant = getattr(request, "tenant", None)
            user = getattr(request, "authenticated_user", None)
            if tenant and user:
                from django.utils import timezone as tz

                billing_status = tenant.billing_status
                trial_ends_at = tenant.trial_ends_at

                blocked = billing_status in ("past_due", "cancelled")
                if (
                    not blocked
                    and billing_status == "trial"
                    and trial_ends_at is not None
                    and tz.now() > trial_ends_at
                ):
                    blocked = True

                if blocked:
                    return JsonResponse(
                        {
                            "detail": (
                                "Tu acceso es de solo lectura. "
                                "Actualiza tu método de pago para continuar."
                            ),
                            "billing_status": billing_status,
                        },
                        status=403,
                    )
        return self.get_response(request)
