"""The deployed compose files run the backend image CD pushed to GHCR, never a local build.

web, scheduler, celery and celery-beat share one image (the runtime stage of the same Dockerfile, only
the command differs). It is referenced by digest through a variable the deploy scripts
write to the env file, and the variable is required: without it compose stops instead of
starting a stale or empty image reference.
"""

from pathlib import Path

import pytest
import yaml

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = BACKEND_DIR.parent
APP_SERVICES = ["web", "scheduler", "celery", "celery-beat"]
DEPLOYED = [
    ("docker-compose.prod.yml", "BACK_IMAGE_TAG", ".env"),
    ("docker-compose.stg.yml", "BACK_IMAGE_TAG_STG", ".env.stg"),
]


def _load(name):
    return yaml.safe_load((BACKEND_DIR / name).read_text())


@pytest.mark.parametrize(("compose_name", "var", "env_file"), DEPLOYED)
@pytest.mark.parametrize("service", APP_SERVICES)
def test_app_service_runs_the_ghcr_image_and_does_not_build(compose_name, var, env_file, service):
    definition = _load(compose_name)["services"][service]

    assert "build" not in definition, f"{compose_name}:{service} builds on the host"
    assert definition["image"] == (
        f"ghcr.io/lumina-w/terracore-back@${{{var}:?{var} is not set in {env_file}}}"
    )


@pytest.mark.parametrize(("compose_name", "var", "env_file"), DEPLOYED)
def test_the_image_variable_is_documented_in_the_env_example(compose_name, var, env_file):
    example = BACKEND_DIR / (".env.example" if env_file == ".env" else ".env.stg.example")

    assert any(line.startswith(f"{var}=") for line in example.read_text().splitlines())


def test_local_compose_still_builds_the_backend():
    services = _load("docker-compose.yml")["services"]

    assert any("build" in definition for definition in services.values())


def test_docker_build_context_leaves_every_env_file_out():
    patterns = (BACKEND_DIR / ".dockerignore").read_text().splitlines()

    assert ".env" in patterns
    assert ".env.*" in patterns


def test_ci_compose_builds_the_dockerfiles_that_ship():
    services = _load("docker-compose.ci.yml")["services"]

    assert services["web"]["build"]["dockerfile"] == "Dockerfile"
    assert services["web"]["build"]["target"] == "runtime"
    assert services["nginx"]["build"]["dockerfile"] == "Dockerfile.nginx"


def test_ci_docker_build_check_uses_the_ci_compose_file():
    ci = yaml.safe_load((REPO_DIR / ".github" / "workflows" / "ci.yml").read_text())

    inputs = ci["jobs"]["ci"]["with"]
    assert inputs["compose-file"] == "docker-compose.ci.yml"
    assert inputs["compose-services"] == "web nginx"
