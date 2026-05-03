from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError


class TenantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self._jwt_auth = JWTAuthentication()

    def __call__(self, request):
        request.tenant = None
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
                            request.tenant = Tenant.objects.filter(
                                id=tenant_id, active=True
                            ).first()
                    except (ValueError, TypeError):
                        pass
            except (InvalidToken, TokenError):
                pass
        return self.get_response(request)
