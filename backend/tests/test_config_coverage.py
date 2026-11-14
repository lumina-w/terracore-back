"""Project wiring in `config/`: the public waitlist endpoint, the WSGI/ASGI entry
points and the settings modules that only load outside the test run.

The waitlist never reaches Brevo here: `urllib.request.urlopen` is replaced, so
no test needs network access or a real API key.
"""

import asyncio
import importlib
import io
import json
import urllib.error

import pytest
from django.test import Client

WAITLIST_URL = "/api/v1/waitlist/"


@pytest.fixture
def brevo_env(monkeypatch):
    monkeypatch.setenv("BREVO_API_KEY", "test-brevo-key")
    monkeypatch.setenv("BREVO_LIST_ID", "7")


class _FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _post(body, content_type="application/json"):
    return Client().post(WAITLIST_URL, data=body, content_type=content_type)


class TestWaitlist:
    def test_get_is_not_allowed(self):
        response = Client().get(WAITLIST_URL)
        assert response.status_code == 405
        assert response.json() == {"error": "Method not allowed"}

    def test_malformed_json_is_rejected(self, brevo_env):
        response = _post("{not json")
        assert response.status_code == 400
        assert response.json() == {"error": "Invalid JSON"}

    @pytest.mark.parametrize("email", ["", "   ", "sin-arroba", "user@localhost"])
    def test_invalid_email_is_rejected(self, brevo_env, email):
        response = _post(json.dumps({"email": email}))
        assert response.status_code == 400
        assert response.json() == {"error": "Invalid email"}

    def test_missing_configuration_fails_closed(self, monkeypatch):
        monkeypatch.delenv("BREVO_API_KEY", raising=False)
        monkeypatch.delenv("BREVO_LIST_ID", raising=False)
        response = _post(json.dumps({"email": "a@b.co"}))
        assert response.status_code == 503
        assert response.json() == {"error": "Service not configured"}

    def test_non_numeric_list_id_fails_closed(self, monkeypatch):
        monkeypatch.setenv("BREVO_API_KEY", "k")
        monkeypatch.setenv("BREVO_LIST_ID", "abc")
        response = _post(json.dumps({"email": "a@b.co"}))
        assert response.status_code == 503

    def test_success_sends_normalized_email_to_brevo(self, brevo_env, monkeypatch):
        sent = {}

        def fake_urlopen(req, timeout):
            sent["url"] = req.full_url
            sent["method"] = req.get_method()
            sent["headers"] = dict(req.header_items())
            sent["body"] = json.loads(req.data)
            sent["timeout"] = timeout
            return _FakeResponse()

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        response = _post(json.dumps({"email": "  Ana@Example.COM "}))

        assert response.status_code == 200
        assert response.json() == {"success": True}
        assert sent["url"] == "https://api.brevo.com/v3/contacts"
        assert sent["method"] == "POST"
        assert sent["headers"]["Api-key"] == "test-brevo-key"
        assert sent["body"] == {"email": "ana@example.com", "listIds": [7], "updateEnabled": True}
        assert sent["timeout"] == 10

    def test_brevo_http_error_is_a_502(self, brevo_env, monkeypatch):
        def fake_urlopen(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO())

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        response = _post(json.dumps({"email": "a@b.co"}))
        assert response.status_code == 502
        assert response.json() == {"error": "Failed to add contact"}

    def test_network_failure_is_a_502(self, brevo_env, monkeypatch):
        def fake_urlopen(req, timeout):
            raise urllib.error.URLError("unreachable")

        monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
        response = _post(json.dumps({"email": "a@b.co"}))
        assert response.status_code == 502
        assert response.json() == {"error": "Service error"}

    def test_waitlist_does_not_require_csrf(self, brevo_env, monkeypatch):
        monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout: _FakeResponse())
        client = Client(enforce_csrf_checks=True)
        response = client.post(
            WAITLIST_URL, data=json.dumps({"email": "a@b.co"}), content_type="application/json"
        )
        assert response.status_code == 200


@pytest.fixture
def no_django_setup(monkeypatch):
    """Django is already set up by pytest-django. Running `django.setup()` again
    from the entry points would re-apply LOGGING with `disable_existing_loggers`
    and silence loggers that later tests read through `caplog`."""
    import django

    monkeypatch.setattr(django, "setup", lambda *args, **kwargs: None)


@pytest.mark.django_db
@pytest.mark.usefixtures("no_django_setup")
class TestEntryPoints:
    def test_wsgi_application_serves_the_health_check(self):
        from config.wsgi import application

        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/v1/health/",
            "SERVER_NAME": "testserver",
            "SERVER_PORT": "80",
            "HTTP_HOST": "testserver",
            "wsgi.input": io.BytesIO(b""),
            "wsgi.url_scheme": "http",
        }
        captured = {}

        def start_response(status, headers, exc_info=None):
            captured["status"] = status

        body = b"".join(application(environ, start_response))
        assert captured["status"].startswith("200")
        assert json.loads(body) == {"status": "ok"}

    @pytest.mark.django_db(transaction=True)
    def test_asgi_application_serves_the_health_check(self):
        from config.asgi import application

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/health/",
            "raw_path": b"/api/v1/health/",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver")],
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 12345),
        }
        messages = []
        body_sent = []

        async def receive():
            if not body_sent:
                body_sent.append(True)
                return {"type": "http.request", "body": b"", "more_body": False}
            # The handler keeps listening for a disconnect until the response is
            # done; the client never disconnects, so this waits until cancelled.
            await asyncio.Event().wait()

        async def send(message):
            messages.append(message)

        asyncio.run(application(scope, receive, send))
        start = next(m for m in messages if m["type"] == "http.response.start")
        body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
        assert start["status"] == 200
        assert json.loads(body) == {"status": "ok"}


class TestSettingsModules:
    def test_ci_settings_use_the_real_database_from_the_environment(self):
        from config.settings import base

        ci = importlib.import_module("config.settings.ci")
        assert ci.DATABASES is base.DATABASES
        assert ci.DATABASES["default"]["ENGINE"] != "django.db.backends.sqlite3"
        # Everything else is the test configuration (no pagination override lost).
        assert ci.REST_FRAMEWORK["DEFAULT_PAGINATION_CLASS"] is None

    def test_local_settings_print_mail_and_allow_the_dev_frontends(self):
        local = importlib.import_module("config.settings.local")
        assert local.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend"
        assert "http://localhost:5173" in local.CORS_ALLOWED_ORIGINS
        assert local.LOGGING["root"]["level"] == "ERROR"

    @pytest.mark.parametrize(
        "module,host",
        [
            ("config.settings.production", "terracoreapp.co"),
            ("config.settings.staging", "stg.terracoreapp.co"),
        ],
    )
    def test_deployed_settings_extend_hosts_and_origins_from_the_environment(
        self, monkeypatch, module, host
    ):
        monkeypatch.setenv("ALLOWED_HOSTS_EXTRA", "extra.example.com")
        monkeypatch.setenv("CSRF_EXTRA_TRUSTED_ORIGINS", "https://localhost:8443")
        mod = importlib.reload(importlib.import_module(module))
        try:
            assert mod.DEBUG is False
            assert host in mod.ALLOWED_HOSTS
            assert "extra.example.com" in mod.ALLOWED_HOSTS
            assert "https://localhost:8443" in mod.CSRF_TRUSTED_ORIGINS
            assert mod.SECURE_SSL_REDIRECT is True
            # The container healthcheck hits plain HTTP: it must stay exempt.
            assert mod.SECURE_REDIRECT_EXEMPT == [r"^api/v1/health/$"]
            assert mod.SESSION_COOKIE_SECURE and mod.CSRF_COOKIE_SECURE
        finally:
            monkeypatch.delenv("ALLOWED_HOSTS_EXTRA")
            monkeypatch.delenv("CSRF_EXTRA_TRUSTED_ORIGINS")
            importlib.reload(mod)
