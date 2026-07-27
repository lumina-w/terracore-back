import logging

from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

logger = logging.getLogger(__name__)

from .models import User
from .serializers import (
    ConfirmEmailSerializer,
    CustomTokenObtainPairSerializer,
    ForgotPasswordSerializer,
    GoogleOAuthSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
)
from .services import blacklist_refresh_token


@extend_schema(tags=["Auth"])
class LoginView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]
    throttle_scope = 'auth_login'


@extend_schema(tags=["Auth"])
class RefreshView(TokenRefreshView):
    permission_classes = [AllowAny]


@extend_schema(
    tags=["Auth"],
    request=inline_serializer("LogoutRequest", {"refresh": serializers.CharField()}),
    responses={205: None, 400: inline_serializer("LogoutError", {"detail": serializers.CharField()})},
)
class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        token_str = request.data.get("refresh")
        if not token_str:
            return Response(
                {"detail": "Refresh token requerido."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            blacklist_refresh_token(token_str)
        except TokenError:
            return Response(
                {"detail": "Token inválido o expirado."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(status=status.HTTP_205_RESET_CONTENT)


@extend_schema(tags=["Auth"])
class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_register'

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(
            {"detail": "Usuario registrado. Verifica tu email para confirmar."},
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"])
class ConfirmEmailView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_email_confirm'

    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tokens = serializer.save()
        return Response(tokens, status=status.HTTP_200_OK)


@extend_schema(tags=["Auth"])
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_password_reset'

    def post(self, request):
        import secrets

        from .models import PasswordResetToken
        from .services import send_password_reset_email

        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"]
        from .models import User as _User
        try:
            user = _User.objects.get(email=email, is_active=True)
            token_str = secrets.token_hex(32)
            PasswordResetToken.objects.create(user=user, token=token_str)
            try:
                send_password_reset_email(user, token_str)
            except Exception:
                logger.exception("Failed to send password reset email to %s", email)
        except _User.DoesNotExist:
            pass

        return Response(
            {"detail": "Si el email existe, te enviamos un enlace de recuperación."},
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=["Auth"])
class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_password_reset'

    def post(self, request):
        from django.db import transaction
        from django.utils import timezone

        from .models import PasswordResetToken

        serializer = ResetPasswordSerializer(data=request.data)
        if not serializer.is_valid():
            errors = serializer.errors
            token_errors = errors.get("token", [])
            pw_errors = errors.get("new_password", [])
            if token_errors:
                return Response({"detail": token_errors[0]}, status=status.HTTP_400_BAD_REQUEST)
            if pw_errors:
                return Response(
                    {"detail": " ".join(str(e) for e in pw_errors)},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        reset_token = serializer.validated_data["_reset_token"]
        new_password = serializer.validated_data["new_password"]
        user = reset_token.user

        with transaction.atomic():
            user.set_password(new_password)
            user.save()
            reset_token.used_at = timezone.now()
            reset_token.save()
            PasswordResetToken.objects.filter(
                user=user, used_at__isnull=True
            ).exclude(pk=reset_token.pk).update(used_at=timezone.now())

        return Response({"detail": "Tu contraseña se restableció correctamente."}, status=status.HTTP_200_OK)


@extend_schema(tags=["Auth"])
class ResendConfirmationView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_email_confirm'

    def post(self, request):
        from django.core.cache import cache

        from .models import EmailConfirmationToken
        from .services import send_confirmation_email

        email = request.data.get("email", "").strip().lower()
        if not email:
            return Response({"detail": "Email requerido."}, status=status.HTTP_400_BAD_REQUEST)

        cache_key = f"resend_confirmation:{email}"
        attempts = cache.get(cache_key, 0)
        if attempts >= 3:
            return Response(
                {"detail": "Demasiados intentos. Espera 1 hora antes de volver a intentarlo."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Respuesta idéntica exista o no la cuenta, y esté o no confirmada:
        # antes distinguía los tres casos, así que este endpoint público servía
        # para averiguar qué correos tienen cuenta en TerraCore.
        user = User.objects.filter(email=email, is_active=False).first()
        if user is not None:
            token = EmailConfirmationToken.create_for_user(user)
            try:
                send_confirmation_email(user.email, token.code)
            except Exception:
                logger.exception("Failed to resend confirmation email to %s", email)

        cache.set(cache_key, attempts + 1, timeout=3600)

        return Response(
            {"detail": "Si la cuenta existe y está pendiente, te enviamos el código."},
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=["Auth"])
class GoogleOAuthView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = 'auth_google'

    def post(self, request):
        serializer = GoogleOAuthSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tokens = serializer.create(serializer.validated_data)
        return Response(tokens, status=status.HTTP_200_OK)


import secrets

from core.permissions import IsAdminRole

from .models import PasswordResetToken
from .serializers_users import (
    MeSerializer,
    UserCreateSerializer,
    UserListSerializer,
    UserUpdateSerializer,
)


@extend_schema(tags=["Users"])
class UserListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsAdminRole()]

    def get(self, request):
        from core.pagination import FlexiblePageNumberPagination
        qs = User.objects.filter(tenant=request.tenant).order_by('date_joined')
        position = request.query_params.get('position', '').strip().lower()
        if position:
            qs = qs.filter(position__icontains=position)
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(qs, request)
        return paginator.get_paginated_response(UserListSerializer(page, many=True).data)

    def post(self, request):
        if request.user.plan in ('trial', 'semilla'):
            count = User.objects.filter(tenant=request.tenant).count()
            if count >= 5:
                return Response(
                    {
                        'detail': (
                            f'Alcanzaste el límite de 5 usuarios en tu plan {request.user.plan.upper()}. '
                            'Mejora a Profesional para agregar más miembros a tu equipo.'
                        ),
                        'current_count': count,
                        'limit': 5,
                        'plan': request.user.plan.upper(),
                        'upgrade_url': 'https://terracoreapp.co/#precios',
                    },
                    status=400,
                )
        elif request.user.plan == 'profesional':
            count = User.objects.filter(tenant=request.tenant).count()
            if count >= 10:
                return Response(
                    {
                        'detail': (
                            f'Alcanzaste el límite de 10 usuarios en tu plan {request.user.plan.upper()}. '
                            'Mejora a Enterprise para agregar más miembros a tu equipo.'
                        ),
                        'current_count': count,
                        'limit': 10,
                        'plan': request.user.plan.upper(),
                        'upgrade_url': 'https://terracoreapp.co/#precios',
                    },
                    status=400,
                )
        serializer = UserCreateSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        from accounts.models import User as _User

        from .services import send_password_reset_email

        # El plan lo hereda del tenant. Con el default del modelo (`trial`) un
        # usuario invitado por un tenant Profesional nacía sin acceso a lo que
        # ese plan incluye, porque los permisos autorizan contra `User.plan`.
        user = _User(
            tenant=request.tenant,
            plan=request.tenant.plan,
            **serializer.validated_data,
        )
        # Contraseña inutilizable: el acceso se establece con el enlace que
        # recibe el propio usuario. Antes se devolvía una contraseña temporal
        # en claro en el cuerpo de la respuesta, que acababa en el historial
        # del navegador del admin y en cualquier captura o log intermedio.
        user.set_unusable_password()
        user.is_active = True
        user.must_change_password = True
        user.save()

        token_str = secrets.token_hex(32)
        PasswordResetToken.objects.create(user=user, token=token_str)
        invitation_sent = True
        try:
            send_password_reset_email(user, token_str)
        except Exception:
            invitation_sent = False
            logger.exception(
                'No se pudo enviar la invitación de acceso a %s', user.email
            )

        return Response(
            {
                'user': UserListSerializer(user).data,
                'email': user.email,
                'invitation_sent': invitation_sent,
                'detail': (
                    f'Enviamos a {user.email} un enlace para crear su contraseña.'
                    if invitation_sent
                    else 'Usuario creado, pero no pudimos enviar el correo. '
                         'Usa "Restablecer contraseña" para reenviar la invitación.'
                ),
            },
            status=201,
        )


@extend_schema(tags=["Users"])
class UserDetailView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def _get_user(self, request, pk):
        from django.shortcuts import get_object_or_404

        from accounts.models import User as _User
        return get_object_or_404(_User, pk=pk, tenant=request.tenant)

    def get(self, request, pk):
        user = self._get_user(request, pk)
        return Response(UserListSerializer(user).data)

    def patch(self, request, pk):
        if str(pk) == str(request.user.id):
            restricted = {k for k in request.data if k in ('role', 'is_active')}
            if restricted:
                return Response(
                    {'detail': 'No puedes modificar tu propio rol ni estado.'},
                    status=403
                )
        user = self._get_user(request, pk)
        serializer = UserUpdateSerializer(
            user, data=request.data, partial=True, context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(UserListSerializer(user).data)

    def delete(self, request, pk):
        if str(pk) == str(request.user.id):
            return Response(
                {'detail': 'No puedes eliminar tu propia cuenta.'},
                status=403
            )
        user = self._get_user(request, pk)
        user.delete()
        return Response(status=204)


@extend_schema(tags=["Users"])
class UserResetPasswordView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request, pk):
        if str(pk) == str(request.user.id):
            return Response(
                {'detail': 'Usa "Cambiar contraseña" en tu perfil.'},
                status=403
            )
        from django.shortcuts import get_object_or_404

        from accounts.models import User as _User

        from .services import send_password_reset_email
        user = get_object_or_404(_User, pk=pk, tenant=request.tenant)
        token_str = secrets.token_hex(24)
        PasswordResetToken.objects.create(user=user, token=token_str)
        send_password_reset_email(user, token_str)
        return Response({'detail': f'Enlace enviado a {user.email}.'})


@extend_schema(tags=["Users"])
class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    def patch(self, request):
        farm_name         = request.data.get('farm_name', '').strip()
        nit               = request.data.get('nit', None)
        company_direction = request.data.get('company_direction', None)
        serializer = MeSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        if request.user.role == 'admin' and request.user.tenant:
            from core.models import Company
            if farm_name:
                request.user.tenant.name = farm_name
                request.user.tenant.save()
            if nit is not None or company_direction is not None:
                company = request.user.tenant.companies.order_by('created_at').first()
                if company is None:
                    company = Company.objects.create(
                        tenant=request.user.tenant,
                        owner=request.user,
                        nombre_legal=request.user.tenant.name,
                    )
                update_fields = []
                if nit is not None:
                    company.nit = nit.strip()
                    update_fields.append('nit')
                if company_direction is not None:
                    company.direction = company_direction.strip()
                    update_fields.append('direction')
                company.save(update_fields=update_fields)
        return Response(MeSerializer(request.user).data)


@extend_schema(tags=["Companies"])
class CompanyListCreateView(APIView):
    """List companies for tenant or create a new one (trial limited to 1)."""
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get_permissions(self):
        if self.request.method == 'GET':
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsAdminRole()]

    def get(self, request):
        from core.models import Company
        from core.pagination import FlexiblePageNumberPagination

        from .serializers import CompanySerializer
        companies = Company.objects.filter(tenant=request.tenant).order_by('created_at')
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(companies, request)
        return paginator.get_paginated_response(CompanySerializer(page, many=True).data)

    def post(self, request):
        from .serializers import CompanySerializer
        # Company son los datos legales del tenant, no una sede ni un recurso
        # medido por plan: sin tope. El límite de sedes por plan vive en
        # facilities.views.FacilityViewSet (trial/semilla 1, profesional 5,
        # enterprise ∞).
        serializer = CompanySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        company = serializer.save(tenant=request.tenant, owner=request.user)
        return Response(CompanySerializer(company).data, status=201)





@extend_schema(tags=["Users"])
class ChangePasswordView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        current = request.data.get('current_password', '')
        new_pw  = request.data.get('new_password', '')
        if not request.user.check_password(current):
            return Response({'detail': 'Contraseña actual incorrecta.'}, status=400)
        import re
        errors = []
        if len(new_pw) < 10:
            errors.append("Mínimo 10 caracteres.")
        if not re.search(r'[A-Z]', new_pw):
            errors.append("Al menos una mayúscula.")
        if not re.search(r'[a-z]', new_pw):
            errors.append("Al menos una minúscula.")
        if not re.search(r'[^A-Za-z0-9]', new_pw):
            errors.append("Al menos un carácter especial.")
        if errors:
            return Response({'detail': ' '.join(errors)}, status=400)
        request.user.set_password(new_pw)
        request.user.must_change_password = False
        request.user.save()
        return Response({'detail': 'Contraseña actualizada correctamente.'})
