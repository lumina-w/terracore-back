import logging
from datetime import date, timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from . import wompi_service
from .models import Payment, PaymentMethod

logger = logging.getLogger(__name__)


CANCELLATION_NOTICE_DAYS = 30


def mark_past_due(tenant) -> None:
    """Marca al tenant como moroso. Idempotente."""
    if tenant.billing_status == "past_due":
        return
    tenant.billing_status = "past_due"
    tenant.save(update_fields=["billing_status"])


def schedule_cancellation(tenant):
    """Programa la cancelación respetando el aviso de 30 días.

    El servicio sigue activo y sin cobrarse hasta la fecha efectiva. Es
    idempotente: pedirla dos veces no mueve la fecha ya fijada, para que nadie
    pueda extender el periodo repitiendo la petición.
    """
    if tenant.cancellation_effective_at is not None:
        return tenant

    tenant.cancellation_requested_at = timezone.now()
    tenant.cancellation_effective_at = date.today() + timedelta(days=CANCELLATION_NOTICE_DAYS)
    tenant.save(update_fields=["cancellation_requested_at", "cancellation_effective_at"])
    logger.info(
        "Cancelación programada para tenant %s con efecto %s",
        tenant.id,
        tenant.cancellation_effective_at,
    )
    return tenant


def revoke_cancellation(tenant):
    """Deshace una cancelación programada que aún no surtió efecto."""
    if tenant.cancellation_effective_at is None:
        return tenant

    tenant.cancellation_requested_at = None
    tenant.cancellation_effective_at = None
    tenant.save(update_fields=["cancellation_requested_at", "cancellation_effective_at"])
    logger.info("Cancelación revocada para tenant %s", tenant.id)
    return tenant


def activate_license(tenant, plan) -> None:
    """Reactiva el tenant con el plan de una licencia.

    Deja la cuenta igual que un registro con licencia: `active=True`,
    `billing_status="active"`, sin prueba y sin cobro recurrente. Antes solo
    tocaba `plan`, `trial_ends_at` y `active`, así que un tenant cancelado o
    moroso seguía `cancelled`/`past_due` y `TrialExpiredMiddleware` lo dejaba
    en solo lectura aunque acabara de activar la licencia.

    También limpia la cancelación programada y la próxima fecha de cobro: con
    una cancelación ya vencida, `apply_scheduled_cancellations` lo volvía a
    cancelar en su siguiente corrida, y con una fecha de cobro pendiente el
    dispatcher cobraba la tarjeta vieja y un rechazo lo devolvía a `past_due`.
    """
    tenant.plan = plan
    tenant.trial_ends_at = None
    tenant.active = True
    tenant.billing_status = "active"
    tenant.next_billing_date = None
    tenant.cancellation_requested_at = None
    tenant.cancellation_effective_at = None
    tenant.save(
        update_fields=[
            "plan",
            "trial_ends_at",
            "active",
            "billing_status",
            "next_billing_date",
            "cancellation_requested_at",
            "cancellation_effective_at",
        ]
    )
    logger.info("Licencia activada para tenant %s con plan %s", tenant.id, plan)


def apply_cancellation(tenant) -> None:
    """Ejecuta una cancelación cuya fecha efectiva ya llegó.

    Se deja `active=True` a propósito: el acceso queda en solo lectura vía
    TrialExpiredMiddleware, de modo que el cliente todavía puede consultar y
    exportar sus datos. No se borra nada.
    """
    tenant.billing_status = "cancelled"
    tenant.next_billing_date = None
    tenant.save(update_fields=["billing_status", "next_billing_date"])
    logger.info("Cancelación aplicada para tenant %s", tenant.id)


def save_payment_method(tenant, wompi_token: str, last_four: str, card_brand: str) -> PaymentMethod:
    is_first_card = not PaymentMethod.objects.filter(tenant=tenant).exists()

    pm, _ = PaymentMethod.objects.update_or_create(
        tenant=tenant,
        defaults={
            "wompi_token": wompi_token,
            "last_four": last_four,
            "card_brand": card_brand.upper(),
        },
    )

    if is_first_card and tenant.billing_status == "trial" and tenant.trial_ends_at is None:
        tenant.trial_ends_at = timezone.now() + timedelta(days=14)
        tenant.save(update_fields=["trial_ends_at"])

    return pm


def process_charge(tenant) -> Payment:
    try:
        pm = tenant.payment_method
    except PaymentMethod.DoesNotExist:
        # Sin tarjeta no hay nada que cobrar, pero dejar el estado intacto era
        # servicio gratis indefinido: el tenant seguía 'active', el dispatcher
        # dejaba de encontrarlo al día siguiente y no se reintentaba nunca.
        # Se marca moroso antes de propagar, que es lo mismo que hace una
        # tarjeta rechazada.
        mark_past_due(tenant)
        raise ValueError("El tenant no tiene método de pago registrado.") from None

    amount = wompi_service.get_plan_amount_cents(tenant.plan)
    reference = f"TC-{tenant.id}-{uuid4().hex[:8].upper()}"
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
        logger.exception("Wompi charge failed for tenant %s: %s", tenant.id, exc)
        payment.status = Payment.Status.ERROR
        payment.save(update_fields=["status", "updated_at"])
        mark_past_due(tenant)
        return payment

    wompi_status = transaction_data.get("status", "")
    payment.wompi_transaction_id = transaction_data.get("id", "")

    if wompi_status == "APPROVED":
        payment.status = Payment.Status.APPROVED
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        with transaction.atomic():
            tenant.billing_status = "active"
            tenant.next_billing_date = today + timedelta(days=30)
            tenant.trial_ends_at = None
            tenant.save(update_fields=["billing_status", "next_billing_date", "trial_ends_at"])
    elif wompi_status in ("DECLINED", "VOIDED", "ERROR"):
        payment.status = Payment.Status.DECLINED
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        mark_past_due(tenant)
    else:
        # Estado no terminal (PENDING, típico de PSE, raro en tarjeta): el cobro
        # sigue en curso. No se marca declinado ni moroso; el pago queda PENDING
        # y el webhook transaction.updated traerá el estado final. Antes este
        # camino marcaba past_due, lo que dejaba moroso a quien tenía un cobro en
        # proceso, y contradecía a WompiWebhookView, que sí ignora los no
        # terminales.
        payment.save(update_fields=["wompi_transaction_id", "updated_at"])

    return payment
