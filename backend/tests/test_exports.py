"""Tests for exports/ plan gating (IsProfessionalOrEnterprise)."""

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from rest_framework.test import APIClient

REQUEST_URL = "/api/v1/exports/request/"
CHECK_URL = "/api/v1/exports/check/?module=insumos"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _admin(plan):
    tenant = Tenant.objects.create(name=f"Farm-{plan}")
    user = User.objects.create_user(
        email=f"admin-{plan}@farm.com", password="pass1234",
        tenant=tenant, role=User.Role.ADMIN, plan=plan,
    )
    return tenant, user


@pytest.mark.django_db
def test_export_request_forbidden_for_trial_plan():
    _, user = _admin(User.Plan.TRIAL)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_request_forbidden_for_semilla_plan():
    _, user = _admin(User.Plan.SEMILLA)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_request_allowed_for_profesional_plan():
    _, user = _admin(User.Plan.PROFESIONAL)
    resp = _client(user).post(REQUEST_URL, {"module": "insumos", "row_count": 3}, format="json")
    assert resp.status_code == 201


@pytest.mark.django_db
def test_export_check_forbidden_for_trial_plan():
    _, user = _admin(User.Plan.TRIAL)
    resp = _client(user).get(CHECK_URL)
    assert resp.status_code == 403


@pytest.mark.django_db
def test_export_check_allowed_for_enterprise_plan():
    _, user = _admin(User.Plan.ENTERPRISE)
    resp = _client(user).get(CHECK_URL)
    assert resp.status_code == 200
