"""
Scheduler de notificaciones programadas.

Jobs:
  22:00   vacuna_hoy        (próxima dosis de mañana, sin aplicar; una vez por registro y fecha)
  00:01   vacuna_vencida    (próxima dosis vencida y sin aplicar; cada día mientras siga así)
  08:00 — stock_critico     (insumos bajo stock mínimo)
  03:00 — limpieza          (notificaciones > 30 días)

Uso:
  python manage.py runscheduler

En producción corre como servicio Docker separado (ver docker-compose.prod.yml).
"""

import logging

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from django.core.management.base import BaseCommand
from django_apscheduler.jobstores import DjangoJobStore
from django_apscheduler.models import DjangoJobExecution

from notifications.services import (
    _limpiar_notificaciones_antiguas,
    _notificar_dosis_proximas,
    _notificar_stock_critico,
    _notificar_vacunas_vencidas,
)

logger = logging.getLogger(__name__)


def job_vacuna_hoy():
    """22:00: próxima dosis (`VaccineRecord.expires_at`) de mañana, sin aplicar."""
    try:
        _notificar_dosis_proximas()
        logger.info("[scheduler] vacuna_hoy ejecutado OK")
    except Exception:
        logger.exception("[scheduler] Error en job vacuna_hoy")


def job_vacuna_vencida():
    """00:01: próxima dosis vencida y sin aplicar; se repite cada día."""
    try:
        _notificar_vacunas_vencidas()
        logger.info("[scheduler] vacuna_vencida ejecutado OK")
    except Exception:
        logger.exception("[scheduler] Error en job vacuna_vencida")


def job_stock_critico():
    """08:00 — insumos bajo stock mínimo."""
    try:
        _notificar_stock_critico()
        logger.info("[scheduler] stock_critico ejecutado OK")
    except Exception:
        logger.exception("[scheduler] Error en job stock_critico")


def job_limpieza():
    """03:00 — eliminar notificaciones > 30 días."""
    try:
        _limpiar_notificaciones_antiguas()
        logger.info("[scheduler] limpieza ejecutada OK")
    except Exception:
        logger.exception("[scheduler] Error en job limpieza")


def delete_old_job_executions(max_age: int = 604_800):
    """Limpia registros de ejecución de APScheduler > 7 días de la DB."""
    DjangoJobExecution.objects.delete_old_job_executions(max_age)


class Command(BaseCommand):
    help = "Inicia el scheduler de notificaciones (proceso bloqueante)"

    def handle(self, *args, **options):
        scheduler = BlockingScheduler(timezone="America/Bogota")
        scheduler.add_jobstore(DjangoJobStore(), "default")

        scheduler.add_job(
            job_vacuna_hoy,
            trigger=CronTrigger(hour=22, minute=0),
            id="vacuna_hoy",
            name="Notificar próximas dosis de mañana",
            replace_existing=True,
        )
        scheduler.add_job(
            job_vacuna_vencida,
            trigger=CronTrigger(hour=0, minute=1),
            id="vacuna_vencida",
            name="Notificar próximas dosis vencidas sin aplicar",
            replace_existing=True,
        )
        scheduler.add_job(
            job_stock_critico,
            trigger=CronTrigger(hour=8, minute=0),
            id="stock_critico",
            name="Notificar insumos con stock crítico",
            replace_existing=True,
        )
        scheduler.add_job(
            job_limpieza,
            trigger=CronTrigger(hour=3, minute=0),
            id="limpieza_notificaciones",
            name="Eliminar notificaciones antiguas (>30 días)",
            replace_existing=True,
        )
        scheduler.add_job(
            delete_old_job_executions,
            trigger=CronTrigger(day_of_week="mon", hour=0, minute=0),
            id="delete_old_job_executions",
            name="Limpiar historial de ejecuciones APScheduler",
            replace_existing=True,
        )

        self.stdout.write(self.style.SUCCESS("Scheduler iniciado. Jobs registrados:"))
        for job in scheduler.get_jobs():
            self.stdout.write(f"  • {job.id}: {job.name}")

        try:
            scheduler.start()
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Scheduler detenido."))
            scheduler.shutdown()
