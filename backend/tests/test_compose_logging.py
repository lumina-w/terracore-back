"""Los servicios de la app rotan su log de Docker en producción y staging.

Antes los compose no definían `logging:`: cada contenedor usaba el driver por
defecto del daemon (`json-file` sin límite), así que el log crecía hasta que el
contenedor se borraba y podía llenar el disco del VPS. Se lee el YAML: no hace
falta Docker. Valores elegidos y por qué: docs/DEPLOYMENT.md § Monitor logs.
"""

import re
from pathlib import Path

import pytest
import yaml

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEPLOYED_COMPOSE_FILES = ["docker-compose.prod.yml", "docker-compose.stg.yml"]
APP_SERVICES = ["web", "scheduler", "celery", "celery-beat"]

# `max-size` de json-file: un número con unidad k, m o g (Docker también acepta
# bytes sin unidad, pero un número suelto casi siempre es un error de tipeo).
_SIZE = re.compile(r"^[1-9]\d*[kmg]$")


def _log_config(compose_name, service):
    compose = yaml.safe_load((BACKEND_DIR / compose_name).read_text())
    return compose["services"][service].get("logging") or {}


@pytest.mark.parametrize("compose_name", DEPLOYED_COMPOSE_FILES)
@pytest.mark.parametrize("service", APP_SERVICES)
def test_app_service_rotates_its_json_file_log(compose_name, service):
    where = f"{compose_name}:{service}"
    log_config = _log_config(compose_name, service)

    assert log_config.get("driver") == "json-file", f"{where} sin driver json-file"
    options = log_config.get("options") or {}
    # Docker solo acepta strings en las opciones del driver.
    max_size, max_file = options.get("max-size"), options.get("max-file")
    assert isinstance(max_size, str) and _SIZE.match(max_size), f"{where} max-size={max_size!r}"
    # Con max-file 1 cada rotación borra todo el historial del contenedor.
    max_file_ok = isinstance(max_file, str) and max_file.isdigit() and int(max_file) >= 2
    assert max_file_ok, f"{where} max-file={max_file!r}"
