import logging
from datetime import date

from celery import shared_task
from django.utils import timezone

from core.models import Tenant
from .models import PaymentMethod
from . import services

logger = logging.getLogger(__name__)


@shared_task(name='billing.tasks.charge_monthly_subscriptions')
def charge_monthly_subscriptions():
    today = date.today()
    tenants = Tenant.objects.filter(
        next_billing_date=today,
        billing_status__in=['active', 'past_due'],
        active=True,
    )
    total = tenants.count()
    success = 0

    for tenant in tenants:
        try:
            payment = services.process_charge(tenant)
            if payment.status == 'approved':
                success += 1
        except Exception:
            logger.exception('charge_monthly_subscriptions: failed for tenant %s', tenant.id)

    logger.info(
        'charge_monthly_subscriptions: attempted=%d, approved=%d, date=%s',
        total, success, today,
    )
    return {'attempted': total, 'approved': success}


@shared_task(name='billing.tasks.check_expired_trials')
def check_expired_trials():
    now = timezone.now()
    tenants = Tenant.objects.filter(
        trial_ends_at__lt=now,
        billing_status='trial',
        active=True,
    )
    charged = 0
    cancelled = 0

    for tenant in tenants:
        has_pm = PaymentMethod.objects.filter(tenant=tenant).exists()
        if has_pm:
            try:
                payment = services.process_charge(tenant)
                if payment.status == 'approved':
                    charged += 1
            except Exception:
                logger.exception('check_expired_trials: charge failed for tenant %s', tenant.id)
        else:
            tenant.active = False
            tenant.billing_status = 'cancelled'
            tenant.save(update_fields=['active', 'billing_status'])
            cancelled += 1

    logger.info(
        'check_expired_trials: charged=%d, cancelled=%d',
        charged, cancelled,
    )
    return {'charged': charged, 'cancelled': cancelled}
