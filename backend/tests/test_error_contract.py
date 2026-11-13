"""El contrato de errores de docs/API.md § Response Format, en tres puntos.

1. El 403 de una restricción de plan llegaba con el `detail` genérico de los
   errores de campo y el motivo real escondido en `errors`.
2. Los textos por defecto de DRF, simplejwt y Django llegaban en inglés ("No
   Animal matches the given query.") o en el español de sus catálogos
   ("Solicitud fue regulada (throttled)...", "Usted no tiene permiso...").
3. Una ruta que no existe o un error fuera de DRF respondían con la página HTML
   de Django, también bajo /api/.
"""

import json
import uuid

import pytest
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from django.test import Client
from rest_framework import exceptions
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.exception_handler import (
    INTERNAL_ERROR_MSG,
    NOT_FOUND_MSG,
    PERMISSION_DENIED_MSG,
    THROTTLED_MSG,
    custom_exception_handler,
)
from core.middleware import TrialExpiredMiddleware
from core.models import Tenant

ANIMALS_URL = "/api/v1/animals/"
TOOLS_URL = "/api/v1/inventory/tools/"
LOSSES_URL = "/api/v1/finance/losses/"
LOGIN_URL = "/api/v1/auth/login/"
REFRESH_URL = "/api/v1/auth/refresh/"
HEALTH_URL = "/api/v1/health/"

FIELD_SUMMARY = "Hay errores en los campos enviados. Revisa la información e intenta de nuevo."

# Trozos de los textos de las librerías que no deben llegar a un cliente.
LIBRARY_FRAGMENTS = [
    "matches the given query",
    "Not found",
    "No encontrado",
    "throttled",
    "Solicitud fue regulada",
    "Usted",
    "no se proveyeron",
    "parse error",
    "Token is",
    "El token dado",
    "Tipo de medio",
    "cabecera de Accept",
    "no permitido.",
]


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _user(plan=Tenant.Plan.PROFESIONAL, role=User.Role.ADMIN):
    tenant = Tenant.objects.create(name=f"Finca {uuid.uuid4().hex[:6]}", plan=plan)
    return User.objects.create_user(
        email=f"{uuid.uuid4().hex[:8]}@contrato.co", password="pass1234", tenant=tenant, role=role
    )


def _assert_own_text(resp):
    body = resp.content.decode()
    for fragment in LIBRARY_FRAGMENTS:
        assert fragment not in body, (fragment, body)


# ── 1. Restricción de plan ───────────────────────────────────────────────────


@pytest.mark.django_db
class TestPlanRestriction:
    def test_detail_carries_the_reason_and_the_context_sits_next_to_it(self):
        resp = _client(_user(Tenant.Plan.SEMILLA)).get(TOOLS_URL)

        assert resp.status_code == 403
        assert resp.json() == {
            "detail": "Módulo no disponible en tu plan",
            "code": "module_not_available",
            "current_plan": "semilla",
            "required_plan": "profesional",
            "upgrade_url": "https://terracoreapp.co/#precios",
        }

    def test_it_is_no_longer_filed_as_field_errors(self):
        body = _client(_user(Tenant.Plan.SEMILLA)).post(TOOLS_URL, {}, format="json").json()

        assert body["detail"] != FIELD_SUMMARY
        assert "errors" not in body

    def test_required_plan_follows_the_endpoint(self):
        resp = _client(_user(Tenant.Plan.PROFESIONAL)).get(LOSSES_URL)

        assert resp.status_code == 403
        body = resp.json()
        assert (body["code"], body["current_plan"], body["required_plan"]) == (
            "module_not_available",
            "profesional",
            "enterprise",
        )

    def test_a_role_refusal_is_not_a_plan_restriction(self):
        resp = _client(_user(role=User.Role.READONLY)).post(ANIMALS_URL, {}, format="json")

        assert resp.status_code == 403
        assert resp.json() == {"detail": PERMISSION_DENIED_MSG}


# ── 2. Textos por defecto de las librerías ───────────────────────────────────


@pytest.mark.django_db
class TestLibraryMessages:
    def test_404_of_a_router_detail_route(self):
        resp = _client(_user()).get(f"{ANIMALS_URL}{uuid.uuid4()}/")

        assert resp.status_code == 404
        assert resp.json() == {"detail": NOT_FOUND_MSG}

    def test_404_of_get_object_or_404_does_not_name_the_model(self):
        resp = _client(_user()).get(f"/api/v1/auth/users/{uuid.uuid4()}/")

        assert resp.status_code == 404
        assert resp.json() == {"detail": NOT_FOUND_MSG}
        assert "User" not in resp.content.decode()

    def test_429_keeps_status_and_retry_after(self):
        client = APIClient()
        payload = {"email": "nadie@contrato.co", "password": "x"}
        responses = [client.post(LOGIN_URL, payload, format="json") for _ in range(11)]

        resp = responses[-1]
        assert resp.status_code == 429
        assert resp.json() == {"detail": THROTTLED_MSG}
        assert int(resp["Retry-After"]) > 0
        _assert_own_text(resp)

    def test_429_says_the_same_as_the_nginx_rate_limit(self):
        from pathlib import Path

        nginx = Path(__file__).resolve().parent.parent / "nginx"
        for conf in ("nginx.prod.conf", "nginx.stg.conf"):
            assert json.dumps({"detail": THROTTLED_MSG}, ensure_ascii=False) in (
                nginx / conf
            ).read_text(encoding="utf-8")

    def test_403_of_a_role(self):
        resp = _client(_user(role=User.Role.READONLY)).post(ANIMALS_URL, {}, format="json")

        assert resp.status_code == 403
        assert resp.json() == {"detail": PERMISSION_DENIED_MSG}

    def test_401_without_credentials(self):
        resp = APIClient().get(ANIMALS_URL)

        assert resp.status_code == 401
        assert resp.json() == {"detail": "Debes iniciar sesión para acceder a este recurso."}
        assert resp["WWW-Authenticate"].startswith("Bearer")

    def test_401_of_a_refused_refresh_token_keeps_its_code(self):
        resp = APIClient().post(REFRESH_URL, {"refresh": "no-es-un-token"}, format="json")

        assert resp.status_code == 401
        assert resp.json() == {
            "detail": "Tu sesión expiró. Inicia sesión de nuevo.",
            "code": "token_not_valid",
        }

    def test_401_of_a_bad_access_token_on_a_public_route(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Bearer abc.def.ghi")

        resp = client.post("/api/v1/auth/register/", {}, format="json")

        assert resp.status_code == 401
        assert resp.json() == {
            "detail": "Tu sesión expiró. Inicia sesión de nuevo.",
            "code": "token_not_valid",
        }
        assert "AccessToken" not in resp.content.decode()

    def test_401_of_a_session_closed_by_a_password_change_keeps_its_message(self):
        # Viaja en un `InvalidToken` de simplejwt, pero el mensaje es propio y
        # dice lo que pasó: la sesión no venció, se cerró.
        from accounts.services import SESSION_CLOSED_MSG, generate_tokens_for_user, set_new_password

        user = _user()
        tokens = generate_tokens_for_user(user)
        set_new_password(user, "OtraClave-2026*")

        resp = APIClient().post(REFRESH_URL, {"refresh": tokens["refresh"]}, format="json")

        assert resp.status_code == 401
        assert resp.json() == {"detail": SESSION_CLOSED_MSG, "code": "token_not_valid"}

    def test_405_names_the_method_and_keeps_allow(self):
        resp = _client(_user()).put(ANIMALS_URL, {}, format="json")

        assert resp.status_code == 405
        assert resp.json() == {"detail": "El método PUT no está permitido en este endpoint."}
        assert "GET" in resp["Allow"]

    def test_400_of_a_body_that_is_not_json(self):
        resp = _client(_user()).post(ANIMALS_URL, data="{mal", content_type="application/json")

        assert resp.status_code == 400
        assert resp.json() == {
            "detail": "No pudimos leer los datos que enviaste. Revisa el formato e intenta de nuevo."
        }

    def test_415_of_an_unsupported_content_type(self):
        resp = _client(_user()).post(ANIMALS_URL, data="x", content_type="text/plain")

        assert resp.status_code == 415
        assert resp.json() == {
            "detail": "El tipo de contenido que enviaste no es compatible con este endpoint."
        }

    def test_406_of_an_accept_header_nothing_renders(self):
        resp = _client(_user()).get(ANIMALS_URL, HTTP_ACCEPT="application/xml")

        assert resp.status_code == 406
        assert json.loads(resp.content) == {
            "detail": "El formato de respuesta que pides no está disponible en este endpoint."
        }

    def test_none_of_them_carries_library_text(self):
        user = _user()
        client = _client(user)
        responses = [
            client.get(f"{ANIMALS_URL}{uuid.uuid4()}/"),
            client.get(f"/api/v1/auth/users/{uuid.uuid4()}/"),
            client.put(ANIMALS_URL, {}, format="json"),
            client.post(ANIMALS_URL, data="{mal", content_type="application/json"),
            client.post(ANIMALS_URL, data="x", content_type="text/plain"),
            client.get(ANIMALS_URL, HTTP_ACCEPT="application/xml"),
            APIClient().get(ANIMALS_URL),
            APIClient().post(REFRESH_URL, {"refresh": "no-es-un-token"}, format="json"),
            _client(_user(role=User.Role.READONLY)).post(ANIMALS_URL, {}, format="json"),
        ]

        for resp in responses:
            assert resp.status_code >= 400
            assert isinstance(json.loads(resp.content)["detail"], str)
            _assert_own_text(resp)

    def test_field_errors_keep_their_shape(self):
        resp = _client(_user()).post(ANIMALS_URL, {"weight_kg": "abc"}, format="json")

        assert resp.status_code == 400
        body = resp.json()
        assert body["detail"] == FIELD_SUMMARY
        assert isinstance(body["errors"]["weight_kg"], list)


class TestHandlerKeepsOurOwnMessages:
    """El texto que escribió el código propio no se toca: solo el de la librería."""

    @pytest.mark.parametrize(
        "exc, expected",
        [
            # Con mensaje propio: se respeta.
            (
                exceptions.NotFound("El lote no existe o ya fue eliminado."),
                "El lote no existe o ya fue eliminado.",
            ),
            (
                exceptions.PermissionDenied("Solo Admin puede cambiar el responsable."),
                "Solo Admin puede cambiar el responsable.",
            ),
            (
                DjangoPermissionDenied("Solo el dueño puede hacerlo."),
                "Solo el dueño puede hacerlo.",
            ),
            (exceptions.APIException("Wompi no respondió."), "Wompi no respondió."),
            # Con el texto de la librería: se reemplaza.
            (exceptions.NotFound(), NOT_FOUND_MSG),
            (exceptions.PermissionDenied(), PERMISSION_DENIED_MSG),
            (DjangoPermissionDenied(), PERMISSION_DENIED_MSG),
            (Http404("No Animal matches the given query."), NOT_FOUND_MSG),
            (Http404(), NOT_FOUND_MSG),
            (exceptions.APIException(), INTERNAL_ERROR_MSG),
            (exceptions.Throttled(wait=59), THROTTLED_MSG),
            (
                exceptions.AuthenticationFailed("User is inactive", code="user_inactive"),
                "Tu sesión no es válida. Inicia sesión de nuevo.",
            ),
        ],
    )
    def test_detail(self, exc, expected):
        assert custom_exception_handler(exc, {}).data == {"detail": expected}

    def test_a_detail_with_code_and_context_passes_untouched(self):
        exc = exceptions.APIException({"detail": "La tarjeta fue rechazada.", "code": "declined"})

        assert custom_exception_handler(exc, {}).data == {
            "detail": "La tarjeta fue rechazada.",
            "code": "declined",
        }

    def test_405_without_a_request_in_the_context(self):
        response = custom_exception_handler(exceptions.MethodNotAllowed("PUT"), {})

        assert response.data == {"detail": "Este método no está permitido en este endpoint."}


# ── 3. Fuera de DRF: handler404 y handler500 ─────────────────────────────────


@pytest.fixture
def broken_middleware(monkeypatch):
    """Un error que salta antes de llegar a ninguna vista."""

    def boom(self, request):
        raise RuntimeError("clave-interna-que-no-debe-salir")

    monkeypatch.setattr(TrialExpiredMiddleware, "__call__", boom)


def test_the_handlers_are_registered_in_the_root_urlconf():
    from config import urls as root_urls

    assert root_urls.handler404 == "core.exception_handler.not_found"
    assert root_urls.handler500 == "core.exception_handler.server_error"


@pytest.mark.django_db
class TestUnknownRoutes:
    @pytest.mark.parametrize(
        "path", ["/api/v1/no-existe/", "/api/no-existe/", "/api/v2/animals/", "/api/v1/no-existe"]
    )
    def test_under_api_they_answer_the_contract(self, path):
        resp = Client().get(path)

        assert resp.status_code == 404
        assert resp["Content-Type"] == "application/json"
        assert json.loads(resp.content) == {"detail": NOT_FOUND_MSG}

    def test_with_a_session_and_a_write_too(self):
        resp = _client(_user()).post("/api/v1/no-existe/", {"a": 1}, format="json")

        assert resp.status_code == 404
        assert json.loads(resp.content) == {"detail": NOT_FOUND_MSG}

    def test_the_answer_does_not_echo_the_path_or_the_url_patterns(self):
        body = Client().get("/api/v1/ruta-secreta-9f3a/").content.decode()

        assert "ruta-secreta-9f3a" not in body
        assert "urlpatterns" not in body
        assert "<html" not in body.lower()

    def test_append_slash_still_redirects_a_real_route(self):
        resp = Client().get("/api/v1/animals")

        assert resp.status_code == 301
        assert resp["Location"] == "/api/v1/animals/"

    @pytest.mark.parametrize("path", ["/console/no-existe/", "/no-existe/"])
    def test_outside_api_the_page_is_still_html(self, path):
        resp = Client().get(path)

        assert resp.status_code == 404
        assert resp["Content-Type"].startswith("text/html")
        assert "<h1>Not Found</h1>" in resp.content.decode()

    def test_the_staff_admin_still_sends_an_unknown_page_to_its_login(self):
        resp = Client().get("/lw-console/no-existe/")

        assert resp.status_code == 302
        assert resp["Location"].startswith("/lw-console/login/")

    def test_the_health_check_keeps_its_own_body(self):
        resp = Client().get(HEALTH_URL)

        assert resp.status_code == 200
        assert json.loads(resp.content) == {"status": "ok"}


@pytest.mark.django_db
class TestServerErrors:
    @pytest.mark.parametrize("path", [HEALTH_URL, ANIMALS_URL, "/api/v1/no-existe/"])
    def test_under_api_a_500_outside_drf_answers_the_contract(self, broken_middleware, path):
        resp = Client(raise_request_exception=False).get(path)

        assert resp.status_code == 500
        assert resp["Content-Type"] == "application/json"
        assert json.loads(resp.content) == {"detail": INTERNAL_ERROR_MSG}

    def test_it_leaks_no_trace_and_no_internal_name(self, broken_middleware):
        body = Client(raise_request_exception=False).post(ANIMALS_URL).content.decode()

        for leaked in ("clave-interna", "RuntimeError", "Traceback", "middleware", "<html"):
            assert leaked not in body

    def test_a_500_inside_a_drf_view_says_the_same(self, monkeypatch):
        from health.views import HealthCheckView

        def boom(self, request):
            raise RuntimeError("clave-interna-que-no-debe-salir")

        monkeypatch.setattr(HealthCheckView, "get", boom)

        resp = APIClient(raise_request_exception=False).get(HEALTH_URL)

        assert resp.status_code == 500
        assert json.loads(resp.content) == {"detail": INTERNAL_ERROR_MSG}

    @pytest.mark.parametrize("path", ["/console/", "/lw-console/login/"])
    def test_outside_api_the_500_page_is_still_html(self, broken_middleware, path):
        resp = Client(raise_request_exception=False).get(path)

        assert resp.status_code == 500
        assert resp["Content-Type"].startswith("text/html")
        body = resp.content.decode()
        assert "Server Error (500)" in body
        assert "clave-interna" not in body
