import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from core.models import Tenant
from notifications.models import Notification


def _auth_client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {str(token.access_token)}")
    return client


@pytest.mark.django_db
def test_profile_edit_and_password_change_go_to_history_but_not_own_bell():
    tenant = Tenant.objects.create(name="Finca Sol")
    admin = User.objects.create_user(
        email="admin@sol.com",
        password="OldPassword123!",
        full_name="Admin Sol",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="op@sol.com",
        password="OpPassword123!",
        full_name="Operario Sol",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )

    # 1. Minimal own-profile edit (phone only)
    resp = _auth_client(admin).patch(
        "/api/v1/auth/users/me/",
        {"phone": "+57 3001234567"},
        format="json",
    )
    assert resp.status_code == 200

    # 2. Minimal edit on another user's profile (documento only)
    resp = _auth_client(admin).patch(
        f"/api/v1/auth/users/{operator.id}/",
        {"documento": "1020304050"},
        format="json",
    )
    assert resp.status_code == 200

    # 3. Password change
    resp = _auth_client(admin).post(
        "/api/v1/auth/users/me/change-password/",
        {"current_password": "OldPassword123!", "new_password": "NewPassword123!"},
        format="json",
    )
    assert resp.status_code == 200
    admin.refresh_from_db()

    # Historial (?global=true) shows all 3 events
    hist = _auth_client(admin).get("/api/v1/notifications/?global=true")
    assert hist.status_code == 200
    hist_types = [n["type"] for n in hist.data["notifications"]]
    assert hist_types.count(Notification.Type.USER_UPDATED) >= 2
    assert Notification.Type.PASSWORD_CHANGED in hist_types

    # Admin's own bell (/recent/) does NOT show admin's routine self-edits or password change
    recent_admin = _auth_client(admin).get("/api/v1/notifications/recent/")
    assert recent_admin.status_code == 200
    assert recent_admin.data["results"] == []

    # Operator's bell DOES show the edits performed by another user (admin)
    recent_op = _auth_client(operator).get("/api/v1/notifications/recent/")
    assert recent_op.status_code == 200
    assert len(recent_op.data["results"]) >= 3

    # Important notifications (e.g. stock_low or animal_deleted) DO appear in admin's bell
    Notification.objects.create(
        tenant=tenant,
        recipient=admin,
        actor=admin,
        type=Notification.Type.ANIMAL_DELETED,
        message="Eliminó animal",
    )
    recent_after = _auth_client(admin).get("/api/v1/notifications/recent/")
    assert [n["type"] for n in recent_after.data["results"]] == [Notification.Type.ANIMAL_DELETED]
