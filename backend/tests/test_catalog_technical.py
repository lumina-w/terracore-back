"""`/internal/catalog/v1/technical` (mikairo-back ADR 0017): status and technical map edited from Lúmina OS."""

import pytest
from django.db import connection

from catalog.models import CatalogChangeLog, ProductTechnicalProfile

pytestmark = pytest.mark.django_db

REPOSITORY = {
    "code": "api",
    "name": "example/api",
    "role": "backend",
    "url": "https://git.example.test/api",
    "default_branch": "dev",
    "description": None,
}
SURFACE = {
    "code": "prod_app",
    "environment": "prod",
    "kind": "app",
    "label": "App",
    "url": "https://app.example.test",
    "provider": "vps",
    "service": "example-production-proxy",
    "internal_port": 8081,
    "health_url": "https://app.example.test/api/v1/health",
    "repository": "api",
}
STACK = {
    "code": "django",
    "layer": "backend",
    "category": "framework",
    "name": "Django",
    "version": "5.2",
    "url": None,
    "repository": "api",
}


def test_empty_profile_reports_the_runtime(internal_client):
    body = internal_client("GET", "/technical").json()
    assert body["commercial_status"] is None
    assert body["surfaces"] == body["repositories"] == body["stack"] == []
    assert body["runtime"]["django"]
    assert body["runtime"]["python"]
    # Tests run on SQLite; on PostgreSQL the backend reports its server version.
    assert body["runtime"]["postgresql"] == (
        f"{connection.pg_version // 10000}.{connection.pg_version % 10000}"
        if connection.vendor == "postgresql"
        else None
    )


def test_patch_replaces_only_the_lists_given(internal_client):
    response = internal_client(
        "PATCH",
        "/technical",
        data={
            "commercial_status": "beta",
            "in_production": True,
            "launched_on": "2026-11-30",
            "repositories": [REPOSITORY],
            "surfaces": [SURFACE],
            "stack": [STACK],
            "clients": [{"name": "Client A"}],
            "links": [{"kind": "design", "label": "Design", "url": "https://design.test"}],
        },
    )
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["surfaces"] == [SURFACE]
    assert body["clients"] == [{"name": "Client A", "url": None, "segment": None}]
    assert body["launched_on"] == "2026-11-30"

    second = internal_client("PATCH", "/technical", data={"commercial_status": "live"}).json()
    assert second["commercial_status"] == "live"
    assert second["surfaces"] == [SURFACE]
    assert CatalogChangeLog.objects.filter(resource_type="technical").count() == 2


@pytest.mark.parametrize(
    "data",
    [
        {"commercial_status": "soon"},
        {"surfaces": [{**SURFACE, "environment": "qa"}]},
        {"surfaces": [{**SURFACE, "internal_port": 70000}]},
        {"surfaces": [{**SURFACE, "url": "ftp://x"}]},
        {"repositories": [{**REPOSITORY, "token": "x"}]},
        {"repositories": [REPOSITORY, REPOSITORY]},
        {"links": [{"kind": "wiki", "label": "x", "url": "https://x.test"}]},
        {"unknown": 1},
    ],
)
def test_invalid_values_are_rejected(internal_client, data):
    response = internal_client("PATCH", "/technical", data=data)
    assert response.status_code == 400
    assert ProductTechnicalProfile.objects.filter(commercial_status="soon").count() == 0


def test_unknown_repository_reference_is_rejected(internal_client):
    response = internal_client("PATCH", "/technical", data={"surfaces": [SURFACE]})
    assert response.status_code == 400
    assert "surfaces[0].repository" in str(response.json())


def test_removing_a_referenced_repository_is_rejected(internal_client):
    internal_client("PATCH", "/technical", data={"repositories": [REPOSITORY], "stack": [STACK]})
    response = internal_client("PATCH", "/technical", data={"repositories": []})
    assert response.status_code == 400


def test_stale_update_conflicts(internal_client):
    internal_client("PATCH", "/technical", data={"commercial_status": "beta"})
    response = internal_client(
        "PATCH",
        "/technical",
        data={"commercial_status": "live"},
        headers={"HTTP_IF_UNMODIFIED_SINCE": "2000-01-01T00:00:00Z"},
    )
    assert response.status_code == 409


def test_write_needs_the_write_scope(internal_client, make_catalog_token):
    read_only = make_catalog_token(scope="catalog:read")
    assert internal_client("GET", "/technical", token=read_only).status_code == 200
    read_only = make_catalog_token(scope="catalog:read")
    response = internal_client("PATCH", "/technical", data={}, token=read_only)
    assert response.status_code == 403


def test_more_than_the_item_limit_is_rejected(internal_client):
    links = [{"kind": "other", "label": f"L{i}", "url": f"https://x.test/{i}"} for i in range(101)]
    assert internal_client("PATCH", "/technical", data={"links": links}).status_code == 400


def test_import_command_loads_a_file(tmp_path):
    import json

    from django.core.management import call_command
    from django.core.management.base import CommandError

    good = tmp_path / "technical.json"
    good.write_text(json.dumps({"repositories": [REPOSITORY], "commercial_status": "beta"}))
    call_command("import_technical_profile", str(good))
    profile = ProductTechnicalProfile.objects.get()
    assert profile.commercial_status == "beta"
    assert profile.repositories[0]["code"] == "api"

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"surfaces": [SURFACE | {"repository": "missing"}]}))
    with pytest.raises(CommandError):
        call_command("import_technical_profile", str(bad))
    with pytest.raises(CommandError):
        call_command("import_technical_profile", str(tmp_path / "absent.json"))
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({"commercial_status": "soon"}))
    with pytest.raises(CommandError):
        call_command("import_technical_profile", str(invalid))
