"""La caché de los entornos desplegados es una sola, en Redis, para todos los workers.

Sin `CACHES`, Django usa una caché en memoria por proceso y DRF guarda ahí los
contadores de `ScopedRateThrottle`: cada worker de gunicorn contaba por su lado
(con 3 workers, cerca del triple del límite en login, registro y recuperación
de contraseña) y cada deploy los ponía en cero.

Nada aquí necesita un Redis: los settings se importan en un subproceso con
valores de relleno, sin conectar, y el Redis caído es un puerto cerrado de
loopback.
"""

import functools
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from config.cache import JSONCacheSerializer, default_cache_url, require_shared_cache
from django.core.cache import cache, caches
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import ImproperlyConfigured
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from accounts.models import User
from core.models import Tenant

BACKEND_DIR = Path(__file__).resolve().parents[1]

REDIS_BACKEND = "django.core.cache.backends.redis.RedisCache"
LOCMEM_BACKEND = "django.core.cache.backends.locmem.LocMemCache"

LOGIN_URL = "/api/v1/auth/login/"
FORGOT_URL = "/api/v1/auth/forgot-password/"
HEALTH_URL = "/api/v1/health/"

# ── La URL por defecto: la del broker de Celery, en otra base de datos ──────────


class TestDefaultCacheUrl:
    def test_same_server_as_the_broker_in_another_database(self):
        assert (
            default_cache_url("redis://redis:6379/0", "redis://redis:6379/0")
            == "redis://redis:6379/1"
        )

    def test_keeps_scheme_credentials_host_and_port(self):
        url = default_cache_url("rediss://usuario:cl%40ve@redis.interno:6380/0")
        assert url == "rediss://usuario:cl%40ve@redis.interno:6380/1"

    @pytest.mark.parametrize(
        ("broker", "results", "expected_database"),
        [
            ("redis://redis:6379/0", "redis://redis:6379/1", 2),
            ("redis://redis:6379/1", "redis://redis:6379/0", 2),
            ("redis://redis:6379/1", "redis://redis:6379/2", 3),
            # Sin número en la URL, Celery usa la 0.
            ("redis://redis:6379", "redis://redis:6379/", 1),
            # redis-py lee `?db=`; kombu, la ruta. Ninguna de las dos se reutiliza.
            ("redis://redis:6379/1?db=2", "redis://redis:6379/0", 3),
            # Un result backend que no es Redis no ocupa ninguna base.
            ("redis://redis:6379/0", "django-db", 1),
        ],
    )
    def test_never_the_database_of_the_broker_nor_of_the_results(
        self, broker, results, expected_database
    ):
        assert default_cache_url(broker, results) == f"redis://redis:6379/{expected_database}"

    def test_database_zero_is_never_chosen(self):
        assert default_cache_url("redis://redis:6379/5", "redis://redis:6379/6").endswith("/1")

    def test_other_query_parameters_are_kept(self):
        url = default_cache_url("rediss://redis:6380/0?ssl_cert_reqs=required&db=0")
        assert url == "rediss://redis:6380/1?ssl_cert_reqs=required"

    @pytest.mark.parametrize("broker", ["amqp://u:s3creto@rabbit:5672//", "memory://", ""])
    def test_a_broker_that_is_not_redis_gives_no_url_and_does_not_raise(self, broker):
        """No hay de dónde derivar la URL. No lanza: `base.py` la llama al
        importarse, también en los tests y en CI, que no usan esta caché."""
        assert default_cache_url(broker) is None

    @pytest.mark.parametrize("location", [None, ""])
    def test_a_deployed_environment_without_a_cache_url_does_not_start(self, location):
        """Sin URL no hay caché compartida: se rechaza el arranque en vez de
        seguir con una caché por proceso sin que nadie lo note."""
        with pytest.raises(ImproperlyConfigured) as excinfo:
            require_shared_cache({"default": {"LOCATION": location}})
        assert "CACHE_URL" in str(excinfo.value)

    def test_a_deployed_environment_with_a_cache_url_starts(self):
        require_shared_cache({"default": {"LOCATION": "redis://redis:6379/1"}})

    def test_an_invalid_database_fails_without_printing_the_url(self):
        with pytest.raises(ImproperlyConfigured) as excinfo:
            default_cache_url("redis://:s3creto@redis:6379/cola")
        assert "s3creto" not in str(excinfo.value)


# ── CACHES de cada módulo de settings ────────────────────────────────────────────

# Solo lo que `base.py` exige para importarse. Valores de relleno.
_DUMMY_ENV = {
    "SECRET_KEY": "shared-cache-test-only",
    "DEBUG": "False",
    "ALLOWED_HOSTS": "localhost",
    "DB_NAME": "x",
    "DB_USER": "x",
    "DB_PASSWORD": "x",
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
}

BROKER_URL = "redis://:cl4ve@redis:6379/0"
RESULTS_URL = "redis://:cl4ve@redis:6379/1"
DERIVED_URL = "redis://:cl4ve@redis:6379/2"
EXPLICIT_URL = "redis://otro-redis:6380/7"

DEPLOYED = ["production", "staging"]

# Importa los módulos de settings y devuelve su caché `default`. Importar no
# abre ninguna conexión: el backend de Redis conecta en la primera operación.
_SCRIPT = """
import importlib
import json
import sys

print(json.dumps({
    name: importlib.import_module("config.settings." + name).CACHES["default"]
    for name in sys.argv[1:]
}))
"""


@functools.cache
def _caches(cache_url):
    """`CACHES["default"]` de cada módulo de settings en un proceso limpio.

    `CACHE_URL` va siempre en el entorno, vacía cuando no se quiere definir:
    así gana a la de un `.env` local, que decouple solo lee si falta la variable.
    """
    env = {
        **os.environ,
        **_DUMMY_ENV,
        "CELERY_BROKER_URL": BROKER_URL,
        "CELERY_RESULT_BACKEND": RESULTS_URL,
        "CACHE_URL": cache_url,
    }
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT, "production", "staging", "local", "test", "ci"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


class TestDeployedCacheSettings:
    @pytest.mark.parametrize("name", DEPLOYED)
    def test_the_default_cache_is_redis_next_to_the_celery_broker(self, name):
        """Sin `CACHE_URL`: mismo servidor y credenciales que el broker, y una
        base de datos que no es la del broker ni la de los resultados."""
        default = _caches("")[name]
        assert default["BACKEND"] == REDIS_BACKEND
        assert default["LOCATION"] == DERIVED_URL
        assert default["LOCATION"] not in (BROKER_URL, RESULTS_URL)

    @pytest.mark.parametrize("name", DEPLOYED)
    def test_cache_url_overrides_the_derived_location(self, name):
        default = _caches(EXPLICIT_URL)[name]
        assert default["BACKEND"] == REDIS_BACKEND
        assert default["LOCATION"] == EXPLICIT_URL

    def test_each_environment_has_its_own_key_prefix(self):
        """Producción y staging nunca comparten contadores, ni apuntando al mismo
        Redis."""
        prefixes = [_caches("")[name]["KEY_PREFIX"] for name in DEPLOYED]
        assert all(prefixes)
        assert len(set(prefixes)) == len(DEPLOYED)

    @pytest.mark.parametrize("name", DEPLOYED)
    def test_a_redis_that_does_not_answer_cannot_hold_a_worker(self, name):
        """redis-py no pone timeouts: sin ellos el worker de gunicorn esperaría
        hasta su propio timeout (120 s)."""
        options = _caches("")[name]["OPTIONS"]
        assert 0 < options["socket_connect_timeout"] <= 5
        assert 0 < options["socket_timeout"] <= 5


class TestJSONSerializer:
    """Lo que se guarda en Redis es JSON, no pickle: leer un pickle ejecuta lo
    que traiga."""

    @pytest.mark.parametrize("name", DEPLOYED)
    def test_deployed_environments_do_not_pickle(self, name):
        assert _caches("")[name]["OPTIONS"]["serializer"] == "config.cache.JSONCacheSerializer"

    @pytest.mark.parametrize(
        "value", [[1731370000.25, 1731370001.5], [], "texto", 1.5, True, None, {"a": [1, 2]}]
    )
    def test_round_trip(self, value):
        serializer = JSONCacheSerializer()
        assert serializer.loads(serializer.dumps(value)) == value

    def test_integers_are_stored_raw_so_incr_works(self):
        serializer = JSONCacheSerializer()
        assert serializer.dumps(3) == 3
        assert serializer.loads(b"3") == 3

    def test_a_pickle_payload_is_never_unpickled(self):
        import pickle

        with pytest.raises(ValueError):
            JSONCacheSerializer().loads(pickle.dumps([1.0, 2.0]))

    def test_a_value_that_is_not_json_fails_when_stored(self):
        with pytest.raises(TypeError):
            JSONCacheSerializer().dumps({1, 2})


class TestCacheWithoutRedis:
    @pytest.mark.parametrize("name", ["test", "ci"])
    @pytest.mark.parametrize("cache_url", ["", EXPLICIT_URL])
    def test_tests_never_use_redis(self, name, cache_url):
        assert _caches(cache_url)[name] == {"BACKEND": LOCMEM_BACKEND}

    def test_this_test_run_is_on_the_local_memory_cache(self):
        assert isinstance(caches["default"], LocMemCache)

    def test_local_development_needs_no_redis(self):
        assert _caches("")["local"] == {"BACKEND": LOCMEM_BACKEND}

    def test_local_development_uses_redis_when_cache_url_is_set(self):
        default = _caches(EXPLICIT_URL)["local"]
        assert default["BACKEND"] == REDIS_BACKEND
        assert default["LOCATION"] == EXPLICIT_URL


# ── El contador de throttling vive en la caché `default` ────────────────────────


def _forgot(times=1):
    """Status de `times` peticiones seguidas desde la misma IP (límite: 5/hora)."""
    client = APIClient()
    return [
        client.post(FORGOT_URL, {"email": "quien@sea.com"}, format="json").status_code
        for _ in range(times)
    ]


@pytest.mark.django_db
class TestThrottleCounterIsShared:
    def test_the_count_is_stored_in_the_default_cache(self):
        assert _forgot(3) == [200, 200, 200]

        assert len(cache.get("throttle_auth_password_reset_127.0.0.1")) == 3

    def test_two_workers_on_the_same_cache_share_one_count(self, monkeypatch):
        """Cada "worker" tiene su propia conexión a la caché `default`. Como el
        almacén es el mismo, las 5 peticiones por hora son 5 entre los dos."""
        worker_a = caches["default"]
        worker_b = caches.create_connection("default")
        assert worker_b is not worker_a

        statuses = []
        for worker in (worker_a, worker_b, worker_a, worker_b, worker_a, worker_b):
            monkeypatch.setattr(ScopedRateThrottle, "cache", worker)
            statuses += _forgot()

        assert statuses == [200, 200, 200, 200, 200, 429]

    def test_a_cache_per_worker_multiplies_the_limit(self, monkeypatch):
        """Lo que pasaba sin `CACHES`: con una caché por proceso cada worker
        deja pasar su propio cupo."""
        workers = [LocMemCache(f"worker-{n}", {}) for n in range(3)]

        statuses = []
        for worker in workers:
            monkeypatch.setattr(ScopedRateThrottle, "cache", worker)
            statuses += _forgot(5)

        assert statuses == [200] * 15


# ── Redis caído ──────────────────────────────────────────────────────────────────


def _closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def redis_down(settings):
    """La caché de los entornos desplegados, contra un Redis que rechaza la conexión."""
    settings.CACHES = {
        "default": {
            "BACKEND": REDIS_BACKEND,
            "LOCATION": f"redis://127.0.0.1:{_closed_port()}/1",
            "KEY_PREFIX": "terracore-test",
            "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
        }
    }


@pytest.mark.django_db
class TestRedisDown:
    def test_a_throttled_endpoint_fails_closed_with_the_error_contract(self, redis_down, caplog):
        """Sin poder contar, el login no se atiende: 500 con `detail`, sin traza,
        y la vista no llega a entregar tokens aunque la clave sea la correcta."""
        tenant = Tenant.objects.create(name="Finca Redis")
        User.objects.create_user(email="redis@t.com", password="pass1234", tenant=tenant)

        with caplog.at_level("ERROR", logger="core.exception_handler"):
            resp = APIClient().post(
                LOGIN_URL, {"email": "redis@t.com", "password": "pass1234"}, format="json"
            )

        assert resp.status_code == 500
        assert resp.json() == {
            "detail": "Ocurrió un error interno. Por favor intenta de nuevo más tarde."
        }
        # The exception type is logged without its potentially sensitive text.
        [record] = [r for r in caplog.records if r.name == "core.exception_handler"]
        assert "ConnectionError" in record.getMessage()
        assert not record.exc_info

    def test_endpoints_without_throttle_scope_do_not_need_redis(
        self, redis_down, users, auth_client
    ):
        admin, _, _ = users

        assert APIClient().get(HEALTH_URL).status_code == 200
        assert auth_client(admin).get("/api/v1/animals/").status_code == 200
