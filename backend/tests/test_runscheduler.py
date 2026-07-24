"""Tests del command runscheduler.

Corre como servicio Docker en producción y estaba al 0% de cobertura. No se
arranca el BlockingScheduler (bloquearía la suite): se verifica que cada job
delega en su servicio y aísla los errores, y que handle registra los jobs.
"""

from unittest.mock import patch

import pytest
from django.core.management import call_command

from notifications.management.commands import runscheduler

pytestmark = pytest.mark.django_db

JOBS = [
    ("job_vacuna_hoy", "_notificar_dosis_proximas"),
    ("job_vacuna_vencida", "_notificar_vacunas_vencidas"),
    ("job_stock_critico", "_notificar_stock_critico"),
    ("job_limpieza", "_limpiar_notificaciones_antiguas"),
]


class TestJobs:
    @pytest.mark.parametrize("job_name,service_name", JOBS)
    def test_job_calls_its_service(self, job_name, service_name):
        with patch.object(runscheduler, service_name) as service:
            getattr(runscheduler, job_name)()
        service.assert_called_once_with()

    @pytest.mark.parametrize("job_name,service_name", JOBS)
    def test_job_swallows_service_errors(self, job_name, service_name):
        """Un fallo en un job no debe tumbar el scheduler."""
        with patch.object(runscheduler, service_name, side_effect=RuntimeError("boom")):
            # No debe propagar.
            getattr(runscheduler, job_name)()

    def test_delete_old_job_executions_delegates(self):
        with patch.object(
            runscheduler, "DjangoJobExecution"
        ) as model:
            runscheduler.delete_old_job_executions(123)
        model.objects.delete_old_job_executions.assert_called_once_with(123)


class TestHandleRegistersJobs:
    def test_registers_all_jobs_without_blocking(self):
        # start() bloquearía; se mockea todo el scheduler para inspeccionar los
        # jobs añadidos sin arrancarlo.
        with patch.object(runscheduler, "BlockingScheduler") as SchedulerCls, \
             patch.object(runscheduler, "DjangoJobStore"):
            scheduler = SchedulerCls.return_value
            scheduler.get_jobs.return_value = []

            call_command("runscheduler")

        added_ids = {
            call.kwargs["id"] for call in scheduler.add_job.call_args_list
        }
        assert added_ids == {
            "vacuna_hoy",
            "vacuna_vencida",
            "stock_critico",
            "limpieza_notificaciones",
            "delete_old_job_executions",
        }
        scheduler.start.assert_called_once()
