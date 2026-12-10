"""Contract tests against `contract/catalog/v1/openapi.yaml` (mikairo-back ADR 0016)."""

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from django.conf import settings
from django.core.management import call_command
from drf_spectacular.generators import SchemaGenerator
from rest_framework.test import APIClient

from tests.catalog_fixtures import PUBLIC_BASE

CONTRACT_DIR = Path(settings.BASE_DIR).parent / "contract" / "catalog" / "v1"

pytestmark = pytest.mark.django_db


@pytest.fixture(scope="module")
def contract() -> dict[str, Any]:
    return yaml.safe_load((CONTRACT_DIR / "openapi.yaml").read_text(encoding="utf-8"))


def _resolve(doc: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        node = doc["components"]["schemas"][name]
    return node


def _assert_matches(doc: dict[str, Any], node: dict[str, Any], value: Any, where: str) -> None:
    node = _resolve(doc, node)
    for key in ("oneOf", "anyOf"):
        if key in node:
            options = [_resolve(doc, o) for o in node[key]]
            if value is None:
                assert any(o.get("type") == "null" for o in options), where
                return
            errors = []
            for option in options:
                if option.get("type") == "null":
                    continue
                try:
                    _assert_matches(doc, option, value, where)
                    return
                except AssertionError as exc:
                    errors.append(str(exc))
            raise AssertionError(f"{where}: matched none of {key}: {errors}")
    kind = node.get("type")
    if isinstance(kind, list):
        if value is None:
            assert "null" in kind, where
            return
        real_types = [t for t in kind if t != "null"]
        kind = real_types[0] if len(real_types) == 1 else kind
    if node.get("properties") is not None:
        assert isinstance(value, dict), f"{where}: expected object, got {type(value).__name__}"
        props = node["properties"]
        assert set(value) <= set(props), f"{where}: extra {set(value) - set(props)}"
        missing = set(node.get("required", [])) - set(value)
        assert not missing, f"{where}: missing required {missing}"
        for name, item in value.items():
            _assert_matches(doc, props[name], item, f"{where}.{name}")
    elif kind == "array":
        assert isinstance(value, list), f"{where}: expected array"
        for idx, item in enumerate(value):
            _assert_matches(doc, node["items"], item, f"{where}[{idx}]")
    elif kind == "string":
        assert isinstance(value, str), f"{where}: expected string"
    elif kind == "integer":
        assert isinstance(value, int) and not isinstance(value, bool), f"{where}: expected int"
    elif kind == "boolean":
        assert isinstance(value, bool), f"{where}: expected bool"
    if "enum" in node and value is not None:
        assert value in node["enum"], f"{where}: {value!r} not in enum {node['enum']}"


def _resp_schema(doc: dict[str, Any], path: str, method: str = "get", status: str = "200"):
    return doc["paths"][path][method]["responses"][status]["content"]["application/json"]["schema"]


def test_catalog_contract_checksum_matches():
    expected = (CONTRACT_DIR / "SHA256SUMS").read_text(encoding="utf-8").split()[0]
    actual = hashlib.sha256((CONTRACT_DIR / "openapi.yaml").read_bytes()).hexdigest()
    assert actual == expected


def test_catalog_paths_do_not_leak_into_app_openapi_schema():
    generated = SchemaGenerator().get_schema(request=None, public=True)
    leaked = [p for p in generated["paths"] if p.startswith("/public/") or "catalog" in p]
    assert not leaked, f"Catalog paths leaked into app OpenAPI schema: {leaked}"


def test_public_responses_match_contract(contract):
    call_command("seed_catalog")
    client = APIClient()

    checks = [
        ("/api/v1/public/product", f"{PUBLIC_BASE}/product", {}),
        ("/api/v1/public/product", f"{PUBLIC_BASE}/product", {"lang": "es"}),
        ("/api/v1/public/features", f"{PUBLIC_BASE}/features", {}),
        ("/api/v1/public/features", f"{PUBLIC_BASE}/features", {"lang": "en"}),
        ("/api/v1/public/features/{code}", f"{PUBLIC_BASE}/features/animals", {}),
        ("/api/v1/public/plans", f"{PUBLIC_BASE}/plans", {}),
        ("/api/v1/public/plans", f"{PUBLIC_BASE}/plans", {"lang": "es", "currency": "COP"}),
        ("/api/v1/public/plans/{code}", f"{PUBLIC_BASE}/plans/semilla", {}),
        ("/api/v1/public/faqs", f"{PUBLIC_BASE}/faqs", {}),
        ("/api/v1/public/faqs/{code}", f"{PUBLIC_BASE}/faqs/works_offline", {"lang": "en"}),
        ("/api/v1/public/parameters", f"{PUBLIC_BASE}/parameters", {}),
    ]
    for contract_path, url, params in checks:
        response = client.get(url, params)
        assert response.status_code == 200, (url, params)
        _assert_matches(
            contract,
            _resp_schema(contract, contract_path),
            response.json(),
            f"GET {url} {params}",
        )


def test_internal_responses_match_contract(contract, internal_client):
    call_command("seed_catalog")
    checks = [
        ("/internal/catalog/v1/product", "/product"),
        ("/internal/catalog/v1/technical", "/technical"),
        ("/internal/catalog/v1/features", "/features"),
        ("/internal/catalog/v1/plans", "/plans"),
        ("/internal/catalog/v1/faqs", "/faqs"),
    ]
    for contract_path, path in checks:
        response = internal_client("GET", path)
        assert response.status_code == 200, path
        _assert_matches(
            contract,
            _resp_schema(contract, contract_path),
            response.json(),
            f"GET {contract_path}",
        )


def test_populated_technical_profile_matches_contract(contract, internal_client):
    from tests.test_catalog_technical import REPOSITORY, STACK, SURFACE

    response = internal_client(
        "PATCH",
        "/technical",
        data={
            "commercial_status": "beta",
            "in_production": True,
            "launched_on": "2026-11-30",
            "repositories": [REPOSITORY],
            "surfaces": [SURFACE, {**SURFACE, "code": "local_app", "environment": "local"}],
            "stack": [STACK],
            "clients": [{"name": "Client A"}],
            "links": [{"kind": "design", "label": "Design", "url": "https://design.test"}],
        },
    )
    assert response.status_code == 200, response.json()
    _assert_matches(
        contract,
        _resp_schema(contract, "/internal/catalog/v1/technical", method="patch"),
        response.json(),
        "PATCH /internal/catalog/v1/technical",
    )
