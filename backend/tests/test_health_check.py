"""Tests for the /health/ liveness endpoint (real DB check)."""

from unittest.mock import patch

import pytest
from rest_framework.test import APIClient

HEALTH_URL = "/api/v1/health/"


@pytest.mark.django_db
def test_health_check_ok():
    resp = APIClient().get(HEALTH_URL)
    assert resp.status_code == 200
    assert resp.data == {"status": "ok"}


@pytest.mark.django_db
def test_health_check_db_error():
    with patch("django.db.connection.cursor", side_effect=Exception("db down")):
        resp = APIClient().get(HEALTH_URL)
    assert resp.status_code == 503
    assert resp.data == {"status": "db_error"}
