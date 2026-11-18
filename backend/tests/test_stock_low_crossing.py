"""La alerta `stock_low` sale cuando un insumo CRUZA a stock bajo, no en cada guardado.

Antes se emitía en todo guardado de un insumo que estuviera bajo su mínimo:
cada edición, cada ajuste y cada consumo repetía el aviso en la app y, para
quien lo activó, por WhatsApp. Ahora sale una vez por cruce:

- estaba en su mínimo o por encima y un guardado lo deja debajo;
- el mínimo sube por encima del stock que ya tiene;
- nace ya bajo.

Mientras siga bajo, guardarlo es una edición normal (`supply_updated`); el
recordatorio periódico es la alerta diaria `stock_critico`, que no cambia. Cada
camino que mueve el stock se prueba aquí: REST, `adjust-stock`,
`decrease-stock`, movimientos, lotes, vacunas, el push de `/sync/` y el importe.
"""

import uuid
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.serializers import CustomTokenObtainPairSerializer
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility
from inventory.models import StockMovement, Supply
from notifications import tasks
from notifications.activity import activity_batch
from notifications.middleware import set_current_user
from notifications.models import Notification, NotificationPreference
from notifications.services import _notificar_stock_critico

pytestmark = pytest.mark.django_db

SUPPLIES_URL = "/api/v1/inventory/supplies/"
SUPPLIES_IMPORT_URL = f"{SUPPLIES_URL}import/"
MOVEMENTS_URL = "/api/v1/inventory/movements/"
BATCHES_URL = "/api/v1/production/batches/"
VACCINES_URL = "/api/v1/health/vaccines/"
SYNC_URL = "/api/v1/sync/"

T = Notification.Type
WA = {
    "WHATSAPP_ENABLED": True,
    "WHATSAPP_ACCESS_TOKEN": "tok-secret-123",
    "WHATSAPP_PHONE_NUMBER_ID": "555",
    "WHATSAPP_API_VERSION": "v21.0",
}


@pytest.fixture
def tenant():
    return Tenant.objects.create(name="Finca Cruce", plan=Tenant.Plan.SEMILLA)


@pytest.fixture
def site(tenant):
    return Facility.objects.create(tenant=tenant, name="Sede A")


@pytest.fixture
def admin(tenant):
    return User.objects.create_user(
        email="admin@cruce.co", password="pass1234", tenant=tenant, role=User.Role.ADMIN
    )


@pytest.fixture
def watcher(tenant):
    """Otro admin: recibe la copia sin leer de cada evento del primero."""
    return User.objects.create_user(
        email="dueno@cruce.co",
        password="pass1234",
        tenant=tenant,
        role=User.Role.ADMIN,
        phone="+57 3001234567",
    )


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _supply(tenant, site, quantity="30", minimum="25", **extra):
    defaults = dict(name="Sal", code="INS-001", category="alimento", unit="kg")
    defaults.update(extra)
    return Supply.objects.create(
        tenant=tenant,
        facility=site,
        quantity=Decimal(quantity),
        min_quantity=Decimal(minimum),
        **defaults,
    )


def _alerts(user):
    return list(Notification.objects.filter(recipient=user, type=T.STOCK_LOW).order_by("id"))


def _count(user, ntype):
    return Notification.objects.filter(recipient=user, type=ntype).count()


def _ok(resp, status=200):
    assert resp.status_code == status, resp.content
    return resp


def _adjust(user, supply, tipo, cantidad):
    return _ok(
        _client(user).post(
            f"{SUPPLIES_URL}{supply.pk}/adjust-stock/",
            {"tipo": tipo, "cantidad": cantidad},
            format="json",
        )
    )


def _decrease(user, supply, quantity):
    return _ok(
        _client(user).post(
            f"{SUPPLIES_URL}{supply.pk}/decrease-stock/",
            {"quantity": quantity, "reason": "ajuste_manual"},
            format="json",
        )
    )


def _patch(user, supply, **body):
    return _ok(_client(user).patch(f"{SUPPLIES_URL}{supply.pk}/", body, format="json"))


def _push(user, **models):
    return _ok(_client(user).post(SYNC_URL, models, format="json")).json()


def _line(supply, quantity):
    return {
        "name": supply.name,
        "quantity": quantity,
        "unit": supply.unit,
        "supply_id": str(supply.pk),
    }


def _batch_payload(site, lines, **overrides):
    payload = {
        "date": "2026-05-03",
        "product_type": "leche",
        "quantity": "100",
        "unit": "L",
        "facility": str(site.pk),
        "supplies_used": lines,
    }
    payload.update(overrides)
    return payload


def _animal(tenant, site):
    return Animal.objects.create(
        tenant=tenant,
        facility=site,
        code="BOV-001",
        name="Lola",
        type="bovino",
        breed="Holstein",
        birth_date=timezone.localdate() - timedelta(days=900),
        weight_kg=Decimal("400"),
        purchase_price=Decimal("0"),
        location="Potrero",
    )


def _vaccine_payload(animal, supply, quantity, **overrides):
    today = timezone.localdate()
    payload = {
        "animal": str(animal.pk),
        "vaccine_name": "Aftosa",
        "applied_at": str(today),
        "expires_at": str(today + timedelta(days=90)),
        "supply_used": str(supply.pk),
        "quantity_used": quantity,
    }
    payload.update(overrides)
    return payload


def _supply_record(supply, **fields):
    return {"id": str(supply.pk), "name": supply.name, "version": supply.version, **fields}


def _stock_adjustment(supply, base, quantity):
    supply.refresh_from_db()
    return _supply_record(
        supply, quantity=quantity, quantity_base=base, adjustment_id=str(uuid.uuid4())
    )


# ── La regla: solo al cruzar ────────────────────────────────────────────────────


class TestOnlyOnCrossing:
    def test_no_repeat_while_the_supply_stays_low(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        _decrease(admin, supply, "10")  # 30 -> 20, bajo el mínimo de 25
        assert len(_alerts(watcher)) == 1

        # Sigue bajo: ni otra salida, ni una edición, ni una entrada que no
        # alcanza el mínimo vuelven a avisar.
        _decrease(admin, supply, "5")
        _adjust(admin, supply, "salida", "1")
        _adjust(admin, supply, "entrada", "2")
        _patch(admin, supply, name="Sal mineralizada")

        assert len(_alerts(watcher)) == 1
        # Esos guardados quedan como ediciones normales en la actividad.
        assert _count(watcher, T.SUPPLY_UPDATED) == 4

    def test_alerts_again_after_recovering_and_falling_again(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        _decrease(admin, supply, "10")  # cruza: 20
        _adjust(admin, supply, "entrada", "30")  # se recupera: 50
        assert len(_alerts(watcher)) == 1
        _decrease(admin, supply, "30")  # vuelve a cruzar: 20

        alerts = _alerts(watcher)
        assert len(alerts) == 2
        assert all("INS-001" in a.message for a in alerts)

    def test_landing_exactly_on_the_minimum_is_not_low(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        _decrease(admin, supply, "5")  # 25 = mínimo

        assert _alerts(watcher) == []
        _decrease(admin, supply, "0.001")
        assert len(_alerts(watcher)) == 1

    def test_raising_the_minimum_above_the_stock_alerts_once(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, quantity="30", minimum="10")

        _patch(admin, supply, min_quantity="40")
        assert len(_alerts(watcher)) == 1
        # La alerta ocupa el lugar del "actualizó" de ese guardado.
        assert _count(watcher, T.SUPPLY_UPDATED) == 0

        # Subirlo más, con el insumo ya bajo, no repite.
        _patch(admin, supply, min_quantity="50")
        assert len(_alerts(watcher)) == 1
        assert _count(watcher, T.SUPPLY_UPDATED) == 1

    def test_lowering_the_minimum_recovers_it_without_an_alert(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, quantity="20", minimum="25")

        _patch(admin, supply, min_quantity="5")
        assert _alerts(watcher) == []

        _patch(admin, supply, min_quantity="25")
        assert len(_alerts(watcher)) == 1

    def test_created_already_low_alerts_and_keeps_its_created_entry(self, admin, watcher):
        resp = _client(admin).post(
            SUPPLIES_URL,
            {
                "name": "Melaza",
                "code": "INS-002",
                "category": "alimento",
                "quantity": "2",
                "min_quantity": "10",
                "unit": "kg",
                "supplier": "Solla",
                "last_purchase": str(timezone.localdate()),
            },
            format="json",
        )
        _ok(resp, 201)

        alerts = _alerts(watcher)
        assert len(alerts) == 1
        assert "Melaza (INS-002)" in alerts[0].message
        assert _count(watcher, T.SUPPLY_CREATED) == 1

    def test_created_above_its_minimum_stays_quiet(self, admin, watcher):
        resp = _client(admin).post(
            SUPPLIES_URL,
            {
                "name": "Melaza",
                "category": "alimento",
                "quantity": "10",
                "min_quantity": "10",
                "unit": "kg",
                "supplier": "Solla",
                "last_purchase": str(timezone.localdate()),
            },
            format="json",
        )
        _ok(resp, 201)

        assert _alerts(watcher) == []
        assert _count(watcher, T.SUPPLY_CREATED) == 1

    def test_the_alert_keeps_its_recipients_and_the_actor_copy(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        _decrease(admin, supply, "10")

        mine = Notification.objects.get(recipient=admin, type=T.STOCK_LOW)
        theirs = Notification.objects.get(recipient=watcher, type=T.STOCK_LOW)
        assert mine.read is False and theirs.read is False
        assert mine.event_id == theirs.event_id
        assert theirs.metadata["cambios"]["cantidad"] == {"antes": "30.000", "despues": "20.000"}

    def test_the_daily_reminder_still_fires_for_a_supply_that_stays_low(
        self, tenant, site, admin, watcher
    ):
        supply = _supply(tenant, site)
        _decrease(admin, supply, "10")

        _notificar_stock_critico()

        assert _count(watcher, T.STOCK_CRITICO) == 1
        assert len(_alerts(watcher)) == 1


# ── Cada camino que escribe el stock ────────────────────────────────────────────


class TestEveryWritePath:
    def test_adjust_stock(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        _adjust(admin, supply, "salida", "6")  # 24
        _adjust(admin, supply, "salida", "6")  # 18

        assert len(_alerts(watcher)) == 1

    def test_reversing_and_deleting_a_movement(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, quantity="20", minimum="25")
        entrada = _adjust(admin, supply, "entrada", "10").json()["movement"]  # 30
        assert _alerts(watcher) == []

        # Invertir la entrada devuelve el stock a 20: cruza.
        reverse = _client(admin).post(f"{MOVEMENTS_URL}{entrada['id']}/reverse/")
        _ok(reverse, 201)
        assert len(_alerts(watcher)) == 1

        # Borrar esa inversión (una salida) lo sube a 30; borrar la entrada
        # original lo deja otra vez en 20: segundo cruce.
        _ok(_client(admin).delete(f"{MOVEMENTS_URL}{reverse.json()['id']}/"), 204)
        assert len(_alerts(watcher)) == 1
        _ok(_client(admin).delete(f"{MOVEMENTS_URL}{entrada['id']}/"), 204)
        assert len(_alerts(watcher)) == 2

    def test_a_production_batch_that_consumes_the_supply(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site)

        first = _client(admin).post(
            BATCHES_URL, _batch_payload(site, [_line(supply, 10)]), format="json"
        )
        _ok(first, 201)
        assert len(_alerts(watcher)) == 1

        # Otro lote sobre el insumo ya bajo no repite, ni editar el primero.
        _ok(
            _client(admin).post(
                BATCHES_URL, _batch_payload(site, [_line(supply, 5)]), format="json"
            ),
            201,
        )
        _ok(
            _client(admin).patch(
                f"{BATCHES_URL}{first.json()['id']}/",
                {"supplies_used": [_line(supply, 12)]},
                format="json",
            )
        )
        supply.refresh_from_db()
        assert supply.quantity == Decimal("13")
        assert len(_alerts(watcher)) == 1

    def test_deleting_a_batch_gives_the_stock_back_and_the_next_one_alerts_again(
        self, tenant, site, admin, watcher
    ):
        supply = _supply(tenant, site)
        first = _client(admin).post(
            BATCHES_URL, _batch_payload(site, [_line(supply, 10)]), format="json"
        )
        _ok(first, 201)

        _ok(_client(admin).delete(f"{BATCHES_URL}{first.json()['id']}/"), 204)  # 30
        assert len(_alerts(watcher)) == 1
        _ok(
            _client(admin).post(
                BATCHES_URL, _batch_payload(site, [_line(supply, 10)]), format="json"
            ),
            201,
        )

        assert len(_alerts(watcher)) == 2

    def test_a_vaccine_that_discounts_the_supply(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, category="vacuna", unit="dosis")
        animal = _animal(tenant, site)

        for _ in range(2):
            resp = _client(admin).post(
                VACCINES_URL, _vaccine_payload(animal, supply, "6"), format="json"
            )
            _ok(resp, 201)

        supply.refresh_from_db()
        assert supply.quantity == Decimal("18")
        assert len(_alerts(watcher)) == 1

    def test_the_supplies_import_alerts_once_per_row_created_low(self, admin, watcher):
        row = {
            "category": "alimento",
            "unit": "kg",
            "supplier": "Solla",
            "last_purchase": str(timezone.localdate()),
        }
        resp = _client(admin).post(
            SUPPLIES_IMPORT_URL,
            {
                "records": [
                    {**row, "name": "Sal", "code": "INS-010", "quantity": "2", "min_quantity": "5"},
                    {
                        **row,
                        "name": "Maíz",
                        "code": "INS-011",
                        "quantity": "9",
                        "min_quantity": "5",
                    },
                ]
            },
            format="json",
        )
        _ok(resp, 201)
        assert resp.json()["created"] == 2

        alerts = _alerts(watcher)
        assert len(alerts) == 1
        assert "Sal (INS-010)" in alerts[0].message
        assert _count(watcher, T.SUPPLY_CREATED) == 2


# ── El push de /sync/, que resume su actividad en un lote ───────────────────────


class TestSyncPush:
    def test_an_offline_stock_adjustment_alerts_on_crossing_only(
        self, tenant, site, admin, watcher
    ):
        supply = _supply(tenant, site)

        data = _push(admin, supplies=[_stock_adjustment(supply, "30", "20")])
        assert data["accepted"] == [str(supply.pk)]
        assert len(_alerts(watcher)) == 1

        data = _push(admin, supplies=[_stock_adjustment(supply, "20", "15")])
        assert data["accepted"] == [str(supply.pk)]
        supply.refresh_from_db()
        assert supply.quantity == Decimal("15")
        assert len(_alerts(watcher)) == 1

    def test_a_record_pushed_again_while_low_does_not_repeat(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, quantity="20", minimum="25")

        for _ in range(2):
            supply.refresh_from_db()
            _push(admin, supplies=[_supply_record(supply, nota="revisado")])

        assert _alerts(watcher) == []

    def test_each_supply_that_crosses_gets_its_own_alert_not_a_summary(
        self, tenant, site, admin, watcher
    ):
        sal = _supply(tenant, site)
        maiz = _supply(tenant, site, name="Maíz", code="INS-002")
        quiet = _supply(tenant, site, name="Heno", code="INS-003", quantity="90")

        data = _push(
            admin,
            supplies=[
                _stock_adjustment(sal, "30", "20"),
                _stock_adjustment(maiz, "30", "24"),
                _stock_adjustment(quiet, "90", "80"),
            ],
        )
        assert len(data["accepted"]) == 3

        alerts = _alerts(watcher)
        assert sorted(a.titulo for a in alerts) == ["Stock bajo: Maíz", "Stock bajo: Sal"]
        assert all(not a.metadata.get("agrupado") for a in alerts)
        # La actividad rutinaria del mismo push sí se resume, sin tipo de alerta.
        summary = Notification.objects.get(recipient=watcher, type=T.SUPPLY_UPDATED)
        assert summary.metadata["agrupado"] is True and summary.metadata["cantidad"] == 4

    def test_a_batch_and_a_vaccine_created_offline(self, tenant, site, admin, watcher):
        feed = _supply(tenant, site)
        doses = _supply(
            tenant, site, name="Aftosa", code="INS-002", category="vacuna", unit="dosis"
        )
        animal = _animal(tenant, site)

        data = _push(
            admin,
            production_batches=[
                {"id": str(uuid.uuid4()), **_batch_payload(site, [_line(feed, 10)])},
                {"id": str(uuid.uuid4()), **_batch_payload(site, [_line(feed, 5)])},
            ],
            vaccine_records=[
                {"id": str(uuid.uuid4()), **_vaccine_payload(animal, doses, "6")},
                {"id": str(uuid.uuid4()), **_vaccine_payload(animal, doses, "6")},
            ],
        )
        assert len(data["accepted"]) == 4, data

        assert sorted(a.titulo for a in _alerts(watcher)) == [
            "Stock bajo: Aftosa",
            "Stock bajo: Sal",
        ]

    def test_supplies_created_offline_already_low(self, site, admin, watcher):
        row = {
            "category": "alimento",
            "unit": "kg",
            "supplier": "Solla",
            "last_purchase": str(timezone.localdate()),
            "unit_cost": "0",
            "facility": str(site.pk),
        }
        data = _push(
            admin,
            supplies=[
                {
                    **row,
                    "id": str(uuid.uuid4()),
                    "name": "Sal",
                    "quantity": "2",
                    "min_quantity": "5",
                },
                {
                    **row,
                    "id": str(uuid.uuid4()),
                    "name": "Maíz",
                    "quantity": "1",
                    "min_quantity": "5",
                },
                {
                    **row,
                    "id": str(uuid.uuid4()),
                    "name": "Heno",
                    "quantity": "9",
                    "min_quantity": "5",
                },
            ],
        )
        assert len(data["accepted"]) == 3, data

        assert sorted(a.titulo for a in _alerts(watcher)) == ["Stock bajo: Maíz", "Stock bajo: Sal"]
        created = Notification.objects.get(recipient=watcher, type=T.SUPPLY_CREATED)
        assert created.metadata["cantidad"] == 3

    def test_a_rejected_record_leaves_no_alert(self, tenant, site, admin, watcher):
        supply = _supply(tenant, site, quantity="30", minimum="10")

        # El mínimo sube por encima del stock (cruzaría), pero el ajuste que
        # viaja en el mismo registro es inválido: el savepoint lo deshace todo.
        data = _push(admin, supplies=[_supply_record(supply, min_quantity="40", quantity="-5")])

        assert [r["id"] for r in data["rejected"]] == [str(supply.pk)]
        supply.refresh_from_db()
        assert supply.min_quantity == Decimal("10")
        assert _alerts(watcher) == []
        assert not StockMovement.objects.filter(supply=supply).exists()


# ── Un importe que resume su actividad (`activity_batch(import_module=...)`) ─────


class TestImportBatch:
    def test_the_summary_counts_each_row_once_and_the_alerts_still_go_out(
        self, tenant, site, admin, watcher
    ):
        set_current_user(admin)
        try:
            with activity_batch(import_module="insumos"):
                _supply(tenant, site, quantity="2", minimum="5")  # nace bajo
                maiz = _supply(tenant, site, name="Maíz", code="INS-002", quantity="9", minimum="5")
                maiz.quantity = Decimal("1")  # cruza dentro del mismo importe
                maiz.save()
        finally:
            set_current_user(None)

        summary = Notification.objects.get(recipient=watcher, type=T.CSV_IMPORT_REQUEST)
        # La alerta no es una fila creada ni actualizada del importe.
        assert (summary.metadata["created"], summary.metadata["updated"]) == (2, 0)
        assert sorted(a.titulo for a in _alerts(watcher)) == [
            "Stock bajo: Maíz",
            "Stock bajo: Sal",
        ]
        assert _count(watcher, T.SUPPLY_CREATED) == 0

    def test_an_import_that_fails_leaves_no_alert(self, tenant, site, admin, watcher):
        set_current_user(admin)
        try:
            with pytest.raises(RuntimeError), activity_batch(import_module="insumos"):
                _supply(tenant, site, quantity="2", minimum="5")
                raise RuntimeError("el importe se deshace")
        finally:
            set_current_user(None)

        assert not Notification.objects.filter(recipient=watcher).exists()


# ── WhatsApp ────────────────────────────────────────────────────────────────────


@override_settings(**WA)
def test_whatsapp_goes_out_once_per_crossing(
    tenant, site, admin, watcher, django_capture_on_commit_callbacks
):
    NotificationPreference.objects.create(
        tenant=tenant,
        user=watcher,
        whatsapp_enabled=True,
        whatsapp_categories=["stock"],
        whatsapp_consent_phone="+573001234567",
    )
    supply = _supply(tenant, site)

    with patch.object(tasks.send_whatsapp_notification, "delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            _decrease(admin, supply, "10")  # cruza
            _decrease(admin, supply, "5")  # sigue bajo
            _patch(admin, supply, name="Sal mineralizada")  # sigue bajo

    # Una tarea por copia de la única alerta (la del autor y la del otro admin).
    queued = [call.args[0] for call in delay.call_args_list]
    assert len(queued) == 2
    assert set(queued) == {str(n.pk) for n in Notification.objects.filter(type=T.STOCK_LOW)}

    def _sent(pk):
        return tasks.send_whatsapp_notification.run(pk)

    with patch("notifications.whatsapp.requests.post") as post:
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"messages": [{"id": "wamid.1"}]}
        results = sorted(_sent(pk) for pk in queued)

    # La copia del autor nace leída y no sale: un solo mensaje, al otro admin.
    assert results == ["sent", "skipped"]
    assert post.call_count == 1
