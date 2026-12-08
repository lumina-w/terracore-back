import logging
import secrets
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from accounts.avatar import process_avatar
from accounts.cookies import (
    clear_refresh_cookie,
    has_refresh_header,
    move_refresh_to_cookie,
    refresh_from_request,
)
from accounts.models import PasswordResetToken, User
from accounts.serializers import (
    AcceptTermsSerializer,
    ConfirmEmailSerializer,
    CustomTokenObtainPairSerializer,
    ForgotPasswordSerializer,
    GoogleOAuthSerializer,
    LoginLocationSerializer,
    RegisterSerializer,
    ResetPasswordSerializer,
    SessionTokenRefreshSerializer,
)
from accounts.serializers_users import (
    CompanyProfileSerializer,
    MeSerializer,
    UserCreateSerializer,
    UserDirectorySerializer,
    UserListSerializer,
    UserUpdateSerializer,
)
from accounts.services import (
    PEER_ADMIN_MSG,
    TERMS_REQUIRED_CODE,
    TERMS_REQUIRED_MSG,
    TermsAcceptanceRequired,
    blacklist_refresh_token,
    changes_peer_admin_protected_fields,
    generate_tokens_for_user,
    password_policy_errors,
    record_login_location,
    record_terms_acceptance,
    replace_avatar,
    send_existing_registration_email,
    set_new_password,
    terms_acceptance_required,
    touch_last_login_from_refresh,
    update_tenant_company,
)
from accounts.verification import submit_verification, verification_status
from core import plan_limits
from core.audit import log_action
from core.permissions import IsAdminRole

logger = logging.getLogger(__name__)


@extend_schema(tags=["Auth"])
class LoginView(TokenObtainPairView):
    serializer_class = CustomTokenObtainPairSerializer
    permission_classes = [AllowAny]
    throttle_scope = "auth_login"

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        email = request.data.get("email") if isinstance(request.data, dict) else None
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as exc:
            log_action(None, "LOGIN_FAILED", "User", email=str(email or "")[:254])
            raise InvalidToken(exc.args[0]) from exc
        except Exception:
            log_action(None, "LOGIN_FAILED", "User", email=str(email or "")[:254])
            raise
        user = getattr(serializer, "user", None)
        log_action(user, "LOGIN", "User", getattr(user, "pk", ""))
        return move_refresh_to_cookie(
            Response(serializer.validated_data, status=status.HTTP_200_OK)
        )


@extend_schema(tags=["Auth"])
class RefreshView(TokenRefreshView):
    serializer_class = SessionTokenRefreshSerializer
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        token, from_cookie = refresh_from_request(request)
        if from_cookie and not has_refresh_header(request):
            return Response({"detail": "Solicitud no permitida."}, status=status.HTTP_403_FORBIDDEN)
        if not token:
            return clear_refresh_cookie(
                Response(
                    {"detail": "Tu sesión expiró. Inicia sesión de nuevo."},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
            )
        serializer = self.get_serializer(data={"refresh": token})
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as exc:
            raise InvalidToken(exc.args[0]) from exc
        response = Response(serializer.validated_data, status=status.HTTP_200_OK)
        # Con rotación el refresh que se entregó es el vigente; el que llegó ya
        # quedó en la blacklist.
        touch_last_login_from_refresh(response.data.get("refresh") or token)
        return move_refresh_to_cookie(response)


@extend_schema(tags=["Auth"], request=LoginLocationSerializer, responses={201: None})
class LoginLocationView(APIView):
    """Guarda la ubicación aproximada autorizada durante el acceso actual."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = LoginLocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = request.user
        if user.tenant_id is None:
            raise PermissionDenied()
        record_login_location(user, **serializer.validated_data)
        return Response(status=status.HTTP_201_CREATED)


@extend_schema(
    tags=["Auth"],
    request=inline_serializer("LogoutRequest", {"refresh": serializers.CharField()}),
    responses={
        205: None,
        400: inline_serializer("LogoutError", {"detail": serializers.CharField()}),
    },
)
class LogoutView(APIView):
    """Pone en blacklist el refresh token, igual que la rotación.

    La credencial es el propio refresh: quien lo tiene puede revocarlo. No se
    exige un access vigente porque el cliente suele cerrar sesión justo cuando
    el access ya venció (dura 24 horas), y con `IsAuthenticated` ese logout
    respondía 401 sin tocar el refresh, que seguía sirviendo 180 días. Tampoco se
    autentica el header: un access vencido en `Authorization` no debe tumbar el
    logout.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_scope = "auth_logout"

    def post(self, request):
        token_str, from_cookie = refresh_from_request(request)
        if from_cookie and token_str and not has_refresh_header(request):
            return Response({"detail": "Solicitud no permitida."}, status=status.HTTP_403_FORBIDDEN)
        if not token_str:
            return clear_refresh_cookie(
                Response({"detail": "Refresh token requerido."}, status=status.HTTP_400_BAD_REQUEST)
            )
        try:
            blacklist_refresh_token(token_str)
        except TokenError:
            return clear_refresh_cookie(
                Response(
                    {"detail": "Token inválido o expirado."}, status=status.HTTP_400_BAD_REQUEST
                )
            )
        _log_logout(token_str)
        return clear_refresh_cookie(Response(status=status.HTTP_205_RESET_CONTENT))


def _log_logout(token_str):
    from rest_framework_simplejwt.settings import api_settings
    from rest_framework_simplejwt.tokens import UntypedToken

    try:
        user_id = UntypedToken(token_str, verify=False).payload.get(api_settings.USER_ID_CLAIM)
    except TokenError:
        user_id = None
    user = User.objects.filter(pk=user_id).first() if user_id else None
    log_action(user, "LOGOUT", "User", getattr(user, "pk", ""))


@extend_schema(tags=["Auth"])
class RegisterView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_register"

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data["email"]
        existing = User.objects.by_email(email).first()
        if existing is None:
            try:
                serializer.save()
            except IntegrityError:
                existing = User.objects.by_email(email).first()
                if existing is None:
                    raise
        if existing is not None:
            send_existing_registration_email(existing)
        return Response(
            {"detail": "Si la información es válida, revisa tu email para continuar."},
            status=status.HTTP_201_CREATED,
        )


@extend_schema(tags=["Auth"])
class ConfirmEmailView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_email_confirm"

    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tokens = serializer.save()
        return move_refresh_to_cookie(Response(tokens, status=status.HTTP_200_OK))


@extend_schema(tags=["Auth"])
class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_password_reset"

    @staticmethod
    def _resend_confirmation(user):
        from accounts.models import EmailConfirmationToken
        from accounts.services import send_confirmation_email

        token = EmailConfirmationToken.create_for_user(user)
        try:
            send_confirmation_email(user.email, token.code)
        except Exception:
            logger.error("Failed to resend confirmation email to user %s", user.pk)

    def post(self, request):
        from accounts.services import send_password_reset_email

        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = serializer.validated_data["email"].strip()

        # Misma respuesta exista o no la cuenta, y esté o no confirmada. Una
        # cuenta sin confirmar no tiene contraseña que recuperar: se le vuelve a
        # enviar el código de confirmación, que es lo que le falta (antes no
        # recibía nada y no tenía salida). Por correo no se distingue mayúsculas.
        user = User.objects.by_email(email).order_by("-is_active").first()
        if user is not None and user.is_active:
            token_str = secrets.token_hex(32)
            PasswordResetToken.objects.create(user=user, token=token_str)
            try:
                send_password_reset_email(user, token_str)
            except Exception:
                logger.error("Failed to send password reset email to user %s", user.pk)
        elif user is not None:
            self._resend_confirmation(user)

        return Response(
            {"detail": "Si el email existe, te enviamos un enlace de recuperación."},
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=["Auth"])
class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_password_reset"

    def post(self, request):
        from django.db import transaction
        from django.utils import timezone

        from accounts.models import PasswordResetToken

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
            # La contraseña la eligió el propio usuario con un enlace que solo
            # él recibe (también es el enlace de la invitación): se guarda, se
            # apaga `must_change_password` y se cierran todas sus sesiones. Quien
            # recupera la cuenta entra de nuevo con la contraseña nueva.
            set_new_password(user, new_password)
            reset_token.used_at = timezone.now()
            reset_token.save()
            PasswordResetToken.objects.filter(user=user, used_at__isnull=True).exclude(
                pk=reset_token.pk
            ).update(used_at=timezone.now())
            log_action(user, "PASSWORD_RESET", "User", user.pk)

        return Response(
            {"detail": "Tu contraseña se restableció correctamente."}, status=status.HTTP_200_OK
        )


@extend_schema(tags=["Auth"])
class ResendConfirmationView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_email_confirm"

    def post(self, request):
        from django.core.cache import cache

        from accounts.models import EmailConfirmationToken
        from accounts.services import send_confirmation_email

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
        user = User.objects.by_email(email).filter(is_active=False).first()
        if user is not None:
            token = EmailConfirmationToken.create_for_user(user)
            try:
                send_confirmation_email(user.email, token.code)
            except Exception:
                logger.error("Failed to resend confirmation email to user %s", user.pk)

        cache.set(cache_key, attempts + 1, timeout=3600)

        return Response(
            {"detail": "Si la cuenta existe y está pendiente, te enviamos el código."},
            status=status.HTTP_200_OK,
        )


@extend_schema(tags=["Auth"])
class GoogleOAuthView(APIView):
    permission_classes = [AllowAny]
    throttle_scope = "auth_google"

    def post(self, request):
        serializer = GoogleOAuthSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            tokens = serializer.create(serializer.validated_data)
        except TermsAcceptanceRequired:
            # El token de Google es válido y el correo no tiene cuenta, pero no
            # llegó `accept_terms`: no se creó nada. El cliente muestra la casilla
            # y repite la petición con el mismo token y la aceptación.
            return Response(
                {"detail": TERMS_REQUIRED_MSG, "code": TERMS_REQUIRED_CODE},
                status=status.HTTP_400_BAD_REQUEST,
            )
        email = serializer.validated_data["access_token"].get("email", "")
        user = User.objects.by_email(email).first() if email else None
        log_action(user, "LOGIN_GOOGLE", "User", getattr(user, "pk", ""))
        return move_refresh_to_cookie(Response(tokens, status=status.HTTP_200_OK))


INVITATION_EMAIL_FAILED_CODE = "invitation_email_failed"


class _InvitationEmailError(Exception):
    """El correo de invitación no salió: el alta se deshace."""


@extend_schema(tags=["Users"])
class UserListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsAuthenticated()]
        return [IsAuthenticated(), IsAdminRole()]

    def get(self, request):
        from core.pagination import FlexiblePageNumberPagination

        qs = User.objects.filter(tenant=request.tenant).order_by("date_joined")
        position = request.query_params.get("position", "").strip().lower()
        if position:
            qs = qs.filter(position__icontains=position)
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(qs, request)
        # Cualquier rol puede listar a su equipo (los selectores de responsable
        # y de veterinario lo necesitan), pero solo el admin ve los datos de
        # contacto e identificación de cada usuario.
        serializer_class = (
            UserListSerializer if request.user.role == User.Role.ADMIN else UserDirectorySerializer
        )
        return paginator.get_paginated_response(serializer_class(page, many=True).data)

    def post(self, request):
        limit_body = plan_limits.limit_reached_body(request.tenant, plan_limits.RESOURCE_USERS)
        if limit_body is not None:
            return Response(limit_body, status=400)
        serializer = UserCreateSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        from accounts.models import User as _User
        from accounts.services import INVITATION_TTL_DAYS, send_invitation_email

        # Alta y envío son una sola unidad: si el correo no sale, el usuario y su
        # token no deben quedar (un usuario sin acceso ocuparía un cupo del plan
        # y bloquearía reintentar con el mismo correo).
        try:
            with transaction.atomic():
                is_active = serializer.validated_data.pop("is_active", True)
                user = _User(tenant=request.tenant, **serializer.validated_data)
                # Contraseña inutilizable: el acceso se establece con el enlace
                # que recibe el propio usuario. Antes se devolvía una contraseña
                # temporal en claro en el cuerpo de la respuesta, que acababa en
                # el historial del navegador del admin y en cualquier captura o
                # log intermedio.
                user.set_unusable_password()
                user.is_active = is_active
                user.must_change_password = True
                user.save()

                token_str = secrets.token_hex(32)
                PasswordResetToken.objects.create(
                    user=user,
                    token=token_str,
                    expires_at=timezone.now() + timedelta(days=INVITATION_TTL_DAYS),
                )
                try:
                    send_invitation_email(user, token_str, invited_by=request.user)
                except Exception as exc:
                    # Sin correo ni token en el log: solo la traza del fallo.
                    logger.error("Could not send invitation; registration was rolled back")
                    raise _InvitationEmailError from exc
        except _InvitationEmailError:
            # 400 y no 5xx: el cliente reintenta (o encola) los 5xx/429/408 por
            # creerlos fallos de red, y aquí nada quedó guardado.
            return Response(
                {
                    "detail": (
                        "No pudimos enviar el correo de invitación, así que no creamos "
                        "el usuario. Revisa que el correo sea correcto e inténtalo de nuevo."
                    ),
                    "code": INVITATION_EMAIL_FAILED_CODE,
                    "invitation_sent": False,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        log_action(request.user, "CREATE", "User", user.pk, detail={"role": user.role})
        return Response(
            {
                "user": UserListSerializer(user).data,
                "email": user.email,
                "invitation_sent": True,
                "detail": f"Enviamos a {user.email} un enlace para crear su contraseña.",
            },
            status=201,
        )


AUDITED_USER_FIELDS = ("role", "is_active", "email", "position")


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
            restricted = {k for k in request.data if k in ("role", "is_active")}
            if restricted:
                return Response(
                    {"detail": "No puedes modificar tu propio rol ni estado."}, status=403
                )
        user = self._get_user(request, pk)
        if changes_peer_admin_protected_fields(user, request.user, request.data):
            return Response({"detail": PEER_ADMIN_MSG}, status=403)
        serializer = UserUpdateSerializer(
            user, data=request.data, partial=True, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        before = {f: getattr(user, f, None) for f in AUDITED_USER_FIELDS}
        serializer.save()
        changes = {
            f: {"from": str(before[f]), "to": str(getattr(user, f, None))}
            for f in AUDITED_USER_FIELDS
            if before[f] != getattr(user, f, None)
        }
        log_action(request.user, "UPDATE", "User", user.pk, detail=changes)
        return Response(UserListSerializer(user).data)

    def delete(self, request, pk):
        if str(pk) == str(request.user.id):
            return Response({"detail": "No puedes eliminar tu propia cuenta."}, status=403)
        user = self._get_user(request, pk)
        if user.role == User.Role.ADMIN:
            return Response({"detail": PEER_ADMIN_MSG}, status=403)
        user_pk = user.pk
        user.delete()
        log_action(request.user, "DELETE", "User", user_pk)
        return Response(status=204)


@extend_schema(tags=["Users"])
class UserResetPasswordView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request, pk):
        if str(pk) == str(request.user.id):
            return Response({"detail": 'Usa "Cambiar contraseña" en tu perfil.'}, status=403)
        from django.shortcuts import get_object_or_404

        from accounts.models import User as _User
        from accounts.services import INVITATION_TTL_DAYS, send_invitation_email

        user = get_object_or_404(_User, pk=pk, tenant=request.tenant)
        token_str = secrets.token_hex(24)
        try:
            # Token y envío van juntos: si el correo no sale no queda un enlace vivo
            # que nadie recibió.
            with transaction.atomic():
                PasswordResetToken.objects.create(
                    user=user,
                    token=token_str,
                    expires_at=timezone.now() + timedelta(days=INVITATION_TTL_DAYS),
                )
                try:
                    send_invitation_email(user, token_str, invited_by=request.user)
                except Exception as exc:
                    logger.error("Could not send access link to user %s", user.pk)
                    raise _InvitationEmailError from exc
        except _InvitationEmailError:
            # 400 y no 5xx: el cliente reintenta los 5xx/429/408 como fallo de red.
            return Response(
                {
                    "detail": (
                        f"No pudimos enviar el correo a {user.email}. "
                        "Revisa que el correo sea correcto e inténtalo de nuevo."
                    ),
                    "code": INVITATION_EMAIL_FAILED_CODE,
                    "invitation_sent": False,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        log_action(request.user, "PASSWORD_RESET_LINK", "User", user.pk)
        return Response({"detail": f"Enlace enviado a {user.email}.", "invitation_sent": True})


ADMIN_ONLY_PROFILE_FIELDS = {
    "full_name": "el nombre",
    "phone": "el teléfono",
    "position": "el cargo",
}


@extend_schema(tags=["Users"])
class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    def patch(self, request):
        # Nombre, teléfono y cargo los cambia solo el admin; los demás roles los ven pero no
        # los editan. Reenviar el mismo valor (el formulario manda todo) no cuenta.
        if request.user.role != User.Role.ADMIN:
            for field, label in ADMIN_ONLY_PROFILE_FIELDS.items():
                if field in request.data and request.data.get(field) != getattr(
                    request.user, field
                ):
                    raise PermissionDenied(
                        f"Solo un administrador puede cambiar {label} de su cuenta."
                    )
        serializer = MeSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        company_fields = None
        if request.user.role == User.Role.ADMIN and request.user.tenant:
            first = request.user.tenant.companies.order_by("created_at").first()
            company = CompanyProfileSerializer(
                data=request.data, context={"current_nit": first.nit if first else None}
            )
            company.is_valid(raise_exception=True)
            company_fields = company.validated_data
        serializer.save()
        if company_fields is not None:
            update_tenant_company(
                request.user,
                farm_name=company_fields.get("farm_name") or "",
                nit=company_fields.get("nit"),
                company_direction=company_fields.get("company_direction"),
                nombre_legal=company_fields.get("nombre_legal"),
            )
        return Response(MeSerializer(request.user).data)


@extend_schema(tags=["Users"])
class AcceptTermsView(APIView):
    """Records an authenticated user's acceptance of the legal documents."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = AcceptTermsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        record_terms_acceptance(request.user)
        return Response(
            {
                "detail": "Registramos tu aceptación.",
                "terms_acceptance_required": terms_acceptance_required(request.user),
                "terms_accepted_at": request.user.terms_accepted_at,
            }
        )


class MeAvatarView(APIView):
    """Foto de perfil propia: `POST` (multipart, campo `avatar`) la cambia, `DELETE` la quita.

    Cualquier rol, solo la suya. La validación y el recodificado viven en
    `accounts/avatar.py`; lo guardado es siempre un WEBP nuevo con nombre aleatorio.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]
    throttle_scope = "profile_avatar"

    def post(self, request):
        content = process_avatar(request.FILES.get("avatar"))
        replace_avatar(request.user, content)
        return Response(MeSerializer(request.user).data)

    def delete(self, request):
        replace_avatar(request.user, None)
        return Response(MeSerializer(request.user).data)


class VerificationView(APIView):
    """Optional identity and NIT verification of the tenant, reviewed by hand by staff.

    `GET` returns the status; `POST` (multipart: `id_front`, `id_back`, optional `rut`,
    `consent=true`) sends the documents. Admin only. Logic in `accounts/verification.py`.
    """

    permission_classes = [IsAuthenticated, IsAdminRole]
    parser_classes = [MultiPartParser]
    throttle_scope = "profile_verification"

    def get_throttles(self):
        # Reading the status is not limited; only sending documents is.
        return super().get_throttles() if self.request.method == "POST" else []

    def get(self, request):
        return Response(verification_status(request.tenant))

    def post(self, request):
        consent = str(request.data.get("consent", "")).lower() in ("true", "1", "on")
        submit_verification(
            request.user,
            id_front=request.FILES.get("id_front"),
            id_back=request.FILES.get("id_back"),
            rut=request.FILES.get("rut"),
            consent=consent,
        )
        return Response(verification_status(request.tenant), status=201)


@extend_schema(tags=["Companies"])
class CompanyListCreateView(APIView):
    """List companies for tenant or create a new one (trial limited to 1)."""

    # Solo admin, también para leer: cada Company lleva NIT, dirección y el
    # código de licencia del tenant, que no son datos para operarios ni
    # colaboradores.
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        from accounts.serializers import CompanySerializer
        from core.models import Company
        from core.pagination import FlexiblePageNumberPagination

        companies = Company.objects.filter(tenant=request.tenant).order_by("created_at")
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(companies, request)
        return paginator.get_paginated_response(CompanySerializer(page, many=True).data)

    def post(self, request):
        from accounts.serializers import CompanySerializer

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
        new_pw = request.data.get("new_password", "")
        # Una cuenta sin contraseña usable (registro con Google) define la
        # primera sin la actual: no tiene una que pedirle.
        if request.user.has_usable_password():
            current = request.data.get("current_password", "")
            if not request.user.check_password(current):
                return Response({"detail": "Contraseña actual incorrecta."}, status=400)
        errors = password_policy_errors(new_pw)
        if errors:
            return Response({"detail": " ".join(errors)}, status=400)
        # Cierra todas las sesiones del usuario, también la de esta petición: el
        # par nuevo de la respuesta es lo que mantiene dentro a este dispositivo.
        # En una transacción: si el par no se pudiera emitir, la contraseña no
        # cambia y el usuario no queda fuera de su propia cuenta.
        with transaction.atomic():
            set_new_password(request.user, new_pw)
            tokens = generate_tokens_for_user(request.user)
            log_action(request.user, "PASSWORD_CHANGE", "User", request.user.pk)
        if request.user.tenant_id:
            from notifications.models import TENANT_WIDE, Notification, notify_admins

            actor_name = request.user.full_name or request.user.email
            notify_admins(
                tenant=request.user.tenant,
                actor=request.user,
                ntype=Notification.Type.PASSWORD_CHANGED,
                titulo="Contraseña actualizada",
                message=f"{actor_name} actualizó su contraseña",
                metadata={
                    "model": "user",
                    "id": str(request.user.id),
                    "action": "password_changed",
                },
                referencia_id=request.user.id,
                facility_id=TENANT_WIDE,
            )
        return move_refresh_to_cookie(
            Response({"detail": "Contraseña actualizada correctamente.", **tokens})
        )
