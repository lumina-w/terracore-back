<<<<<<< HEAD

from rest_framework import status

=======
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import serializers, status
>>>>>>> fix/auth-integration
from rest_framework.permissions import AllowAny, IsAuthenticated

from rest_framework.response import Response

from rest_framework.views import APIView

from rest_framework_simplejwt.exceptions import TokenError

from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

<<<<<<< HEAD


from .serializers import CustomTokenObtainPairSerializer, RegisterSerializer

=======
from .serializers import ConfirmEmailSerializer, CustomTokenObtainPairSerializer, RegisterSerializer
>>>>>>> fix/auth-integration
from .services import blacklist_refresh_token



class LoginView(TokenObtainPairView):

    serializer_class = CustomTokenObtainPairSerializer

    permission_classes = [AllowAny]



class RefreshView(TokenRefreshView):

    permission_classes = [AllowAny]


<<<<<<< HEAD

=======
@extend_schema(
    tags=["Auth"],
    request=inline_serializer("LogoutRequest", {"refresh": serializers.CharField()}),
    responses={205: None, 400: inline_serializer("LogoutError", {"detail": serializers.CharField()})},
)
>>>>>>> fix/auth-integration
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


<<<<<<< HEAD

class RegisterView(APIView):

    permission_classes = [AllowAny]



    def post(self, request):

        serializer = RegisterSerializer(data=request.data)

        if serializer.is_valid():

            user = serializer.save()

            refresh = CustomTokenObtainPairSerializer.get_token(user)

            return Response({

                'access': str(refresh.access_token),

                'refresh': str(refresh),

            }, status=status.HTTP_201_CREATED)

        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

=======
class RegisterView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        result = serializer.save()
        return Response(result, status=status.HTTP_201_CREATED)


class ConfirmEmailView(APIView):
    """Confirma email y activa usuario."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tokens = serializer.save()
        return Response(tokens, status=status.HTTP_200_OK)
>>>>>>> fix/auth-integration
