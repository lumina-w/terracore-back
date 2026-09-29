"""Cada mensaje que publica beat caduca antes de la corrida del día siguiente.

Ningún worker consumía la cola `celery`, así que beat dejaba ahí una copia de
cada tarea diaria por noche. Un worker que vuelve a leerla drena todas, y con
una tarjeta rechazada `next_billing_date` sigue vencida: cada copia extra del
despachador mensual la vuelve a cobrar. Con caducidad, una copia que no se
consumió a tiempo el worker la descarta al leerla.

Beat corre con `DatabaseScheduler` (los compose de prod y stg): la entrada de
`CELERY_BEAT_SCHEDULE` se copia a una fila `PeriodicTask`, y de esa fila sale
la caducidad del mensaje. Por eso la clave es `expire_seconds`; `expires` se
descarta al copiarla. Los tests usan una app de Celery aislada con broker en
memoria para leer el mensaje publicado sin Redis.
"""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from celery import Celery
from celery.worker.request import Request
from django.conf import settings
from django_celery_beat.models import PeriodicTask
from django_celery_beat.schedulers import DatabaseScheduler

DAY = 24 * 60 * 60


def _entries():
    return settings.CELERY_BEAT_SCHEDULE.items()


def _ttl(entry):
    return (entry.get("options") or {}).get("expire_seconds")


def _noop():
    return None


def _memory_app():
    """App de Celery con el schedule real y broker en memoria, sin Redis.

    Las tareas se registran vacías con el mismo nombre: aquí solo importa el
    mensaje que beat publica, no lo que la tarea hace. `shared=False` es
    obligatorio: con el default, Celery registra la tarea vacía también en la
    app del proyecto y reemplaza a la real en el resto de la suite.
    """
    app = Celery("beat-expiry", broker="memory://", backend="cache+memory://", set_as_current=False)
    app.conf.timezone = settings.TIME_ZONE
    app.conf.beat_schedule = settings.CELERY_BEAT_SCHEDULE
    for _, entry in _entries():
        app.task(name=entry["task"], shared=False)(_noop)
    return app


@pytest.fixture
def beat_keeps_the_test_connection():
    """Deja que `DatabaseScheduler` corra dentro de la transacción del test.

    Beat llama a `django.db.close_old_connections()` en cada `sync()`, también
    al construirse (`setup_schedule` lee `schedule`, que sincroniza). Es lo
    correcto en un proceso largo, pero pytest-django envuelve cada test en una
    transacción: con `autocommit` apagado, Django toma la conexión por dejada
    en mal estado y la cierra. En PostgreSQL la siguiente consulta falla con
    `InterfaceError: connection already closed`; en SQLite en memoria `close()`
    no hace nada y el problema no se ve. Aquí la conexión es del test, así que
    esa limpieza no aplica.
    """
    with patch("django_celery_beat.schedulers.close_old_connections"):
        yield


class TestEveryEntryExpires:
    @pytest.mark.parametrize("name", list(settings.CELERY_BEAT_SCHEDULE))
    def test_it_expires_before_the_next_daily_run(self, name):
        ttl = _ttl(settings.CELERY_BEAT_SCHEDULE[name])

        # Menos de un día: a lo sumo una copia viva de cada tarea diaria.
        assert ttl is not None and 0 < ttl < DAY


@pytest.mark.django_db
@pytest.mark.usefixtures("beat_keeps_the_test_connection")
class TestDatabaseSchedulerKeepsTheExpiry:
    def test_setup_schedule_writes_it_on_each_periodic_task(self):
        DatabaseScheduler(app=_memory_app())

        for name, entry in _entries():
            row = PeriodicTask.objects.get(name=name)
            assert row.expire_seconds is not None, name
            assert row.expire_seconds == _ttl(entry), name

    def test_a_beat_restart_restores_it(self):
        app = _memory_app()
        DatabaseScheduler(app=app)
        PeriodicTask.objects.filter(name__in=dict(_entries())).update(expire_seconds=None)

        DatabaseScheduler(app=app)

        for name, entry in _entries():
            restored = PeriodicTask.objects.get(name=name).expire_seconds
            assert restored is not None, name
            assert restored == _ttl(entry), name


@pytest.mark.django_db
@pytest.mark.usefixtures("beat_keeps_the_test_connection")
class TestThePublishedMessageExpires:
    def _publish(self, app, scheduler, name):
        with app.connection_for_write() as conn:
            queue = conn.SimpleQueue("celery", no_ack=True)
            queue.clear()
            with app.producer_or_acquire() as producer:
                # `advance=False`, como en el tick real (`apply_entry`): no
                # deja la entrada pendiente de guardar en el `sync()` de salida.
                scheduler.apply_async(scheduler.schedule[name], producer=producer, advance=False)
            message = queue.get(timeout=1)
            queue.close()
        return message

    def test_each_message_carries_its_expiry_and_a_stale_one_is_discarded(self):
        app = _memory_app()
        scheduler = DatabaseScheduler(app=app)

        for name, entry in _entries():
            published_at = datetime.now().astimezone()
            message = self._publish(app, scheduler, name)

            expires = datetime.fromisoformat(message.headers["expires"])
            expected = published_at + timedelta(seconds=_ttl(entry))
            assert abs((expires - expected).total_seconds()) < 60, name

            request = Request(message, app=app)
            assert request.revoked() is False, name
            # El worker lo lee después de la caducidad: lo descarta sin correrlo.
            late = expires + timedelta(minutes=1)
            with patch("celery.worker.request.datetime") as clock:
                clock.now.return_value = late
                assert request.revoked() is True, name
