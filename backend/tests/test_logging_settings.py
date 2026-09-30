"""El logging de producción y staging saca los errores por stdout del contenedor.

Antes el root logger no tenía handler: en `web` un `logger.error` solo salía por
el handler de último recurso de Python (sin fecha, nivel ni logger) y los 500 de
`django.request` no salían, y en `celery` el formato era el de Celery. Nadie
había comprobado que el marcador `[BILLING_DOUBLE_PAYMENT]` de
`billing.services` llegara a `docker compose logs`.

Los settings desplegados se importan con valores de relleno para las variables
obligatorias: ni el test ni el subproceso leen secretos ni un `.env`.
"""

import importlib
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from billing import services

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEPLOYED_SETTINGS = ["config.settings.production", "config.settings.staging"]

# Solo lo que `base.py` exige para importarse. Valores de relleno.
_DUMMY_ENV = {
    "SECRET_KEY": "logging-settings-test-only",
    "DEBUG": "False",
    "ALLOWED_HOSTS": "localhost",
    "DB_NAME": "x",
    "DB_USER": "x",
    "DB_PASSWORD": "x",
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
}


def _level(value):
    return value if isinstance(value, int) else logging.getLevelNamesMapping()[value]


def _effective_level(logging_config, name):
    """Nivel efectivo de `name` según el dict de LOGGING, subiendo por sus
    padres hasta el root, como hace `logging`."""
    loggers = logging_config.get("loggers", {})
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        level = loggers.get(".".join(parts[:end]), {}).get("level")
        if level is not None:
            return _level(level)
    return _level(logging_config["root"]["level"])


def _reaches_root(logging_config, name):
    """Si los registros de `name` propagan hasta el root sin cortarse."""
    loggers = logging_config.get("loggers", {})
    parts = name.split(".")
    return all(
        loggers.get(".".join(parts[:end]), {}).get("propagate", True)
        for end in range(len(parts), 0, -1)
    )


@pytest.fixture(params=DEPLOYED_SETTINGS)
def deployed(request):
    return importlib.import_module(request.param)


class TestDeployedLoggingConfig:
    def test_the_console_handler_writes_to_stdout_with_time_level_and_logger(self, deployed):
        handler = deployed.LOGGING["handlers"]["console"]
        assert handler["class"] == "logging.StreamHandler"
        assert handler["stream"] == "ext://sys.stdout"
        fmt = deployed.LOGGING["formatters"][handler["formatter"]]["format"]
        for field in ("%(asctime)s", "%(levelname)s", "%(name)s", "%(message)s"):
            assert field in fmt

    def test_the_root_logger_uses_the_console_handler(self, deployed):
        root = deployed.LOGGING["root"]
        assert "console" in root["handlers"]
        assert _level(root["level"]) <= logging.ERROR
        assert deployed.LOGGING["disable_existing_loggers"] is False

    @pytest.mark.parametrize(
        "name", ["billing.services", "billing.tasks", "celery.app.trace", "django.request"]
    )
    def test_errors_reach_the_console(self, deployed, name):
        assert _effective_level(deployed.LOGGING, name) <= logging.ERROR
        assert _reaches_root(deployed.LOGGING, name)

    def test_billing_and_celery_keep_info(self, deployed):
        assert _effective_level(deployed.LOGGING, "billing.services") == logging.INFO
        assert _effective_level(deployed.LOGGING, "celery") == logging.INFO

    def test_client_errors_are_not_logged_request_by_request(self, deployed):
        assert _effective_level(deployed.LOGGING, "django.request") == logging.ERROR

    def test_celery_does_not_replace_the_root_handler(self, deployed):
        assert deployed.CELERY_WORKER_HIJACK_ROOT_LOGGER is False


# Arranca Django con los settings desplegados (que es cuando se aplica LOGGING),
# escribe con el logger real de `billing.services` y después monta el logging
# del worker y de beat de Celery (`setup_logging_subsystem`, lo que corren al
# arrancar con `-l info`) y vuelve a escribir.
_SCRIPT = """
import logging

import django

django.setup()

from billing import services
from config.celery import app

marker = services.DOUBLE_PAYMENT_LOG_MARKER
services.logger.error("[%s] web tenant=1", marker)
logging.getLogger("django.request").warning("Not Found: /ruido")
logging.getLogger("django.request").error("Internal Server Error: /api/v1/roto/")

app.log.setup_logging_subsystem(loglevel="INFO")
services.logger.error("[%s] worker tenant=2", marker)
logging.getLogger("billing.tasks").info("charge_monthly_subscriptions: dispatched=0")
"""

_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4} (?P<level>[A-Z]+) (?P<name>\S+) "
)


@pytest.mark.parametrize("settings_module", DEPLOYED_SETTINGS)
def test_a_billing_error_reaches_stdout_in_web_and_in_celery(settings_module):
    env = {**os.environ, **_DUMMY_ENV, "DJANGO_SETTINGS_MODULE": settings_module}

    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    marker = f"[{services.DOUBLE_PAYMENT_LOG_MARKER}]"

    for where in ("web tenant=1", "worker tenant=2"):
        [line] = [line for line in lines if f"{marker} {where}" in line]
        match = _LINE.match(line)
        assert match, line
        assert (match["level"], match["name"]) == ("ERROR", "billing.services")

    assert any(
        "ERROR django.request Internal Server Error: /api/v1/roto/" in line for line in lines
    )
    assert any("INFO billing.tasks charge_monthly_subscriptions" in line for line in lines)
    assert not any("/ruido" in line for line in lines)
    # Una sola salida: ni el handler de último recurso ni uno de Celery repiten
    # la línea por stderr.
    assert marker not in result.stderr
