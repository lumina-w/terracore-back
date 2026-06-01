import logging
from datetime import date, timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from .models import Payment, PaymentMethod
from . import wompi_service

logger = logging.getLogger(__name__)


def save_payment_method(tenant, wompi_token: str, last_four: str, card_brand: str) -> PaymentMethod:
    is_first_card = not PaymentMethod.objects.filter(tenant=tenant).exists()

    pm, _ = PaymentMethod.objects.update_or_create(
        tenant=tenant,
        defaults={
            'wompi_token': wompi_token,
            'last_four': last_four,
            'card_brand': card_brand.upper(),
        },
    )

    if is_first_card and tenant.billing_status == 'trial' and tenant.trial_ends_at is None:
        tenant.trial_ends_at = timezone.now() + timedelta(days=14)
        tenant.save(update_fields=['trial_ends_at'])

    return pm


def process_charge(tenant) -> Payment:
    try:
        pm = tenant.payment_method
    except PaymentMethod.DoesNotExist:
        raise ValueError('El tenant no tiene método de pago registrado.')

    amount = wompi_service.get_plan_amount_cents(tenant.plan)
    reference = f'TC-{tenant.id}-{uuid4().hex[:8].upper()}'
    today = date.today()

    payment = Payment.objects.create(
        tenant=tenant,
        amount_in_cents=amount,
        status=Payment.Status.PENDING,
        wompi_reference=reference,
        period_start=today,
        period_end=today + timedelta(days=30),
    )

    try:
        transaction_data = wompi_service.charge_card(tenant, pm, amount, reference)
    except Exception as exc:
        logger.exception('Wompi charge failed for tenant %s: %s', tenant.id, exc)
        payment.status = Payment.Status.ERROR
        payment.save(update_fields=['status', 'updated_at'])
        tenant.billing_status = 'past_due'
        tenant.save(update_fields=['billing_status'])
        return payment

    wompi_status = transaction_data.get('status', '')
    payment.wompi_transaction_id = transaction_data.get('id', '')

    if wompi_status == 'APPROVED':
        payment.status = Payment.Status.APPROVED
        payment.save(update_fields=['status', 'wompi_transaction_id', 'updated_at'])
        with transaction.atomic():
            tenant.billing_status = 'active'
            tenant.next_billing_date = today + timedelta(days=30)
            tenant.trial_ends_at = None
            tenant.save(update_fields=['billing_status', 'next_billing_date', 'trial_ends_at'])
    else:
        payment.status = Payment.Status.DECLINED
        payment.save(update_fields=['status', 'wompi_transaction_id', 'updated_at'])
        tenant.billing_status = 'past_due'
        tenant.save(update_fields=['billing_status'])

    return payment
