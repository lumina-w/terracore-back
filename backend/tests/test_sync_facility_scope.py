"""El pull de `/sync/` dice con qué alcance por sede recortó las filas.

Cuando un admin le retira una sede a un usuario, ninguna fila cambia: las de esa
sede dejan de venir en el pull incremental y el dispositivo las seguía mostrando
sin conexión hasta su pull completo diario. Y las filas viejas de una sede recién
otorgada quedaban detrás de su `last_sync`. `facility_scope` le permite notarlo:
`null` si el usuario no está acotado (el admin nunca lo está) o la lista ordenada
de sus sedes, vacía si está acotado y no le queda ninguna. El cliente compara
con el alcance de su último pull.

Solo informa: lo que el usuario lee lo sigue decidiendo
`scope_to_permitted_facilities`.
"""

from datetime import date
from decimal import Decimal

import pytest
from rest_framework.test import APIClient
from sync.services import facility_scope

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission

pytestmark = pytest.mark.django_db

SYNC_URL = "/api/v1/sync/"
PERMISSIONS_URL = "/api/v1/facilities/permissions/"
USERS_URL = "/api/v1/auth/users/"
FACILITIES_URL = "/api/v1/facilities/"


def _api(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _pull(user, **params):
    resp = _api(user).get(SYNC_URL, params)
    assert resp.status_code == 200, resp.content
    return resp.json()


def _animal(tenant, code, facility):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Brahman",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("1000.00"),
        facility=facility,
    )


def _codes(data):
    return sorted(row["code"] for row in data["animals"])


@pytest.fixture
def world():
    tenant = Tenant.objects.create(name="Finca Alcance", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    boss = User.objects.create_user(
        email="boss@alcance.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )
    free = User.objects.create_user(
        email="free@alcance.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    scoped = User.objects.create_user(
        email="scoped@alcance.co", password="pass1234", tenant=tenant, role=User.Role.OPERATOR
    )
    permission = UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    _animal(tenant, "ANI-A", a)
    _animal(tenant, "ANI-B", b)
    _animal(tenant, "ANI-0", None)
    return {
        "tenant": tenant,
        "a": a,
        "b": b,
        "boss": boss,
        "free": free,
        "scoped": scoped,
        "permission": permission,
    }


def _grant(world, user, facility):
    resp = _api(world["boss"]).post(
        PERMISSIONS_URL, {"user": str(user.pk), "facility": str(facility.pk)}, format="json"
    )
    assert resp.status_code == 201, resp.content
    return resp.json()["id"]


def _revoke(world, permission_id):
    resp = _api(world["boss"]).delete(f"{PERMISSIONS_URL}{permission_id}/")
    assert resp.status_code == 204, resp.content


class TestScopeInThePullAnswer:
    def test_an_admin_is_never_restricted(self, world):
        data = _pull(world["boss"])

        assert data["facility_scope"] is None
        assert _codes(data) == ["ANI-0", "ANI-A", "ANI-B"]

    def test_an_admin_with_a_permission_row_of_their_own_is_still_unrestricted(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["boss"], facility=world["a"]
        )

        assert _pull(world["boss"])["facility_scope"] is None

    def test_a_user_who_was_never_restricted(self, world):
        data = _pull(world["free"])

        assert data["facility_scope"] is None
        assert _codes(data) == ["ANI-0", "ANI-A", "ANI-B"]

    def test_a_restricted_user_gets_the_sorted_ids_of_their_facilities(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["scoped"], facility=world["b"]
        )

        data = _pull(world["scoped"])

        assert data["facility_scope"] == sorted([str(world["a"].pk), str(world["b"].pk)])
        # Lo anunciado es lo que recortó las filas: sin las que no tienen sede.
        assert _codes(data) == ["ANI-A", "ANI-B"]

    def test_a_restricted_user_with_no_facility_gets_an_empty_list_not_null(self, world):
        _revoke(world, world["permission"].pk)

        data = _pull(world["scoped"])

        assert data["facility_scope"] == []
        assert data["facility_scope"] is not None
        assert data["animals"] == []

    def test_every_page_and_a_pull_of_some_models_carry_it(self, world):
        scope = [str(world["a"].pk)]

        assert _pull(world["scoped"], models="tools")["facility_scope"] == scope
        first = _pull(world["scoped"])
        assert _pull(world["scoped"], last_sync=first["server_timestamp"])["facility_scope"] == (
            scope
        )

    def test_the_helper_mirrors_permitted_facility_ids(self, world):
        assert facility_scope(world["boss"]) is None
        assert facility_scope(world["free"]) is None
        assert facility_scope(world["scoped"]) == [str(world["a"].pk)]


class TestScopeChanges:
    def test_a_grant_shows_in_the_next_incremental_pull_that_brings_no_row(self, world):
        before = _pull(world["scoped"])
        assert before["facility_scope"] == [str(world["a"].pk)]

        _grant(world, world["scoped"], world["b"])
        after = _pull(world["scoped"], last_sync=before["server_timestamp"])

        assert after["facility_scope"] == sorted([str(world["a"].pk), str(world["b"].pk)])
        # El incremental no trae las filas viejas de la sede nueva: por eso el
        # cliente necesita el alcance para saber que tiene que pedir todo.
        assert after["animals"] == []
        assert _codes(_pull(world["scoped"])) == ["ANI-A", "ANI-B"]

    def test_a_revoke_shows_in_the_next_incremental_pull_that_brings_no_row(self, world):
        second = _grant(world, world["scoped"], world["b"])
        before = _pull(world["scoped"])
        assert _codes(before) == ["ANI-A", "ANI-B"]

        _revoke(world, second)
        after = _pull(world["scoped"], last_sync=before["server_timestamp"])

        assert after["facility_scope"] == [str(world["a"].pk)]
        assert after["animals"] == []
        assert _codes(_pull(world["scoped"])) == ["ANI-A"]

    def test_the_first_restriction_of_a_free_user_goes_from_null_to_a_list(self, world):
        assert _pull(world["free"])["facility_scope"] is None

        _grant(world, world["free"], world["b"])

        assert _pull(world["free"])["facility_scope"] == [str(world["b"].pk)]

    def test_deleting_a_facility_takes_it_out_of_the_scope(self, world):
        _grant(world, world["scoped"], world["b"])

        resp = _api(world["boss"]).delete(f"{FACILITIES_URL}{world['b'].pk}/")
        assert resp.status_code == 204, resp.content

        assert _pull(world["scoped"])["facility_scope"] == [str(world["a"].pk)]

    def test_a_role_change_to_and_from_admin_moves_the_scope(self, world):
        scoped = world["scoped"]

        resp = _api(world["boss"]).patch(
            f"{USERS_URL}{scoped.pk}/", {"role": "admin"}, format="json"
        )
        assert resp.status_code == 200, resp.content
        promoted = User.objects.get(pk=scoped.pk)
        data = _pull(promoted)
        assert data["facility_scope"] is None
        assert _codes(data) == ["ANI-0", "ANI-A", "ANI-B"]

        # La API no deja que un admin le baje el rol a otro: se hace en la base.
        # Sus accesos por sede siguen ahí, y vuelven a acotarlo.
        User.objects.filter(pk=scoped.pk).update(role=User.Role.OPERATOR)
        demoted = User.objects.get(pk=scoped.pk)
        data = _pull(demoted)
        assert data["facility_scope"] == [str(world["a"].pk)]
        assert _codes(data) == ["ANI-A"]
