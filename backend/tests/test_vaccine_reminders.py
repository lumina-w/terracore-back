"""Avisos programados de próxima dosis sobre `VaccineRecord`.

- `_notificar_dosis_proximas` (22:00, `vacuna_hoy`): la próxima dosis
  (`expires_at`) cae mañana y no está aplicada. Un aviso por registro y por fecha.
- `_notificar_vacunas_vencidas` (00:01, `vacuna_vencida`): la próxima dosis ya
  pasó y no está aplicada. Un aviso por registro y por día, todos los días,
  mientras siga así (política en `_vencidas_ya_avisadas`).
- Ninguno avisa de un registro borrado, de un animal borrado ni de un animal que
  ya salió del hato, y los destinatarios siguen la sede del animal.
"""

from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.db.models import F
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from animals.models import Animal
from core.models import Tenant
from facilities.models import Facility, UserFacilityPermission
from health.models import VaccineRecord
from notifications import services, tasks
from notifications.models import Notification, NotificationPreference

pytestmark = pytest.mark.django_db

T = Notification.Type
WA = {
    "WHATSAPP_ENABLED": True,
    "WHATSAPP_ACCESS_TOKEN": "tok-secret-123",
    "WHATSAPP_PHONE_NUMBER_ID": "555",
    "WHATSAPP_API_VERSION": "v21.0",
}


def _user(tenant, email, role, **extra):
    return User.objects.create_user(
        email=email, password="pass1234", tenant=tenant, role=role, **extra
    )


@pytest.fixture
def farm():
    """Un tenant con dos sedes, un admin y un operario acotado a la sede A."""
    tenant = Tenant.objects.create(name="Finca Avisos")
    a = Facility.objects.create(tenant=tenant, name="Sede A")
    b = Facility.objects.create(tenant=tenant, name="Sede B")
    admin = _user(tenant, "admin@avisos.co", User.Role.ADMIN)
    scoped = _user(tenant, "scoped@avisos.co", User.Role.OPERATOR)
    UserFacilityPermission.objects.create(tenant=tenant, user=scoped, facility=a)
    return {"tenant": tenant, "a": a, "b": b, "admin": admin, "scoped": scoped}


def _animal(tenant, code, facility=None, **extra):
    return Animal.objects.create(
        tenant=tenant,
        code=code,
        name=f"Animal {code}",
        type="bovino",
        breed="Holstein",
        birth_date=date(2020, 1, 15),
        weight_kg=Decimal("450.00"),
        location="Potrero",
        purchase_price=Decimal("1000.00"),
        facility=facility,
        **extra,
    )


def _record(animal, next_dose, **extra):
    return VaccineRecord.objects.create(
        tenant=animal.tenant,
        animal=animal,
        vaccine_name=extra.pop("vaccine_name", "Aftosa"),
        applied_at=timezone.now() - timedelta(days=400),
        expires_at=next_dose,
        **extra,
    )


def _notes(user, ntype):
    return list(Notification.objects.filter(recipient=user, type=ntype).order_by("created_at"))


def _today():
    return timezone.localdate()


def _on(day):
    """Corre lo de dentro como si hoy fuera `day` (la fecha local del servidor)."""
    return patch("django.utils.timezone.localdate", return_value=day)


def _a_day_passes():
    """Los avisos que ya existen pasan a ser de ayer: la corrida siguiente es la
    de otro día."""
    Notification.objects.update(created_at=F("created_at") - timedelta(days=1))


# ── Vacuna mañana ─────────────────────────────────────────────────────────────


class TestTomorrow:
    def test_a_next_dose_due_tomorrow_is_announced(self, farm):
        animal = _animal(farm["tenant"], "AN-1", farm["a"])
        tomorrow = _today() + timedelta(days=1)
        record = _record(animal, tomorrow, code="VAC-007")

        services._notificar_dosis_proximas()

        note = Notification.objects.get(recipient=farm["admin"], type=T.VACUNA_HOY)
        assert note.referencia_id == record.id
        assert note.titulo == "Vacuna mañana: Aftosa"
        assert note.message == (
            f"Mañana ({tomorrow.strftime('%d/%m/%Y')}) toca la próxima dosis de Aftosa "
            "de Animal AN-1 (AN-1)."
        )
        assert "—" not in note.message + note.titulo
        assert note.metadata == {
            "model": "vaccine_record",
            "id": str(record.id),
            "vacuna": "Aftosa",
            "codigo": "VAC-007",
            "animal": "Animal AN-1",
            "animal_codigo": "AN-1",
            "fecha_vencimiento": str(tomorrow),
        }

    @pytest.mark.parametrize("days", [-1, 0, 2, 30])
    def test_any_other_day_is_not_tomorrow(self, farm, days):
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() + timedelta(days=days))

        services._notificar_dosis_proximas()

        assert _notes(farm["admin"], T.VACUNA_HOY) == []

    def test_an_applied_next_dose_is_not_announced(self, farm):
        animal = _animal(farm["tenant"], "AN-1", farm["a"])
        _record(animal, _today() + timedelta(days=1), next_dose_applied=True)

        services._notificar_dosis_proximas()

        assert _notes(farm["admin"], T.VACUNA_HOY) == []

    def test_running_twice_does_not_duplicate(self, farm):
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() + timedelta(days=1))

        services._notificar_dosis_proximas()
        services._notificar_dosis_proximas()

        assert len(_notes(farm["admin"], T.VACUNA_HOY)) == 1
        assert len(_notes(farm["scoped"], T.VACUNA_HOY)) == 1

    def test_a_rescheduled_next_dose_gets_its_own_reminder(self, farm):
        today = _today()
        record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), today + timedelta(days=1))
        services._notificar_dosis_proximas()

        # La usuaria la corre una semana; la víspera de la fecha nueva vuelve a avisar.
        record.expires_at = today + timedelta(days=8)
        record.save()
        services._notificar_dosis_proximas()
        assert len(_notes(farm["admin"], T.VACUNA_HOY)) == 1

        with _on(today + timedelta(days=7)):
            services._notificar_dosis_proximas()
            services._notificar_dosis_proximas()

        notes = _notes(farm["admin"], T.VACUNA_HOY)
        assert [n.metadata["fecha_vencimiento"] for n in notes] == [
            str(today + timedelta(days=1)),
            str(today + timedelta(days=8)),
        ]
        assert {n.referencia_id for n in notes} == {record.id}


# ── Vacuna vencida ────────────────────────────────────────────────────────────


class TestOverdue:
    def test_a_passed_next_dose_is_announced(self, farm):
        animal = _animal(farm["tenant"], "AN-1", farm["a"])
        yesterday = _today() - timedelta(days=1)
        record = _record(animal, yesterday)

        services._notificar_vacunas_vencidas()

        note = Notification.objects.get(recipient=farm["admin"], type=T.VACUNA_VENCIDA)
        assert note.referencia_id == record.id
        assert note.titulo == "Vacuna vencida: Aftosa"
        assert note.message == (
            "La próxima dosis de Aftosa de Animal AN-1 (AN-1) venció el "
            f"{yesterday.strftime('%d/%m/%Y')} y no está marcada como aplicada. "
            "Aplícala o márcala como aplicada en Salud Animal."
        )
        assert "—" not in note.message + note.titulo
        assert note.metadata["model"] == "vaccine_record"
        assert note.metadata["id"] == str(record.id)
        assert note.metadata["fecha_vencimiento"] == str(yesterday)

    def test_there_is_no_age_limit(self, farm):
        animal = _animal(farm["tenant"], "AN-1", farm["a"])
        _record(animal, _today() - timedelta(days=300))

        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1

    @pytest.mark.parametrize("days", [0, 1, 45])
    def test_today_or_later_is_not_overdue(self, farm, days):
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() + timedelta(days=days))

        services._notificar_vacunas_vencidas()

        assert _notes(farm["admin"], T.VACUNA_VENCIDA) == []

    def test_running_twice_the_same_day_does_not_duplicate(self, farm):
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=2))

        services._notificar_vacunas_vencidas()
        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1
        assert len(_notes(farm["scoped"], T.VACUNA_VENCIDA)) == 1

    def test_it_repeats_every_day_while_the_dose_is_pending(self, farm):
        record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=2))

        services._notificar_vacunas_vencidas()
        for _day in range(2):
            _a_day_passes()
            services._notificar_vacunas_vencidas()
            services._notificar_vacunas_vencidas()

        notes = _notes(farm["admin"], T.VACUNA_VENCIDA)
        assert len(notes) == 3
        assert {n.referencia_id for n in notes} == {record.id}
        assert len(_notes(farm["scoped"], T.VACUNA_VENCIDA)) == 3

    def test_marking_the_next_dose_as_applied_stops_it(self, farm):
        record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=2))
        services._notificar_vacunas_vencidas()

        record.next_dose_applied = True
        record.save()
        _a_day_passes()
        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1

    def test_rescheduling_the_next_dose_stops_it(self, farm):
        record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=2))
        services._notificar_vacunas_vencidas()

        record.expires_at = _today() + timedelta(days=20)
        record.save()
        _a_day_passes()
        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1

    def test_deleting_the_record_stops_it(self, farm):
        record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=2))
        services._notificar_vacunas_vencidas()

        record.soft_delete()
        _a_day_passes()
        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1


# ── Lo que ningún job avisa ───────────────────────────────────────────────────


def _deleted_record(farm, when):
    record = _record(_animal(farm["tenant"], "AN-1", farm["a"]), when)
    record.soft_delete()


def _deleted_animal(farm, when):
    animal = _animal(farm["tenant"], "AN-1", farm["a"])
    _record(animal, when)
    animal.soft_delete()


def _sold_animal(farm, when):
    animal = _animal(
        farm["tenant"],
        "AN-1",
        farm["a"],
        exit_reason=Animal.ExitReason.VENTA,
        sale_value=Decimal("500000"),
        exited_at=_today() - timedelta(days=10),
    )
    _record(animal, when)


def _dead_animal(farm, when):
    animal = _animal(farm["tenant"], "AN-1", farm["a"], health_status=Animal.HealthStatus.FALLECIDO)
    _record(animal, when)


EXCLUDED = [_deleted_record, _deleted_animal, _sold_animal, _dead_animal]


class TestExclusions:
    @pytest.mark.parametrize("setup", EXCLUDED)
    def test_tomorrow_skips_it(self, farm, setup):
        setup(farm, _today() + timedelta(days=1))

        services._notificar_dosis_proximas()

        assert not Notification.objects.filter(type=T.VACUNA_HOY).exists()

    @pytest.mark.parametrize("setup", EXCLUDED)
    def test_overdue_skips_it(self, farm, setup):
        setup(farm, _today() - timedelta(days=3))

        services._notificar_vacunas_vencidas()

        assert not Notification.objects.filter(type=T.VACUNA_VENCIDA).exists()

    def test_an_animal_given_de_baja_later_stops_the_overdue_reminder(self, farm):
        animal = _animal(farm["tenant"], "AN-1", farm["a"])
        _record(animal, _today() - timedelta(days=3))
        services._notificar_vacunas_vencidas()

        animal.exit_reason = Animal.ExitReason.OTRO
        animal.sale_value = Decimal("0")
        animal.exited_at = _today()
        animal.save()
        _a_day_passes()
        services._notificar_vacunas_vencidas()

        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 1


# ── Destinatarios ─────────────────────────────────────────────────────────────


class TestRecipients:
    def test_both_jobs_follow_the_facility_of_the_animal(self, farm):
        tenant, today = farm["tenant"], _today()
        for tag in ("a", "b"):
            animal = _animal(tenant, f"AN-{tag}", farm[tag])
            _record(animal, today + timedelta(days=1))
            _record(animal, today - timedelta(days=3))
        # Sin sede: del consolidado, que un usuario acotado no ve.
        loose = _animal(tenant, "AN-x")
        _record(loose, today - timedelta(days=3))

        services._notificar_dosis_proximas()
        services._notificar_vacunas_vencidas()

        scoped = Notification.objects.filter(recipient=farm["scoped"])
        assert sorted(n.type for n in scoped) == [T.VACUNA_HOY, T.VACUNA_VENCIDA]
        assert all("AN-a" in n.message for n in scoped)
        assert len(_notes(farm["admin"], T.VACUNA_HOY)) == 2
        assert len(_notes(farm["admin"], T.VACUNA_VENCIDA)) == 3

    def test_each_tenant_gets_only_its_own(self, farm):
        other = Tenant.objects.create(name="Otra Finca")
        other_admin = _user(other, "admin@otra.co", User.Role.ADMIN)
        _record(_animal(other, "OT-1"), _today() - timedelta(days=3))
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() + timedelta(days=1))

        services._notificar_dosis_proximas()
        services._notificar_vacunas_vencidas()

        assert [n.type for n in Notification.objects.filter(recipient=other_admin)] == [
            T.VACUNA_VENCIDA
        ]
        assert [n.type for n in Notification.objects.filter(recipient=farm["admin"])] == [
            T.VACUNA_HOY
        ]

    @override_settings(**WA)
    def test_the_overdue_reminder_also_goes_out_by_whatsapp(
        self, farm, django_capture_on_commit_callbacks
    ):
        admin = farm["admin"]
        admin.phone = "+57 3001234567"
        admin.save(update_fields=["phone"])
        NotificationPreference.objects.create(
            tenant=farm["tenant"],
            user=admin,
            whatsapp_enabled=True,
            whatsapp_consent_phone="+573001234567",
        )
        _record(_animal(farm["tenant"], "AN-1", farm["a"]), _today() - timedelta(days=3))

        with patch.object(tasks.send_whatsapp_notification, "delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                services._notificar_vacunas_vencidas()

        queued = {call.args[0] for call in delay.call_args_list}
        assert queued == {str(pk) for pk in Notification.objects.values_list("pk", flat=True)}
        assert len(queued) == 2
