import logging

from celery import shared_task
from django.core.management import call_command
from django.utils import timezone

from core.models import Tenant

from . import services, wompi_service

logger = logging.getLogger(__name__)

# Lo que devuelve una tarea de cobro cuando el fallo es de nuestra integración
# con Wompi (falta una llave o un secreto, o Wompi rechazó lo que armó el
# servidor): el tenant no cambió y la corrida siguiente lo reintenta.
WOMPI_INTEGRATION_ERROR_STATUS = "wompi_integration_error"


@shared_task(name="billing.tasks.charge_single_tenant", acks_late=True)
def charge_single_tenant(tenant_id):
    # Re-check eligibility inside the worker: the dispatcher may have queued
    # this tenant moments ago, but state can change (or the task can be
    # retried), and process_charge advances next_billing_date on approval,
    # so this guard makes a duplicate run a no-op instead of a double charge.
    tenant = Tenant.objects.filter(
        id=tenant_id,
        next_billing_date__lte=timezone.localdate(),
        billing_status__in=["active", "past_due"],
        active=True,
        cancellation_effective_at__isnull=True,
    ).first()
    if tenant is None:
        logger.info("charge_single_tenant: tenant %s no longer eligible, skipping", tenant_id)
        return {"tenant_id": str(tenant_id), "skipped": True}

    try:
        payment = services.process_charge(tenant)
    except wompi_service.WompiIntegrationError:
        # process_charge no tocó al tenant: `next_billing_date` sigue vencida y
        # el dispatcher de mañana lo trae de nuevo.
        logger.exception(
            "[%s] charge_single_tenant: tenant %s sin cobrar por un fallo de integración",
            wompi_service.MISCONFIGURED_LOG_MARKER,
            tenant_id,
        )
        return {"tenant_id": str(tenant_id), "status": WOMPI_INTEGRATION_ERROR_STATUS}
    except Exception:
        logger.exception("charge_single_tenant: failed for tenant %s", tenant_id)
        return {"tenant_id": str(tenant_id), "status": "error"}

    return {"tenant_id": str(tenant_id), "status": payment.status}


@shared_task(name="billing.tasks.process_expired_trial", acks_late=True)
def process_expired_trial(tenant_id):
    # Same idempotency guard as charge_single_tenant: process_charge flips
    # billing_status to 'active' on approval, so a re-run finds the tenant out
    # of 'trial' and skips. Without a card nothing changes (see below), so a
    # re-run just logs again.
    # A charge Wompi leaves PENDING keeps the tenant in 'trial', so the next
    # daily run gets here again: process_charge then returns that pending
    # payment instead of charging a second time, and gives it up as failed
    # (tenant past_due) once services.PENDING_CHARGE_TIMEOUT passes. A failed
    # trial charge (declined or given up) sets next_billing_date to the next
    # day (services.mark_charge_failed), so from then on
    # charge_monthly_subscriptions retries it like any past_due tenant.
    tenant = Tenant.objects.filter(
        id=tenant_id,
        trial_ends_at__lt=timezone.now(),
        billing_status="trial",
        active=True,
    ).first()
    if tenant is None:
        logger.info("process_expired_trial: tenant %s no longer eligible, skipping", tenant_id)
        return {"tenant_id": str(tenant_id), "skipped": True}

    # Solo cuenta la tarjeta que se puede cobrar: una guardada antes de las
    # fuentes de pago de Wompi se trata como no tener tarjeta.
    if services.chargeable_payment_method(tenant) is not None:
        if tenant.has_scheduled_cancellation:
            # Mismo criterio que charge_monthly_subscriptions: con cancelación
            # programada no se cobra. El tenant se queda como está, en su
            # prueba vencida (solo lectura por TrialExpiredMiddleware), hasta
            # la fecha efectiva, y ahí apply_scheduled_cancellations lo pasa a
            # 'cancelled' (active=True, datos consultables). Si revoca antes,
            # el siguiente check_expired_trials lo vuelve a traer aquí y se
            # cobra como cualquier fin de prueba.
            logger.info(
                "process_expired_trial: tenant %s tiene cancelación programada para %s, no se cobra",
                tenant_id,
                tenant.cancellation_effective_at,
            )
            return {"tenant_id": str(tenant_id), "status": "cancellation_scheduled"}
        try:
            payment = services.process_charge(tenant)
        except wompi_service.WompiIntegrationError:
            # El tenant sigue en `trial` con la prueba vencida, así que el
            # check_expired_trials de mañana lo trae de nuevo.
            logger.exception(
                "[%s] process_expired_trial: tenant %s sin cobrar por un fallo de integración",
                wompi_service.MISCONFIGURED_LOG_MARKER,
                tenant_id,
            )
            return {"tenant_id": str(tenant_id), "status": WOMPI_INTEGRATION_ERROR_STATUS}
        except Exception:
            logger.exception("process_expired_trial: charge failed for tenant %s", tenant_id)
            return {"tenant_id": str(tenant_id), "status": "error"}
        return {"tenant_id": str(tenant_id), "status": payment.status}

    # Sin tarjeta no hay nada que cobrar y el tenant no cambia: sigue
    # `active=True` y en `trial` con la prueba vencida, que
    # TrialExpiredMiddleware ya deja en solo lectura. Antes se pasaba a
    # `active=False` y `cancelled`, y TenantMiddleware le negaba hasta la
    # lectura (`tenant_inactive`). Así sus datos siguen visibles y, si agrega
    # una tarjeta, el siguiente check_expired_trials lo cobra como a cualquier
    # fin de prueba.
    logger.info(
        "process_expired_trial: tenant %s sin método de pago, queda en solo lectura",
        tenant_id,
    )
    return {"tenant_id": str(tenant_id), "status": "trial_expired_no_card"}


@shared_task(name="billing.tasks.charge_monthly_subscriptions")
def charge_monthly_subscriptions():
    tenant_ids = list(
        Tenant.objects.filter(
            # __lte, no igualdad exacta: con `=today` un cobro que fallaba hoy
            # dejaba de coincidir mañana y no se reintentaba jamás, así que un
            # tenant moroso se quedaba moroso para siempre sin un solo reintento.
            next_billing_date__lte=timezone.localdate(),
            billing_status__in=["active", "past_due"],
            active=True,
            # Con cancelación programada no se cobra: el servicio corre hasta la
            # fecha efectiva y se apaga ahí.
            cancellation_effective_at__isnull=True,
        ).values_list("id", flat=True)
    )

    for tenant_id in tenant_ids:
        charge_single_tenant.delay(str(tenant_id))

    logger.info(
        "charge_monthly_subscriptions: dispatched=%d, date=%s",
        len(tenant_ids),
        timezone.localdate(),
    )
    return {"dispatched": len(tenant_ids)}


@shared_task(name="billing.tasks.apply_scheduled_cancellations")
def apply_scheduled_cancellations():
    """Apaga las suscripciones cuyo aviso de 30 días ya venció."""
    tenants = Tenant.objects.filter(
        cancellation_effective_at__lte=timezone.localdate(),
        active=True,
    ).exclude(billing_status="cancelled")

    applied = 0
    for tenant in tenants:
        try:
            services.apply_cancellation(tenant)
        except Exception:
            logger.exception("apply_scheduled_cancellations: failed for tenant %s", tenant.id)
            continue
        applied += 1

    logger.info("apply_scheduled_cancellations: applied=%d", applied)
    return {"applied": applied}


@shared_task(name="billing.tasks.check_expired_trials")
def check_expired_trials():
    tenant_ids = list(
        Tenant.objects.filter(
            trial_ends_at__lt=timezone.now(),
            billing_status="trial",
            active=True,
            # Solo los que tienen una tarjeta que se puede cobrar (con fuente
            # de pago de Wompi): a una prueba vencida sin tarjeta
            # process_expired_trial no le cambia nada, y despacharla cada día
            # sería una tarea inútil por tenant. Si agrega una, entra aquí en
            # la siguiente corrida.
            payment_method__wompi_payment_source_id__isnull=False,
        ).values_list("id", flat=True)
    )

    for tenant_id in tenant_ids:
        process_expired_trial.delay(str(tenant_id))

    logger.info("check_expired_trials: dispatched=%d", len(tenant_ids))
    return {"dispatched": len(tenant_ids)}


@shared_task(name="billing.tasks.poll_pending_payments")
def poll_pending_payments():
    """Pregunta a Wompi por los cobros que siguen PENDING (cada 10 minutos).

    El webhook `transaction.updated` es el camino normal; esta tarea recoge lo
    que no entregó. Los dos aplican el resultado por
    `services.apply_wompi_transaction`, que es idempotente, así que pueden
    coincidir sin efecto doble. Sin cobros PENDING no llama a Wompi.
    """
    result = services.sync_pending_payments()
    if result["checked"]:
        logger.info("poll_pending_payments: %s", result)
    return result


@shared_task(name="billing.tasks.check_trial_notifications")
def check_trial_notifications():
    """Corre a diario el comando `check_trial_notifications` desde Celery Beat.

    El comando (avisos de prueba a 10 y 5 días, y el de prueba vencida) decía
    "Run daily via cron", pero ningún cron ni schedule lo corría. Es un comando
    de gestión, no una tarea, así que esta tarea solo lo envuelve para
    programarlo en `CELERY_BEAT_SCHEDULE` con las demás tareas diarias.
    """
    call_command("check_trial_notifications")
    return {"status": "ok"}
