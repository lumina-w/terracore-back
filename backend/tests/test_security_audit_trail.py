import pytest
from django.contrib.admin.sites import site
from rest_framework.test import APIClient

from accounts.models import User
from core.admin import AuditEventAdmin
from core.audit import log_action
from core.models import AuditEvent
from exports.models import ExportRequest
from tests.auth_helpers import refresh_of

LOGIN = "/api/v1/auth/login/"
LOGOUT = "/api/v1/auth/logout/"
CHANGE_PASSWORD = "/api/v1/auth/users/me/change-password/"


def _events(action):
    return list(AuditEvent.objects.filter(action=action))


@pytest.mark.django_db
def test_login_success_and_failure_are_recorded_with_ip(users):
    admin, _, _ = users
    client = APIClient(REMOTE_ADDR="203.0.113.7")
    assert (
        client.post(LOGIN, {"email": admin.email, "password": "wrong"}, format="json").status_code
        == 400
    )
    assert (
        client.post(
            LOGIN, {"email": admin.email, "password": "pass1234"}, format="json"
        ).status_code
        == 200
    )

    failed = _events("LOGIN_FAILED")
    assert len(failed) == 1
    assert failed[0].user is None
    assert failed[0].user_email == admin.email
    assert failed[0].ip_address == "203.0.113.7"

    ok = _events("LOGIN")
    assert len(ok) == 1
    assert ok[0].user == admin
    assert ok[0].tenant_id == admin.tenant_id
    assert ok[0].ip_address == "203.0.113.7"


@pytest.mark.django_db
def test_forwarded_ip_uses_the_entry_added_by_the_proxy(users):
    admin, _, _ = users
    client = APIClient(REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="1.1.1.1, 198.51.100.9")
    client.post(LOGIN, {"email": admin.email, "password": "pass1234"}, format="json")
    assert _events("LOGIN")[0].ip_address == "198.51.100.9"


@pytest.mark.django_db
def test_logout_and_password_change_are_recorded(users, auth_client):
    admin, _, _ = users
    response = auth_client(admin).post(
        CHANGE_PASSWORD,
        {"current_password": "pass1234", "new_password": "NewValidPass1!"},
        format="json",
    )
    assert response.status_code == 200
    assert [e.user for e in _events("PASSWORD_CHANGE")] == [admin]

    APIClient().post(LOGOUT, {"refresh": refresh_of(response)}, format="json")
    assert [e.user for e in _events("LOGOUT")] == [admin]


@pytest.mark.django_db
def test_role_change_is_recorded_with_before_and_after(users, auth_client):
    admin, operator, _ = users
    response = auth_client(admin).patch(
        f"/api/v1/auth/users/{operator.pk}/", {"role": User.Role.READONLY}, format="json"
    )
    assert response.status_code == 200
    event = _events("UPDATE")[0]
    assert event.model_name == "User"
    assert event.object_id == str(operator.pk)
    assert event.user == admin
    assert event.detail["role"] == {"from": "operator", "to": "readonly"}


@pytest.mark.django_db
def test_financial_create_update_delete_are_recorded(users, auth_client):
    admin, _, _ = users
    client = auth_client(admin)
    created = client.post("/api/v1/finance/suppliers/", {"name": "Agro"}, format="json")
    assert created.status_code == 201, created.data
    pk = created.data["id"]
    assert (
        client.patch(
            f"/api/v1/finance/suppliers/{pk}/", {"name": "Agro 2"}, format="json"
        ).status_code
        == 200
    )
    assert client.delete(f"/api/v1/finance/suppliers/{pk}/").status_code == 204

    actions = sorted(
        AuditEvent.objects.filter(model_name="Supplier", object_id=pk).values_list(
            "action", flat=True
        )
    )
    assert actions == ["CREATE", "DELETE", "UPDATE"]


@pytest.mark.django_db
def test_export_flow_is_recorded(users, auth_client):
    admin, operator, _ = users
    request = auth_client(operator).post(
        "/api/v1/exports/request/", {"module": "animales", "row_count": 3}, format="json"
    )
    assert request.status_code == 201
    pk = request.data["id"]
    assert auth_client(admin).patch(f"/api/v1/exports/{pk}/approve/").status_code == 200
    assert auth_client(operator).post(f"/api/v1/exports/{pk}/consume/").status_code == 200

    actions = list(
        AuditEvent.objects.filter(object_id=pk)
        .order_by("created_at")
        .values_list("action", flat=True)
    )
    assert actions == ["EXPORT_REQUEST", "EXPORT_APPROVE", "EXPORT_CONSUME"]


@pytest.mark.django_db
def test_an_approval_is_consumed_only_once(users, auth_client):
    _, operator, _ = users
    export = ExportRequest.objects.create(
        tenant=operator.tenant,
        requested_by=operator,
        module="animales",
        status=ExportRequest.Status.APPROVED,
    )
    client = auth_client(operator)
    assert client.post(f"/api/v1/exports/{export.pk}/consume/").status_code == 200
    assert client.post(f"/api/v1/exports/{export.pk}/consume/").status_code == 404


@pytest.mark.django_db
def test_unapproved_export_activity_is_flagged(users, auth_client):
    _, operator, _ = users
    response = auth_client(operator).post(
        "/api/v1/notifications/log-csv/",
        {"action": "exportacion", "module": "animales", "row_count": 4},
        format="json",
    )
    assert response.status_code in (200, 201)
    event = _events("EXPORT")[0]
    assert event.detail == {"module": "animales", "row_count": 4, "approved": False}


@pytest.mark.django_db
def test_audit_events_are_append_only(users):
    admin, _, _ = users
    log_action(admin, "CREATE", "Supplier", "x")
    event = AuditEvent.objects.get()
    event.action = "TAMPERED"
    with pytest.raises(PermissionError):
        event.save()
    with pytest.raises(PermissionError):
        event.delete()
    with pytest.raises(PermissionError):
        AuditEvent.objects.all().update(action="TAMPERED")
    with pytest.raises(PermissionError):
        AuditEvent.objects.all().delete()
    assert AuditEvent.objects.get().action == "CREATE"


@pytest.mark.django_db
def test_deleting_a_notification_keeps_the_audit_trail(users, auth_client):
    admin, _, _ = users
    log_action(admin, "DELETE", "Sale", "1")
    from notifications.models import Notification

    notification = Notification.objects.filter(recipient=admin).first()
    if notification is not None:
        auth_client(admin).delete(f"/api/v1/notifications/{notification.pk}/")
    assert AuditEvent.objects.filter(action="DELETE", model_name="Sale").count() == 1


def test_admin_is_read_only():
    model_admin = AuditEventAdmin(AuditEvent, site)
    assert not model_admin.has_add_permission(None)
    assert not model_admin.has_change_permission(None)
    assert not model_admin.has_delete_permission(None)
