"""Las notificaciones respetan el alcance por sede (`UserFacilityPermission`).

Un operario acotado a la sede A no ve en ningún listado los registros de la sede
B, pero recibía su actividad y sus alertas (en la app y por WhatsApp): quien
registraba el evento se lo enviaba a todos los admin y operarios del tenant.
Ahora un evento de un registro con sede solo llega a quien puede ver esa sede; lo
que no es de un registro con sede (usuarios, proveedores, accesos, importaciones,
facturación) llega a los de siempre.
"""

import uuid
from datetime import date, timedelta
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
from facilities.models import Facility, UserFacilityPermission
from finance.models import LossRecord, Purchase, Supplier
from health.models import DosisVacunacion, VaccineRecord, Vacuna
from inventory.models import Supply
from notifications import activity, services, signals, tasks
from notifications.middleware import set_current_user
from notifications.models import TENANT_WIDE, Notification, NotificationPreference, notify_admins
from production.models import ProductionBatch

T = Notification.Type
WA = {
    "WHATSAPP_ENABLED": True,
    "WHATSAPP_ACCESS_TOKEN": "tok-secret-123",
    "WHATSAPP_PHONE_NUMBER_ID": "555",
    "WHATSAPP_API_VERSION": "v21.0",
}


def _client(user):
    token = CustomTokenObtainPairSerializer.get_token(user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token.access_token}")
    return client


def _user(tenant, email, role, **extra):
    return User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=role, **extra
    )


@pytest.fixture
def world(db):
    """Un tenant con dos sedes, dos admin y dos operarios: uno acotado a la sede A
    y otro sin ninguna restricción."""
    tenant = Tenant.objects.create(name="Finca Dos Sedes", plan="enterprise")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    boss = _user(tenant, "boss@dos.com", User.Role.ADMIN, full_name="Ana Admin")
    owner = _user(tenant, "owner@dos.com", User.Role.ADMIN)
    free = _user(tenant, "free@dos.com", User.Role.OPERATOR)
    scoped = _user(tenant, "scoped@dos.com", User.Role.OPERATOR)
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    return {
        "tenant": tenant,
        "a": a,
        "b": b,
        "boss": boss,
        "owner": owner,
        "free": free,
        "scoped": scoped,
    }


@pytest.fixture
def as_boss(world):
    """Los cambios hechos por ORM dentro del test tienen como autor al admin."""
    set_current_user(world["boss"])
    yield world["boss"]
    set_current_user(None)


def _notes(user, ntype=None):
    qs = Notification.objects.filter(recipient=user).order_by("created_at")
    return list(qs.filter(type=ntype) if ntype else qs)


def _animal(tenant, code, facility, **extra):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("500.00"),
        location="establo",
        purchase_price=Decimal("1000.00"),
        facility=facility,
        **extra,
    )


def _supply(tenant, code, facility, quantity="10", **extra):
    return Supply.objects.create(
        tenant=tenant,
        code=code,
        name=f"Insumo {code}",
        category="alimento",
        quantity=Decimal(quantity),
        min_quantity=Decimal("5"),
        unit="kg",
        facility=facility,
        **extra,
    )


def _animal_payload(code, facility):
    return {
        "code": code,
        "name": f"Animal {code}",
        "type": "bovino",
        "breed": "Holstein",
        "birth_date": "2021-03-10",
        "weight_kg": "450.00",
        "health_status": "sano",
        "location": "Establo",
        "purchase_price": "1500000.00",
        "facility": str(facility.pk) if facility is not None else None,
    }


# ── Un evento suelto ────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestSingleEvent:
    def test_scoped_operator_misses_the_other_facility_and_gets_their_own(self, world):
        client = _client(world["boss"])
        for code, facility in (("EN-B", world["b"]), ("EN-A", world["a"])):
            resp = client.post("/api/v1/animals/", _animal_payload(code, facility), format="json")
            assert resp.status_code == 201

        got = _notes(world["scoped"])
        assert [n.type for n in got] == [T.ANIMAL_CREATED]
        assert "EN-A" in got[0].message
        assert got[0].read is False

    def test_scoped_operator_as_author_keeps_their_copy(self, world):
        resp = _client(world["scoped"]).post(
            "/api/v1/animals/", _animal_payload("OP-A", world["a"]), format="json"
        )
        assert resp.status_code == 201

        (own,) = _notes(world["scoped"])
        assert own.read is False
        for name in ("boss", "owner", "free"):
            assert len(_notes(world[name], T.ANIMAL_CREATED)) == 1, name

    def test_unrestricted_operator_and_admins_get_both(self, world, as_boss):
        _animal(world["tenant"], "AN-A", world["a"])
        _animal(world["tenant"], "AN-B", world["b"])

        for name in ("boss", "owner", "free"):
            messages = " ".join(n.message for n in _notes(world[name], T.ANIMAL_CREATED))
            assert "AN-A" in messages and "AN-B" in messages, name
        # Todas las copias nacen sin leer, también la del autor, hasta que se abren.
        assert not any(n.read for n in _notes(world["boss"]))
        assert not any(n.read for n in _notes(world["owner"]))

    def test_record_without_facility_skips_the_scoped_operator(self, world, as_boss):
        _animal(world["tenant"], "AN-0", None)

        assert _notes(world["scoped"]) == []
        for name in ("boss", "owner", "free"):
            assert len(_notes(world[name], T.ANIMAL_CREATED)) == 1, name

    def test_update_delete_and_sick_alert_follow_the_facility(self, world, as_boss):
        theirs = _animal(world["tenant"], "AN-B", world["b"])
        theirs.health_status = Animal.HealthStatus.ENFERMO
        theirs.save()
        theirs.soft_delete()
        assert _notes(world["scoped"]) == []
        assert {n.type for n in _notes(world["free"])} == {
            T.ANIMAL_CREATED,
            T.ANIMAL_ENFERMO,
            T.ANIMAL_UPDATED,
            T.ANIMAL_DELETED,
        }

        mine = _animal(world["tenant"], "AN-A", world["a"])
        mine.health_status = Animal.HealthStatus.ENFERMO
        mine.save()
        assert T.ANIMAL_ENFERMO in {n.type for n in _notes(world["scoped"])}

    def test_low_stock_alert_follows_the_supply_facility(self, world, as_boss):
        for code, facility in (("IN-B", world["b"]), ("IN-A", world["a"])):
            supply = _supply(world["tenant"], code, facility)
            supply.quantity = Decimal("1")
            supply.save()

        got = _notes(world["scoped"], T.STOCK_LOW)
        assert len(got) == 1 and "IN-A" in got[0].message
        assert len(_notes(world["free"], T.STOCK_LOW)) == 2

    def test_vaccine_record_follows_its_animal_facility(self, world, as_boss):
        tenant = world["tenant"]
        animals = {
            "A": _animal(tenant, "AN-A", world["a"]),
            "B": _animal(tenant, "AN-B", world["b"]),
            "0": _animal(tenant, "AN-0", None),
        }
        Notification.objects.all().delete()
        for tag, animal in animals.items():
            VaccineRecord.objects.create(
                tenant=tenant,
                animal=animal,
                vaccine_name=f"Vacuna {tag}",
                applied_at=timezone.now(),
                expires_at=timezone.localdate() + timedelta(days=60),
                treatment_cost=Decimal("10.00"),
            )

        got = _notes(world["scoped"])
        assert [n.type for n in got] == [T.VACCINE_CREATED]
        assert "Vacuna A" in got[0].message
        assert len(_notes(world["free"], T.VACCINE_CREATED)) == 3
        assert len(_notes(world["owner"], T.VACCINE_CREATED)) == 3

    def test_facility_event_is_scoped_to_that_facility(self, world, as_boss):
        world["b"].name = "Sede B renombrada"
        world["b"].save()
        assert _notes(world["scoped"]) == []
        assert len(_notes(world["free"], T.FACILITY_UPDATED)) == 1

        world["a"].name = "Sede A renombrada"
        world["a"].save()
        assert [n.type for n in _notes(world["scoped"])] == [T.FACILITY_UPDATED]

    def test_purchases_and_losses_follow_their_facility(self, world, as_boss):
        tenant = world["tenant"]
        supplier = Supplier.objects.create(tenant=tenant, name="Agro S.A.")
        Notification.objects.all().delete()
        for tag in ("a", "b"):
            Purchase.objects.create(
                tenant=tenant,
                supplier=supplier,
                date=date.today(),
                invoice_number=f"F-{tag}",
                total_amount=Decimal("100.00"),
                facility=world[tag],
            )
            LossRecord.objects.create(
                tenant=tenant,
                cause="clima",
                estimated_value=Decimal("50.00"),
                occurred_at=date.today(),
                facility=world[tag],
            )

        assert sorted(n.type for n in _notes(world["scoped"])) == [
            T.LOSS_CREATED,
            T.PURCHASE_CREATED,
        ]
        assert len(_notes(world["free"])) == 4

    def test_over_budget_alert_uses_the_batch_facility(self, world):
        for tag in ("a", "b"):
            ProductionBatch.objects.create(
                tenant=world["tenant"],
                batch_code=f"LT-{tag}",
                date=date(2026, 7, 5),
                product_type="leche",
                quantity=Decimal("1"),
                unit="L",
                sale_price=Decimal("100"),
                supplies_used=[{"name": "x", "quantity": 1, "unit": "u", "unit_cost": 5000}],
                facility=world[tag],
            )

        got = _notes(world["scoped"], T.LOTE_SOBRECOSTO)
        assert len(got) == 1 and "LT-a" in got[0].message
        assert len(_notes(world["free"], T.LOTE_SOBRECOSTO)) == 2
        assert len(_notes(world["boss"], T.LOTE_SOBRECOSTO)) == 2


# ── La regla de destinatarios ───────────────────────────────────────────────────


@pytest.mark.django_db
class TestRecipientRule:
    def _recipients(self, world, facility_id):
        return {u.email for u in services.event_recipients(world["tenant"], facility_id)}

    def test_who_receives_each_scope(self, world):
        everyone = {"boss@dos.com", "owner@dos.com", "free@dos.com", "scoped@dos.com"}
        unrestricted = everyone - {"scoped@dos.com"}
        assert self._recipients(world, TENANT_WIDE) == everyone
        assert self._recipients(world, world["a"].pk) == everyone
        assert self._recipients(world, world["b"].pk) == unrestricted
        assert self._recipients(world, None) == unrestricted

    def test_restricted_user_left_with_no_facility_receives_nothing_scoped(
        self, world, monkeypatch
    ):
        """`permitted_facility_ids` puede devolver un conjunto vacío (usuario
        acotado al que no le queda ninguna sede): no es "sin restricción"."""
        real = services.permitted_facility_ids
        monkeypatch.setattr(
            services,
            "permitted_facility_ids",
            lambda user: set() if user.pk == world["scoped"].pk else real(user),
        )
        unrestricted = {"boss@dos.com", "owner@dos.com", "free@dos.com"}
        assert self._recipients(world, world["a"].pk) == unrestricted
        assert self._recipients(world, None) == unrestricted
        assert "scoped@dos.com" in self._recipients(world, TENANT_WIDE)

    def test_admin_with_a_permission_row_is_never_restricted(self, world):
        UserFacilityPermission.objects.create(
            tenant=world["tenant"], user=world["owner"], facility=world["a"]
        )
        assert "owner@dos.com" in self._recipients(world, world["b"].pk)

    def test_actor_keeps_their_own_copy(self, world):
        scoped = world["scoped"]
        notify_admins(world["tenant"], scoped, T.ANIMAL_CREATED, "msg", facility_id=world["b"].pk)
        (own,) = _notes(scoped)
        assert own.read is False
        notify_admins(
            world["tenant"],
            scoped,
            T.ANIMAL_CREATED,
            "msg",
            include_actor=False,
            facility_id=world["a"].pk,
        )
        assert len(_notes(scoped)) == 1

    def test_the_scope_is_mandatory(self, world):
        """Quien registra un evento tiene que decir de qué sede es, o que no es de
        ninguna: no hay valor por defecto que lo mande a todo el tenant."""
        with pytest.raises(TypeError):
            notify_admins(world["tenant"], None, T.ANIMAL_CREATED, "msg")
        with pytest.raises(TypeError):
            activity.emit(
                world["tenant"], None, "animal", "created", "animales", T.ANIMAL_CREATED, "x"
            )
        assert Notification.objects.count() == 0

    def test_every_model_with_a_facility_column_is_scoped_by_it(self):
        # A health event's `facility` records where the animal was that day, not
        # its scope: the list and its notices follow the animal's facility.
        historical = {"vaccine_record"}
        for spec in signals.SPECS:
            has_column = any(f.name == "facility" for f in spec.model._meta.get_fields())
            if has_column and spec.key not in historical:
                assert spec.facility is signals._own_facility, spec.key


# ── Resúmenes de un lote (`activity_batch`) ─────────────────────────────────────


@pytest.mark.django_db
class TestBatchedSummary:
    def _push(self, world, records):
        resp = _client(world["boss"]).post("/api/v1/sync/", {"animals": records}, format="json")
        assert resp.status_code == 200
        assert len(resp.json()["accepted"]) == len(records)

    def _record(self, code, facility):
        return {"id": str(uuid.uuid4()), "version": 1, **_animal_payload(code, facility)}

    def test_sync_push_summary_does_not_leak_the_other_facility(self, world):
        self._push(
            world,
            [
                self._record("SA1", world["a"]),
                self._record("SB1", world["b"]),
                self._record("SA2", world["a"]),
                self._record("SB2", world["b"]),
            ],
        )

        (mine,) = _notes(world["scoped"])
        assert mine.type == T.ANIMAL_CREATED
        assert mine.metadata["cantidad"] == 2
        assert sorted(mine.metadata["items"]) == ["Animal SA1 (SA1)", "Animal SA2 (SA2)"]
        assert "SB1" not in mine.message and "SB2" not in mine.message
        assert "2 animales" in mine.message

        # Quien ve todo recibe un resumen por sede, no uno con las dos mezcladas.
        for name in ("boss", "owner", "free"):
            summaries = _notes(world[name], T.ANIMAL_CREATED)
            assert sorted(n.metadata["cantidad"] for n in summaries) == [2, 2], name
            assert all(n.metadata["agrupado"] for n in summaries)

    def test_sync_push_with_one_record_per_facility(self, world):
        self._push(world, [self._record("SA1", world["a"]), self._record("SB1", world["b"])])

        (mine,) = _notes(world["scoped"])
        assert "SA1" in mine.message
        assert len(_notes(world["free"], T.ANIMAL_CREATED)) == 2

    def test_batch_groups_by_facility_and_keeps_unassigned_apart(self, world, as_boss):
        tenant = world["tenant"]
        with activity.activity_batch():
            for code, facility in (
                ("A1", world["a"]),
                ("A2", world["a"]),
                ("B1", world["b"]),
                ("B2", world["b"]),
                ("N1", None),
                ("N2", None),
            ):
                _animal(tenant, code, facility)

        (mine,) = _notes(world["scoped"])
        assert sorted(mine.metadata["items"]) == ["Animal A1 (A1)", "Animal A2 (A2)"]
        assert len(_notes(world["free"])) == 3
        assert len(_notes(world["boss"])) == 3

    def test_import_summary_stays_tenant_wide_and_names_no_record(self, world):
        records = [_animal_payload(f"IM{i}", world["b"]) for i in range(3)]
        resp = _client(world["boss"]).post(
            "/api/v1/animals/import/", {"records": records}, format="json"
        )
        assert resp.status_code == 201

        for name in ("boss", "owner", "free", "scoped"):
            (summary,) = _notes(world[name])
            assert summary.type == T.CSV_IMPORT_REQUEST, name
            assert summary.metadata["created"] == 3
            assert "IM0" not in summary.message


# ── Tareas diarias ──────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestDailyJobs:
    def test_critical_stock_follows_the_supply_facility(self, world):
        tenant = world["tenant"]
        _supply(tenant, "IN-A", world["a"], quantity="1")
        _supply(tenant, "IN-B", world["b"], quantity="1")
        _supply(tenant, "IN-0", None, quantity="1")

        services._notificar_stock_critico()

        (mine,) = _notes(world["scoped"])
        assert mine.type == T.STOCK_CRITICO and "IN-A" in mine.message
        for name in ("boss", "owner", "free"):
            assert len(_notes(world[name], T.STOCK_CRITICO)) == 3, name

    def test_critical_stock_ignores_soft_deleted_supplies(self, world):
        _supply(world["tenant"], "IN-A", world["a"], quantity="1", deleted_at=timezone.now())

        services._notificar_stock_critico()

        assert Notification.objects.count() == 0

    @override_settings(**WA)
    def test_critical_stock_whatsapp_goes_only_to_who_sees_the_facility(
        self, world, django_capture_on_commit_callbacks
    ):
        for name in ("scoped", "free"):
            user = world[name]
            user.phone = "+57 3001234567"
            user.save(update_fields=["phone"])
            NotificationPreference.objects.create(
                tenant=world["tenant"],
                user=user,
                whatsapp_enabled=True,
                whatsapp_consent_phone="+573001234567",
            )
        _supply(world["tenant"], "IN-B", world["b"], quantity="1")

        with patch.object(tasks.send_whatsapp_notification, "delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                services._notificar_stock_critico()

        queued = {call.args[0] for call in delay.call_args_list}
        recipients = set(
            Notification.objects.filter(pk__in=queued).values_list("recipient__email", flat=True)
        )
        assert recipients == {"boss@dos.com", "owner@dos.com", "free@dos.com"}
        assert _notes(world["scoped"]) == []

    def test_legacy_dose_jobs_follow_the_animal_facility(self, world):
        tenant = world["tenant"]
        vacuna = Vacuna.objects.create(tenant=tenant, nombre="Aftosa")
        today = timezone.localdate()
        for tag in ("a", "b"):
            animal = _animal(tenant, f"AN-{tag}", world[tag])
            for when in (today + timedelta(days=1), today - timedelta(days=3)):
                DosisVacunacion.objects.create(
                    tenant=tenant,
                    animal=animal,
                    vacuna=vacuna,
                    fecha_programada=when,
                    estado=DosisVacunacion.Estado.PROGRAMADA,
                )

        services._notificar_dosis_proximas()
        services._notificar_vacunas_vencidas()

        got = _notes(world["scoped"])
        assert sorted(n.type for n in got) == [T.VACUNA_HOY, T.VACUNA_VENCIDA]
        assert all("AN-a" in n.message for n in got)
        assert len(_notes(world["free"])) == 4
        assert len(_notes(world["boss"])) == 4

    def test_legacy_dose_applied_follows_the_animal_facility(self, world, as_boss):
        tenant = world["tenant"]
        vacuna = Vacuna.objects.create(tenant=tenant, nombre="Aftosa")
        for tag in ("a", "b"):
            dosis = DosisVacunacion.objects.create(
                tenant=tenant,
                animal=_animal(tenant, f"AN-{tag}", world[tag]),
                vacuna=vacuna,
                fecha_programada=date(2026, 6, 1),
            )
            dosis.estado = DosisVacunacion.Estado.APLICADA
            dosis.save()

        got = _notes(world["scoped"], T.DOSIS_COMPLETADA)
        assert len(got) == 1 and "AN-a" in got[0].message
        assert len(_notes(world["free"], T.DOSIS_COMPLETADA)) == 2


# ── Lo que no es de una sede no cambia ──────────────────────────────────────────


@pytest.mark.django_db
class TestTenantLevelEventsUnchanged:
    def test_users_suppliers_and_access_reach_the_scoped_operator(self, world, as_boss):
        tenant = world["tenant"]
        Supplier.objects.create(tenant=tenant, name="Agro S.A.")
        _user(tenant, "nuevo@dos.com", User.Role.READONLY)
        UserFacilityPermission.objects.create(
            tenant=tenant, user=world["free"], facility=world["b"]
        )

        assert {n.type for n in _notes(world["scoped"])} == {
            T.SUPPLIER_CREATED,
            T.USER_CREATED,
            T.FACILITY_ACCESS_GRANTED,
        }

    def test_plan_change_without_actor_reaches_the_scoped_operator(self, world):
        tenant = world["tenant"]
        tenant.plan = "profesional"
        tenant.save()

        for name in ("boss", "owner", "free", "scoped"):
            assert [n.type for n in _notes(world[name])] == [T.PLAN_CHANGED], name

    def test_log_csv_reaches_the_scoped_operator(self, world):
        resp = _client(world["boss"]).post(
            "/api/v1/notifications/log-csv/",
            {"action": "importacion", "module": "insumos", "created": 4, "updated": 2},
            format="json",
        )
        assert resp.status_code == 201
        assert [n.type for n in _notes(world["scoped"])] == [T.CSV_IMPORT_REQUEST]
