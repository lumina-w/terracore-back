from datetime import date
from decimal import Decimal

import pytest
from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from notifications.middleware import set_current_user
from notifications.models import Notification
from rest_framework.test import APIClient

RECENT_URL = "/api/v1/notifications/recent/"


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return c


def _make_notification(tenant, recipient, **kwargs):
    return Notification.objects.create(
        tenant=tenant,
        recipient=recipient,
        type=kwargs.get("type", Notification.Type.ANIMAL_CREATED),
        message=kwargs.get("message", "Test notification"),
    )


@pytest.fixture
def farm(db):
    tenant = Tenant.objects.create(name="FarmNotif")
    admin = User.objects.create_user(
        email="admin@notif.com", password="pass1234",
        tenant=tenant, role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="op@notif.com", password="pass1234",
        tenant=tenant, role=User.Role.OPERATOR,
    )
    return tenant, admin, operator


@pytest.mark.django_db
def test_notification_created_on_animal_post_save(farm):
    tenant, admin, operator = farm
    set_current_user(operator)
    try:
        Animal.objects.create(
            tenant=tenant, code="N001", name="TestAnimal", type="bovino",
            breed="Holstein", birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"), location="establo_norte",
            purchase_price=Decimal("2000000.00"),
        )
    finally:
        set_current_user(None)
    assert Notification.objects.filter(tenant=tenant, recipient=admin).count() == 1
    n = Notification.objects.get(tenant=tenant, recipient=admin)
    assert n.type == Notification.Type.ANIMAL_CREATED
    assert n.actor == operator


@pytest.mark.django_db
def test_notifications_recent_endpoint_returns_10_max(farm):
    tenant, admin, _ = farm
    for i in range(15):
        _make_notification(tenant, admin, message=f"Notif {i}")
    resp = _client(admin).get(RECENT_URL)
    assert resp.status_code == 200
    assert len(resp.data["results"]) == 10
    assert resp.data["count"] == 10


@pytest.mark.django_db
def test_notifications_filtered_by_tenant(farm):
    tenant, admin, _ = farm
    other_tenant = Tenant.objects.create(name="OtherFarm")
    other_admin = User.objects.create_user(
        email="other@notif.com", password="pass1234",
        tenant=other_tenant, role=User.Role.ADMIN,
    )
    _make_notification(tenant, admin, message="Mine")
    _make_notification(other_tenant, other_admin, message="Theirs")
    resp = _client(admin).get(RECENT_URL)
    assert resp.status_code == 200
    assert len(resp.data["results"]) == 1
    assert resp.data["results"][0]["message"] == "Mine"


@pytest.mark.django_db
def test_notification_timestamp_ordering(farm):
    tenant, admin, _ = farm
    for i in range(5):
        _make_notification(tenant, admin, message=f"Msg {i}")
    resp = _client(admin).get(RECENT_URL)
    assert resp.status_code == 200
    timestamps = [n["created_at"] for n in resp.data["results"]]
    assert timestamps == sorted(timestamps, reverse=True)
