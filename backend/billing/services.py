import logging
from datetime import date, timedelta
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core.models import Tenant

from . import wompi_service
from .models import LicenseCode, Payment, PaymentMethod

logger = logging.getLogger(__name__)


CANCELLATION_NOTICE_DAYS = 30

# Días que cubre un cobro aprobado.
PAID_PERIOD_DAYS = 30

# Cuánto se espera el resultado final de un cobro que Wompi dejó PENDING antes
# de darlo por fallido. Mientras tanto no se abre otro cobro para el tenant
# (ver `process_charge`). Un cobro con tarjeta se resuelve en minutos y Wompi
# reintenta el webhook durante horas, así que tres días cubren un webhook
# tardío sin dejar al tenant indefinidamente sin cobro ni cancelación.
PENDING_CHARGE_TIMEOUT = timedelta(days=3)

# Estados finales de Wompi que significan "no se cobró".
WOMPI_FAILED_STATUSES = ("DECLINED", "VOIDED", "ERROR")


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


def redeem_license(tenant, code: str):
    """Canjea el código de licencia `code` para `tenant`.

    Devuelve la `LicenseCode` canjeada, o None si el código no existe o ya se
    usó. Todo ocurre en una transacción con la fila del código bloqueada
    (`select_for_update`): antes la vista leía el código libre y lo marcaba
    usado sin bloqueo, así que dos canjes simultáneos del mismo código podían
    leerlo libre los dos y activar dos tenants con una sola licencia. Con el
    bloqueo, el segundo espera a que el primero confirme y ya lo encuentra
    usado.
    """
    with transaction.atomic():
        try:
            license_code = LicenseCode.objects.select_for_update().get(code=code, is_used=False)
        except LicenseCode.DoesNotExist:
            return None

        activate_license(tenant, license_code.plan)

        license_code.is_used = True
        license_code.used_by = tenant
        license_code.used_at = timezone.now()
        license_code.save(update_fields=["is_used", "used_by", "used_at"])

        User.objects.filter(tenant=tenant).update(subscription_status="active")

    return license_code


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


def start_paid_period(tenant, today) -> None:
    """Deja al tenant al día tras un cobro aprobado.

    Pasa a `active`, sale de la prueba y su próximo cobro queda a
    `PAID_PERIOD_DAYS`. Si tiene una cancelación, programada o ya aplicada, que
    caería antes del final de ese período, su fecha efectiva se mueve al final
    del período pagado: el cliente conserva lo que pagó, la tarea de
    cancelaciones no lo vuelve a cancelar antes de tiempo y, como la
    cancelación sigue programada, el dispatcher no lo renueva. Si quiere seguir,
    la revoca con `DELETE billing/cancel/` como cualquier otra.

    Antes un pago aprobado después de aplicada la cancelación dejaba el tenant
    `active` con la cancelación vencida, y `apply_scheduled_cancellations` lo
    volvía a cancelar al día siguiente aunque había pagado 30 días.
    """
    tenant.billing_status = "active"
    tenant.next_billing_date = today + timedelta(days=PAID_PERIOD_DAYS)
    tenant.trial_ends_at = None
    fields = ["billing_status", "next_billing_date", "trial_ends_at"]

    if (
        tenant.cancellation_effective_at is not None
        and tenant.cancellation_effective_at < tenant.next_billing_date
    ):
        logger.info(
            "Pago aprobado con cancelación para tenant %s: el efecto pasa de %s a %s",
            tenant.id,
            tenant.cancellation_effective_at,
            tenant.next_billing_date,
        )
        tenant.cancellation_effective_at = tenant.next_billing_date
        fields.append("cancellation_effective_at")

    tenant.save(update_fields=fields)


def _expire_stale_pending_charges(tenant):
    """Da por fallidos los cobros PENDING del tenant que pasaron el plazo.

    Un PENDING que nunca se resuelve (webhook perdido, worker caído entre crear
    el pago y la respuesta de Wompi) dejaría al tenant esperando para siempre.
    Pasado `PENDING_CHARGE_TIMEOUT` se trata como un cobro que no llegó a
    Wompi: pago en ERROR y tenant moroso, lo mismo que hace `process_charge`
    ante un error de red. Si el webhook llega después con APPROVED, se aplica
    igual (ver `apply_wompi_transaction`). Devuelve el más reciente de los
    vencidos, o None si no había ninguno.
    """
    cutoff = timezone.now() - PENDING_CHARGE_TIMEOUT
    stale = Payment.objects.filter(
        tenant=tenant, status=Payment.Status.PENDING, created_at__lt=cutoff
    ).order_by("-created_at")
    latest = stale.first()
    if latest is None:
        return None

    expired = stale.update(status=Payment.Status.ERROR, updated_at=timezone.now())
    logger.warning(
        "Tenant %s: %d cobro(s) PENDING sin resultado tras %s, se dan por fallidos",
        tenant.id,
        expired,
        PENDING_CHARGE_TIMEOUT,
    )
    mark_past_due(tenant)
    latest.refresh_from_db()
    return latest


def process_charge(tenant) -> Payment:
    """Cobra el plan con la tarjeta guardada.

    Un cobro que Wompi dejó PENDING bloquea el siguiente: mientras no llegue su
    resultado final, esta función devuelve ese mismo pago sin volver a cobrar.
    Antes, un cobro de fin de prueba que quedaba PENDING dejaba al tenant en
    `trial` con la prueba vencida y `process_expired_trial` lo cobraba otra vez
    al día siguiente (lo mismo pasaba con la renovación mensual, que no mueve
    `next_billing_date` hasta la aprobación): dos cobros por el mismo período
    si ambos se aprobaban. El PENDING que pasa `PENDING_CHARGE_TIMEOUT` sin
    resultado se da por fallido y no se cobra en esa misma corrida; el
    siguiente intento es el reintento normal del dispatcher para un moroso.
    """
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

    with transaction.atomic():
        # Con la fila del tenant bloqueada, dos workers que cobran al mismo
        # tenant a la vez no pueden ver los dos "sin cobro en curso": el
        # segundo espera y encuentra el PENDING que creó el primero.
        Tenant.objects.select_for_update().get(pk=tenant.pk)

        expired = _expire_stale_pending_charges(tenant)
        if expired is not None:
            return expired

        in_flight = (
            Payment.objects.filter(tenant=tenant, status=Payment.Status.PENDING)
            .order_by("-created_at")
            .first()
        )
        if in_flight is not None:
            logger.info(
                "Tenant %s: cobro %s sigue PENDING, no se abre otro",
                tenant.id,
                in_flight.wompi_reference,
            )
            return in_flight

        payment = Payment.objects.create(
            tenant=tenant,
            amount_in_cents=amount,
            status=Payment.Status.PENDING,
            wompi_reference=reference,
            period_start=today,
            period_end=today + timedelta(days=PAID_PERIOD_DAYS),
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
            start_paid_period(tenant, today)
    elif wompi_status in WOMPI_FAILED_STATUSES:
        payment.status = Payment.Status.DECLINED
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        mark_past_due(tenant)
    else:
        # Estado no terminal (PENDING, típico de PSE, raro en tarjeta): el cobro
        # sigue en curso. No se marca declinado ni moroso; el pago queda PENDING
        # y el webhook transaction.updated traerá el estado final. Antes este
        # camino marcaba past_due, lo que dejaba moroso a quien tenía un cobro en
        # proceso, y contradecía a WompiWebhookView, que sí ignora los no
        # terminales. Mientras siga PENDING, las siguientes llamadas no cobran
        # otra vez (ver arriba).
        payment.save(update_fields=["wompi_transaction_id", "updated_at"])

    return payment


def apply_wompi_transaction(payment, wompi_status: str, wompi_tx_id: str) -> None:
    """Aplica al pago y a su tenant el estado que Wompi informa por webhook.

    - APPROVED: pago aprobado y período pagado vigente (`start_paid_period`),
      aunque el pago se hubiera dado por fallido por plazo o la cancelación ya
      se hubiera aplicado: el dinero se cobró.
    - DECLINED, VOIDED y ERROR: pago declinado y tenant moroso, igual que
      `process_charge`. Antes ERROR se ignoraba y el pago quedaba PENDING, que
      ahora bloquearía los cobros siguientes hasta el plazo. El tenant solo se
      degrada si ese es su último cobro y no está cancelado: el rechazo tardío
      de un cobro viejo no debe tumbar a quien ya pagó uno más nuevo.
    - Cualquier otro estado (PENDING) no es final y no cambia nada.
    """
    tenant = payment.tenant

    if wompi_status == "APPROVED":
        payment.status = Payment.Status.APPROVED
        payment.wompi_transaction_id = wompi_tx_id
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        start_paid_period(tenant, timezone.localdate())
        return

    if wompi_status in WOMPI_FAILED_STATUSES:
        payment.status = Payment.Status.DECLINED
        payment.wompi_transaction_id = wompi_tx_id
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        newer_charge = Payment.objects.filter(
            tenant=tenant, created_at__gt=payment.created_at
        ).exists()
        if not newer_charge and tenant.billing_status != "cancelled":
            mark_past_due(tenant)
