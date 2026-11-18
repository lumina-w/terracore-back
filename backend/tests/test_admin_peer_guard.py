import pytest

from accounts.models import User

pytestmark = pytest.mark.django_db


@pytest.fixture
def peer_admin(users):
    admin, *_ = users
    return User.objects.create_user(
        email="admin2@a.com", password="pass1234", tenant=admin.tenant, role=User.Role.ADMIN
    )


def url(user):
    return f"/api/v1/auth/users/{user.pk}/"


def test_cannot_change_role_of_another_admin(users, peer_admin, auth_client):
    res = auth_client(users[0]).patch(url(peer_admin), {"role": "operator"}, format="json")
    assert res.status_code == 403
    assert "otro administrador" in res.data["detail"]
    peer_admin.refresh_from_db()
    assert peer_admin.role == User.Role.ADMIN


def test_cannot_deactivate_another_admin(users, peer_admin, auth_client):
    res = auth_client(users[0]).patch(url(peer_admin), {"is_active": False}, format="json")
    assert res.status_code == 403
    peer_admin.refresh_from_db()
    assert peer_admin.is_active


def test_cannot_delete_another_admin(users, peer_admin, auth_client):
    res = auth_client(users[0]).delete(url(peer_admin))
    assert res.status_code == 403
    assert User.objects.filter(pk=peer_admin.pk).exists()


def test_resending_same_values_and_editing_other_fields_is_allowed(users, peer_admin, auth_client):
    body = {"role": "admin", "is_active": True, "position": "Gerente"}
    res = auth_client(users[0]).patch(url(peer_admin), body, format="json")
    assert res.status_code == 200
    peer_admin.refresh_from_db()
    assert peer_admin.position == "Gerente"


def test_operator_target_still_manageable(users, auth_client):
    admin, operator, _ = users
    client = auth_client(admin)
    assert client.patch(url(operator), {"is_active": False}, format="json").status_code == 200
    assert client.delete(url(operator)).status_code == 204


def test_self_rules_unchanged(users, auth_client):
    admin = users[0]
    client = auth_client(admin)
    assert client.patch(url(admin), {"role": "operator"}, format="json").status_code == 403
    assert client.delete(url(admin)).status_code == 403
    assert client.patch(url(admin), {"position": "Dueño"}, format="json").status_code == 200
