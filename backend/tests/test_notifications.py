from datetime import date, timedelta
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from health.models import VaccineRecord
from inventory.models import Supply
from notifications.middleware import set_current_user
from notifications.models import Notification
from notifications.services import (
    _notificar_dosis_proximas,
    _notificar_stock_critico,
    _notificar_vacunas_vencidas,
)

RECENT_URL = "/api/v1/notifications/recent/"
LIST_URL = "/api/v1/notifications/"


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
        email="admin@notif.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
    )
    operator = User.objects.create_user(
        email="op@notif.com",
        password="pass1234",
        tenant=tenant,
        role=User.Role.OPERATOR,
    )
    return tenant, admin, operator


# ── Existing tests ──


@pytest.mark.django_db
def test_notification_created_on_animal_post_save(farm):
    tenant, admin, operator = farm
    set_current_user(operator)
    try:
        Animal.objects.create(
            tenant=tenant,
            code="N001",
            name="TestAnimal",
            type="bovino",
            breed="Holstein",
            birth_date=date(2020, 1, 15),
            weight_kg=Decimal("500.00"),
            location="establo_norte",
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
        email="other@notif.com",
        password="pass1234",
        tenant=other_tenant,
        role=User.Role.ADMIN,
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


# ── New tests: scheduled generation ──


def _animal(tenant, code, name):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=name,
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 1),
        weight_kg=Decimal("450.00"),
        location="potrero",
        purchase_price=Decimal("1500000.00"),
    )


def _vaccine_record(tenant, animal, vaccine_name, next_dose):
    from django.utils import timezone

    return VaccineRecord.objects.create(
        tenant=tenant,
        animal=animal,
        vaccine_name=vaccine_name,
        applied_at=timezone.now() - timedelta(days=60),
        expires_at=next_dose,
    )


@pytest.mark.django_db
def test_notificar_dosis_proximas_creates_vacuna_hoy(farm):
    """_notificar_dosis_proximas creates vacuna_hoy for a next dose that falls tomorrow."""
    tenant, admin, _ = farm
    from django.utils import timezone

    manana = timezone.localdate() + timedelta(days=1)
    record = _vaccine_record(tenant, _animal(tenant, "A001", "Vaca1"), "Antiparasitario", manana)

    _notificar_dosis_proximas()

    notifs = Notification.objects.filter(
        tenant=tenant,
        recipient=admin,
        type=Notification.Type.VACUNA_HOY,
    )
    assert notifs.count() == 1
    assert notifs.first().referencia_id == record.id


@pytest.mark.django_db
def test_notificar_vacunas_vencidas_creates_notification(farm):
    """_notificar_vacunas_vencidas creates vacuna_vencida for a next dose that passed."""
    tenant, admin, _ = farm
    from django.utils import timezone

    ayer = timezone.localdate() - timedelta(days=1)
    record = _vaccine_record(tenant, _animal(tenant, "A002", "Toro1"), "Aftosa", ayer)

    _notificar_vacunas_vencidas()

    notifs = Notification.objects.filter(
        tenant=tenant,
        recipient=admin,
        type=Notification.Type.VACUNA_VENCIDA,
    )
    assert notifs.count() == 1
    assert notifs.first().referencia_id == record.id


@pytest.mark.django_db
def test_notificar_stock_critico_creates_notification(farm):
    """_notificar_stock_critico creates stock_critico when quantity < min_quantity."""
    tenant, admin, _ = farm
    supply = Supply.objects.create(
        tenant=tenant,
        name="Vitamina E",
        category="medicamento",
        quantity=Decimal("2.00"),
        min_quantity=Decimal("10.00"),
        unit="litros",
    )

    _notificar_stock_critico()

    notifs = Notification.objects.filter(
        tenant=tenant,
        recipient=admin,
        type=Notification.Type.STOCK_CRITICO,
    )
    assert notifs.count() == 1
    assert notifs.first().referencia_id == supply.id


@pytest.mark.django_db
def test_animal_enfermo_signal(farm):
    """animal_enfermo notification fires when health_status transitions to 'enfermo'."""
    tenant, admin, operator = farm
    set_current_user(operator)
    try:
        animal = Animal.objects.create(
            tenant=tenant,
            code="E001",
            name="EnfermoTest",
            type="bovino",
            breed="Criollo",
            birth_date=date(2021, 3, 1),
            weight_kg=Decimal("300.00"),
            location="establo",
            purchase_price=Decimal("1000000.00"),
        )
        Notification.objects.all().delete()

        animal.health_status = Animal.HealthStatus.ENFERMO
        animal.save()
    finally:
        set_current_user(None)

    notifs = Notification.objects.filter(
        tenant=tenant,
        recipient=admin,
        type=Notification.Type.ANIMAL_ENFERMO,
    )
    assert notifs.count() == 1
    assert notifs.first().referencia_id == animal.id


@pytest.mark.django_db
def test_scheduled_generation_no_duplicates(farm):
    """Running _notificar_stock_critico twice does not duplicate notifications per user."""
    tenant, admin, operator = farm
    Supply.objects.create(
        tenant=tenant,
        name="Calcio",
        category="suplementos",
        quantity=Decimal("1.00"),
        min_quantity=Decimal("5.00"),
        unit="kg",
    )

    _notificar_stock_critico()
    count_after_first = Notification.objects.filter(
        tenant=tenant,
        type=Notification.Type.STOCK_CRITICO,
    ).count()

    _notificar_stock_critico()
    count_after_second = Notification.objects.filter(
        tenant=tenant,
        type=Notification.Type.STOCK_CRITICO,
    ).count()

    assert count_after_second == count_after_first


# ── New tests: endpoints ──


@pytest.mark.django_db
def test_patch_marcar_leida(farm):
    tenant, admin, _ = farm
    n = _make_notification(tenant, admin)
    url = f"/api/v1/notifications/{n.id}/mark-read/"
    resp = _client(admin).patch(url)
    assert resp.status_code == 200
    n.refresh_from_db()
    assert n.read is True
    assert n.leida_at is not None


@pytest.mark.django_db
def test_delete_notification(farm):
    tenant, admin, _ = farm
    n = _make_notification(tenant, admin)
    url = f"/api/v1/notifications/{n.id}/"
    resp = _client(admin).delete(url)
    assert resp.status_code == 204
    assert not Notification.objects.filter(pk=n.id).exists()


@pytest.mark.django_db
def test_list_unread_first(farm):
    """GET /notifications/ returns unread notifications before read ones."""
    tenant, admin, _ = farm
    read_n = _make_notification(tenant, admin, message="Ya leída")
    read_n.read = True
    read_n.save()
    _make_notification(tenant, admin, message="Sin leer")

    resp = _client(admin).get(LIST_URL)
    assert resp.status_code == 200
    msgs = [n["message"] for n in resp.data["notifications"]]
    assert msgs.index("Sin leer") < msgs.index("Ya leída")


# ── Endpoint coverage: list, recent, mark-read, detail, enrich, log-csv ───────

READ_URL = "/api/v1/notifications/read/"
LOG_CSV_URL = "/api/v1/notifications/log-csv/"


def _detail_url(pk):
    return f"/api/v1/notifications/{pk}/"


@pytest.mark.django_db
class TestNotificationListEndpoints:
    def test_list_returns_unread_count_and_items(self, farm):
        tenant, admin, operator = farm
        _make_notification(tenant, admin, message="one")
        _make_notification(tenant, admin, message="two")

        resp = _client(admin).get(LIST_URL)

        assert resp.status_code == 200
        assert resp.data["count"] == 2
        assert len(resp.data["notifications"]) == 2

    def test_global_flag_lists_all_tenant_notifications(self, farm):
        tenant, admin, operator = farm
        _make_notification(tenant, admin, message="admin's")
        _make_notification(tenant, operator, message="operator's")

        resp = _client(admin).get(LIST_URL + "?global=true")

        assert resp.status_code == 200
        # global trae las de todo el tenant, no solo las del recipient.
        assert resp.data["count"] == 2

    def test_global_flag_ignored_for_operator(self, farm):
        tenant, admin, operator = farm
        _make_notification(tenant, admin, message="admin's")
        _make_notification(tenant, operator, message="operator's")

        resp = _client(operator).get(LIST_URL + "?global=true")

        # Un no-admin no ve el feed global: recibe solo las suyas, con 200.
        assert resp.status_code == 200
        messages = [n["message"] for n in resp.data["notifications"]]
        assert messages == ["operator's"]
        assert resp.data["count"] == 1

    def test_global_flag_ignored_for_readonly(self, farm):
        tenant, admin, operator = farm
        readonly = User.objects.create_user(
            email="ro@notif.com",
            password="pass1234",
            tenant=tenant,
            role=User.Role.READONLY,
        )
        _make_notification(tenant, admin, message="admin's")
        _make_notification(tenant, operator, message="operator's")

        resp = _client(readonly).get(LIST_URL + "?global=true")

        assert resp.status_code == 200
        assert resp.data["notifications"] == []
        assert resp.data["count"] == 0

    def test_global_flag_stays_within_tenant(self, farm):
        tenant, admin, operator = farm
        other_tenant = Tenant.objects.create(name="OtherGlobal")
        other_admin = User.objects.create_user(
            email="other-global@notif.com",
            password="pass1234",
            tenant=other_tenant,
            role=User.Role.ADMIN,
        )
        _make_notification(tenant, operator, message="mine")
        _make_notification(other_tenant, other_admin, message="theirs")

        resp = _client(admin).get(LIST_URL + "?global=true")

        messages = [n["message"] for n in resp.data["notifications"]]
        assert messages == ["mine"]

    def test_recent_caps_at_10(self, farm):
        tenant, admin, operator = farm
        for i in range(12):
            _make_notification(tenant, admin, message=f"n{i}")

        resp = _client(admin).get(RECENT_URL)

        assert resp.status_code == 200
        assert resp.data["count"] == 10

    def test_recent_unread_count_is_real_total(self, farm):
        tenant, admin, operator = farm
        for i in range(12):
            _make_notification(tenant, admin, message=f"n{i}")
        read = _make_notification(tenant, admin, message="read")
        read.read = True
        read.save(update_fields=["read"])
        # Las de otro usuario no cuentan.
        _make_notification(tenant, operator, message="operator's")

        resp = _client(admin).get(RECENT_URL)

        assert resp.status_code == 200
        assert len(resp.data["results"]) == 10
        assert resp.data["count"] == 10
        assert resp.data["unread_count"] == 12

    def test_recent_unread_count_zero_when_all_read(self, farm):
        tenant, admin, operator = farm
        n = _make_notification(tenant, admin, message="x")
        n.read = True
        n.save(update_fields=["read"])

        resp = _client(admin).get(RECENT_URL)

        assert resp.data["unread_count"] == 0
        assert resp.data["count"] == 1

    def test_list_requires_auth(self):
        assert APIClient().get(LIST_URL).status_code == 401


@pytest.mark.django_db
class TestMarkRead:
    def test_mark_specific_ids(self, farm):
        tenant, admin, operator = farm
        a = _make_notification(tenant, admin, message="a")
        b = _make_notification(tenant, admin, message="b")

        resp = _client(admin).post(READ_URL, {"ids": [str(a.id)]}, format="json")

        assert resp.status_code == 200
        a.refresh_from_db()
        b.refresh_from_db()
        assert a.read is True
        assert b.read is False

    def test_mark_all_when_no_ids(self, farm):
        tenant, admin, operator = farm
        a = _make_notification(tenant, admin, message="a")
        b = _make_notification(tenant, admin, message="b")

        resp = _client(admin).post(READ_URL, {}, format="json")

        assert resp.status_code == 200
        a.refresh_from_db()
        b.refresh_from_db()
        assert a.read and b.read


@pytest.mark.django_db
class TestNotificationDetail:
    def test_get_marks_nothing_but_returns_metadata(self, farm):
        tenant, admin, operator = farm
        n = _make_notification(tenant, admin, message="detail")

        resp = _client(admin).get(_detail_url(n.id))

        assert resp.status_code == 200
        assert "metadata" in resp.data

    def test_patch_marks_read(self, farm):
        tenant, admin, operator = farm
        n = _make_notification(tenant, admin, message="x")

        resp = _client(admin).patch(f"/api/v1/notifications/{n.id}/mark-read/")

        assert resp.status_code == 200
        n.refresh_from_db()
        assert n.read is True

    def test_delete(self, farm):
        tenant, admin, operator = farm
        n = _make_notification(tenant, admin, message="x")

        resp = _client(admin).delete(_detail_url(n.id))

        assert resp.status_code == 204
        assert not Notification.objects.filter(pk=n.id).exists()

    def test_detail_404_for_other_users_notification(self, farm):
        tenant, admin, operator = farm
        n = _make_notification(tenant, operator, message="operator's")

        resp = _client(admin).get(_detail_url(n.id))

        assert resp.status_code == 404

    def test_enrich_metadata_fills_from_live_animal(self, farm):
        tenant, admin, operator = farm
        animal = Animal.objects.create(
            tenant=tenant,
            code="A1",
            name="Lola",
            type="bovino",
            breed="Angus",
            birth_date=date(2020, 1, 1),
            weight_kg=Decimal("400"),
            location="Potrero",
            purchase_price=Decimal("1000"),
        )
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="animal",
            metadata={"model": "animal", "id": str(animal.id)},
        )

        resp = _client(admin).get(_detail_url(n.id))

        assert resp.status_code == 200
        assert resp.data["metadata"]["nombre"] == "Lola"
        assert resp.data["metadata"]["codigo"] == "A1"


@pytest.mark.django_db
class TestLogCsvActivity:
    def test_logs_export_activity(self, farm):
        tenant, admin, operator = farm

        resp = _client(operator).post(
            LOG_CSV_URL,
            {"action": "exportacion", "module": "insumos", "row_count": 5},
            format="json",
        )

        assert resp.status_code == 201
        # notify_admins crea una notificación para el admin.
        assert Notification.objects.filter(tenant=tenant, recipient=admin).exists()

    @pytest.mark.parametrize("module", ["cultivos", "salud"])
    def test_accepts_cultivos_and_salud(self, farm, module):
        tenant, admin, operator = farm

        resp = _client(operator).post(
            LOG_CSV_URL,
            {"action": "exportacion", "module": module, "row_count": 3},
            format="json",
        )

        assert resp.status_code == 201
        n = Notification.objects.get(tenant=tenant, recipient=admin)
        assert n.type == Notification.Type.CSV_EXPORT_COMPLETADO
        assert n.metadata["module"] == module

    def test_invalid_action_returns_400(self, farm):
        tenant, admin, operator = farm
        resp = _client(operator).post(
            LOG_CSV_URL,
            {"action": "nope", "module": "insumos", "row_count": 1},
            format="json",
        )
        assert resp.status_code == 400

    def test_invalid_module_returns_400(self, farm):
        tenant, admin, operator = farm
        resp = _client(operator).post(
            LOG_CSV_URL,
            {"action": "exportacion", "module": "nope", "row_count": 1},
            format="json",
        )
        assert resp.status_code == 400

    def test_negative_row_count_returns_400(self, farm):
        tenant, admin, operator = farm
        resp = _client(operator).post(
            LOG_CSV_URL,
            {"action": "exportacion", "module": "insumos", "row_count": -1},
            format="json",
        )
        assert resp.status_code == 400


@pytest.mark.django_db
class TestEnrichMetadataModels:
    def test_enrich_supply(self, farm):
        tenant, admin, operator = farm
        supply = Supply.objects.create(
            tenant=tenant,
            name="Maíz",
            category="alimento",
            quantity=Decimal("50"),
            min_quantity=Decimal("10"),
            unit="kg",
        )
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.STOCK_CRITICO,
            message="s",
            metadata={"model": "supply", "id": str(supply.id)},
        )
        resp = _client(admin).get(_detail_url(n.id))
        assert resp.data["metadata"]["nombre"] == "Maíz"

    def test_enrich_missing_object_falls_back_to_metadata(self, farm):
        import uuid

        tenant, admin, operator = farm
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="gone",
            metadata={"model": "animal", "id": str(uuid.uuid4())},
        )
        resp = _client(admin).get(_detail_url(n.id))
        # Objeto borrado: devuelve la metadata escasa sin romper.
        assert resp.status_code == 200
        assert resp.data["metadata"]["model"] == "animal"

    def test_enrich_missing_object_is_not_logged_as_an_error(self, farm, caplog):
        import uuid

        tenant, admin, operator = farm
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="gone",
            metadata={"model": "animal", "id": str(uuid.uuid4())},
        )
        with caplog.at_level("ERROR", logger="notifications.views"):
            resp = _client(admin).get(_detail_url(n.id))

        assert resp.status_code == 200
        assert caplog.records == []

    def test_enrich_malformed_id_falls_back_without_an_error(self, farm, caplog):
        tenant, admin, operator = farm
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="old",
            metadata={"model": "animal", "id": "no-es-un-uuid"},
        )
        with caplog.at_level("ERROR", logger="notifications.views"):
            resp = _client(admin).get(_detail_url(n.id))

        assert resp.status_code == 200
        assert resp.data["metadata"]["model"] == "animal"
        assert caplog.records == []

    def test_enrich_unexpected_error_is_logged_and_still_answers(self, farm, caplog, monkeypatch):
        from animals.models import Animal

        tenant, admin, operator = farm
        animal = Animal.objects.create(
            tenant=tenant,
            name="Lola",
            code="BOV-900",
            type="bovino",
            breed="Brahman",
            weight_kg=400,
            birth_date="2023-01-01",
            purchase_price=0,
        )
        n = Notification.objects.create(
            tenant=tenant,
            recipient=admin,
            type=Notification.Type.ANIMAL_CREATED,
            message="x",
            metadata={"model": "animal", "id": str(animal.id)},
        )

        def boom(*args, **kwargs):
            raise RuntimeError("fallo inesperado")

        monkeypatch.setattr(Animal.objects, "get", boom)
        with caplog.at_level("ERROR", logger="notifications.views"):
            resp = _client(admin).get(_detail_url(n.id))

        # Antes se tragaba con `except Exception: pass`: ni rastro en el log.
        assert resp.status_code == 200
        assert resp.data["metadata"]["model"] == "animal"
        assert len(caplog.records) == 1
        assert caplog.records[0].exc_info is not None
        assert str(n.id) in caplog.records[0].getMessage()
