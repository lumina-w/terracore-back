import logging
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError

from accounts.models import User
from billing import wompi_service
from billing.models import LicenseCode, Payment, PaymentMethod
from core.models import TRIAL_DAYS, ReferralCode, Tenant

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

# Cuántos cobros PENDING consulta en Wompi una corrida de
# `poll_pending_payments` (los más antiguos primero), y tras cuántas consultas
# seguidas sin respuesta se rinde (Wompi caído: cada una espera su timeout, y la
# corrida siguiente es en minutos).
PENDING_POLL_BATCH = 100
PENDING_POLL_MAX_CONSECUTIVE_FAILURES = 3


# Marcador fijo del log de doble cobro (ver `flag_double_payment`): es lo que
# ops busca en los logs para resolver el caso a mano.
DOUBLE_PAYMENT_LOG_MARKER = "BILLING_DOUBLE_PAYMENT"


def mark_past_due(tenant) -> None:
    """Marca al tenant como moroso. Idempotente."""
    if tenant.billing_status == "past_due":
        return
    tenant.billing_status = "past_due"
    tenant.save(update_fields=["billing_status"])


def mark_charge_failed(tenant) -> None:
    """Deja moroso al tenant tras un cobro que no se aprobó y agenda el reintento.

    Un cobro mensual fallido conserva su `next_billing_date` vencida y
    `charge_monthly_subscriptions` lo reintenta cada día hasta que se apruebe.
    El cobro de fin de prueba no tenía fecha, porque la prueba no fija
    `next_billing_date`: un rechazo o un PENDING vencido dejaba al tenant
    `past_due` con la fecha en null, fuera del dispatcher y de
    `check_expired_trials` (ya no está en `trial`), y en solo lectura hasta que
    alguien activara una licencia a mano. Ahora entra al mismo ciclo que un
    moroso mensual: la fecha queda en el día siguiente, así que el primer
    reintento es la corrida del dispatcher de mañana y no la de las 02:00 de
    hoy, una hora después del rechazo de las 01:00.

    La fecha solo se agenda si el tenant sigue en la prueba (`trial_ends_at` no
    nulo; un período pagado y una licencia lo limpian): a un tenant con
    licencia no se le cobra de forma recurrente y un rechazo no debe empezar a
    cobrarle. Con cancelación programada no hay reintento porque el dispatcher
    la excluye; si la revoca, vuelve al ciclo, y si se aplica,
    `apply_cancellation` limpia la fecha. Idempotente.
    """
    fields = []
    if tenant.billing_status != "past_due":
        tenant.billing_status = "past_due"
        fields.append("billing_status")
    if tenant.next_billing_date is None and tenant.trial_ends_at is not None:
        tenant.next_billing_date = timezone.localdate() + timedelta(days=1)
        fields.append("next_billing_date")
    if fields:
        tenant.save(update_fields=fields)


def schedule_cancellation(tenant):
    """Programa la cancelación respetando el aviso de 30 días.

    El servicio sigue activo y sin cobrarse hasta la fecha efectiva. Es
    idempotente: pedirla dos veces no mueve la fecha ya fijada, para que nadie
    pueda extender el periodo repitiendo la petición.
    """
    if tenant.cancellation_effective_at is not None:
        return tenant

    tenant.cancellation_requested_at = timezone.now()
    tenant.cancellation_effective_at = timezone.localdate() + timedelta(
        days=CANCELLATION_NOTICE_DAYS
    )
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


REFERRAL_INVALID_MSG = "Código de referido inválido."
REFERRAL_ALREADY_SET_MSG = "Tu cuenta ya tiene un código de referido."


def apply_referral_code(tenant, raw_code):
    """Fija el código de referido del tenant, una sola vez.

    El código identifica al vendedor que trajo al cliente, para pagarle la
    comisión cuando el cliente paga. Se normaliza (strip + mayúsculas) y debe
    existir en el catálogo `ReferralCode` y estar activo; si no, se responde
    siempre lo mismo, sin revelar si existe pero está inactivo.

    Es set-once: no se sobrescribe uno ya guardado, porque cambiarlo después
    movería la comisión de un vendedor a otro. Repetir el mismo código es
    idempotente. La fila del tenant se bloquea (`select_for_update`) para que
    dos solicitudes simultáneas con códigos distintos no pasen las dos.

    Devuelve el código guardado, o None si `raw_code` viene vacío (el campo es
    opcional y vacío significa "sin código").
    """
    code = raw_code.strip().upper() if isinstance(raw_code, str) else ""
    if not code:
        return None

    with transaction.atomic():
        locked = Tenant.objects.select_for_update().get(pk=tenant.pk)
        if locked.referral_code:
            if locked.referral_code == code:
                tenant.referral_code = locked.referral_code
                return locked.referral_code
            raise ValidationError({"detail": REFERRAL_ALREADY_SET_MSG})

        if not ReferralCode.objects.filter(code=code, is_active=True).exists():
            raise ValidationError({"referral_code": REFERRAL_INVALID_MSG})

        locked.referral_code = code
        locked.save(update_fields=["referral_code"])
        tenant.referral_code = code
    return code


def referral_editable(tenant) -> bool:
    """El cliente aún puede fijar su código: no tiene uno y no ha pagado."""
    if tenant.referral_code:
        return False
    return not Payment.objects.filter(tenant=tenant, status=Payment.Status.APPROVED).exists()


class PlanNotSellable(Exception):
    """A license for a plan that is not open for sale yet (`SELLABLE_PLANS`)."""

    detail = "Este plan todavía no está disponible. Por ahora solo se activa el plan Semilla."


def plan_is_sellable(plan) -> bool:
    return str(plan).lower() in {p.strip().lower() for p in settings.SELLABLE_PLANS}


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

        # Checked before the code is used up, so it can be redeemed once the plan opens.
        if not plan_is_sellable(license_code.plan):
            raise PlanNotSellable()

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
    if not plan_is_sellable(plan):
        raise PlanNotSellable()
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


def has_active_license(tenant) -> bool:
    """Si una licencia canjeada cubre hoy el servicio del tenant.

    Una licencia no vence ni se cobra: `activate_license` deja al tenant
    `active`, sin prueba y sin `next_billing_date`. Lo cubre mientras se
    cumplan las tres cosas:

    - canjeó un código (`LicenseCode.used_by`), que es el único registro de que
      tiene licencia. El estado solo (`active` sin fecha de cobro) no basta:
      también lo tendría un tenant editado a mano desde el admin;
    - la cuenta no está cancelada: una licencia cancelada ya no cubre nada;
    - no tiene un ciclo de cobro propio (`next_billing_date` nulo): si paga mes
      a mes, lo que cubre el período es ese pago, no la licencia.
    """
    if tenant.billing_status == "cancelled" or tenant.next_billing_date is not None:
        return False
    return LicenseCode.objects.filter(used_by=tenant, is_used=True).exists()


def depends_on_payment_method(tenant) -> bool:
    """Si el servicio del tenant depende de cobrarle una tarjeta guardada.

    No depende si una licencia activa lo cubre (`has_active_license`) ni si le
    queda otro método de pago con el que cobrarle. Hoy el modelo admite una
    sola tarjeta por tenant (`PaymentMethod.tenant` es OneToOne), así que tras
    borrarla no queda ninguna; la comprobación mantiene la regla completa si
    eso cambia.
    """
    if has_active_license(tenant):
        return False
    return chargeable_payment_method(tenant) is None


def chargeable_payment_method(tenant):
    """La tarjeta del tenant si se le puede cobrar, o None.

    Se cobra con la fuente de pago de Wompi. Una tarjeta guardada antes de las
    fuentes de pago solo tiene el token de tarjeta, que Wompi no deja reusar:
    para cobrar cuenta como no tener tarjeta, y `GET billing/status/` le pide al
    cliente que la ingrese de nuevo (`payment_method_needs_update`).
    """
    return PaymentMethod.objects.filter(
        tenant=tenant, wompi_payment_source_id__isnull=False
    ).first()


def void_payment_source_best_effort(tenant, payment_source_id) -> None:
    """Anula en Wompi una fuente de pago que ya no se va a usar.

    Es limpieza: la tarjeta ya se reemplazó o se quitó de nuestro lado, que es
    lo que el usuario pidió, así que un fallo aquí se registra y no se propaga.
    El id queda en el log para anularla a mano desde el panel de Wompi.
    """
    if payment_source_id is None:
        return
    try:
        wompi_service.void_payment_source(payment_source_id)
    except Exception:
        logger.error(
            "No se pudo anular en Wompi la fuente de pago %s del tenant %s",
            payment_source_id,
            tenant.id,
        )


def remove_payment_method(tenant, payment_method) -> None:
    """Borra la tarjeta del tenant y lo deja moroso si dependía de ella.

    Quitar la tarjeta es la cancelación de facto que intenta un cliente: antes
    no tocaba el estado de facturación, el plan seguía `active` y el servicio
    quedaba gratis de forma indefinida. Por eso un tenant `active` pasa a
    `past_due`, salvo que:

    - tenga una cancelación programada, que tiene su propio calendario y no
      debe degradarse antes de tiempo;
    - no dependa de esa tarjeta (`depends_on_payment_method`). Un tenant con
      licencia que borraba la tarjeta que le quedó de la prueba pasaba a
      `past_due`, y a solo lectura, aunque la licencia lo cubre.

    Un tenant en prueba, moroso o cancelado no cambia de estado.

    Después se anula su fuente de pago en Wompi, sin bloquear al usuario si
    falla (`void_payment_source_best_effort`).
    """
    payment_source_id = payment_method.wompi_payment_source_id
    with transaction.atomic():
        # Mismo orden de bloqueo que `register_payment_method` (tenant y luego
        # tarjeta), para que quitar y reemplazar a la vez no se interbloqueen.
        Tenant.objects.select_for_update().get(pk=tenant.pk)
        payment_method.delete()
        if (
            tenant.billing_status == "active"
            and not tenant.has_scheduled_cancellation
            and depends_on_payment_method(tenant)
        ):
            mark_past_due(tenant)
    void_payment_source_best_effort(tenant, payment_source_id)


def apply_cancellation(tenant) -> None:
    """Ejecuta una cancelación cuya fecha efectiva ya llegó.

    Se deja `active=True` a propósito: el acceso queda en solo lectura vía
    TrialExpiredMiddleware, de modo que el cliente todavía puede consultar sus
    datos (las lecturas pasan). No se borra nada.

    Exportar también: TrialExpiredMiddleware deja pasar las escrituras del
    flujo de exportación (`request`, `approve`, `reject`, `consume`) de un
    tenant `cancelled` o `past_due`, y nada más. Las reglas del flujo no
    cambian: el plan Semilla no incluye exportación en ningún estado, y siguen
    valiendo el rol y la aprobación de un administrador.
    """
    tenant.billing_status = "cancelled"
    tenant.next_billing_date = None
    tenant.save(update_fields=["billing_status", "next_billing_date"])
    logger.info("Cancelación aplicada para tenant %s", tenant.id)


def start_trial(tenant, started_at) -> None:
    """Abre la prueba de `TRIAL_DAYS` días de un tenant recién registrado.

    La prueba corre desde el registro, sin tarjeta. Antes solo el primer
    `save_payment_method` fijaba `trial_ends_at`, así que quien nunca agregaba
    tarjeta quedaba en `trial` con `trial_ends_at` nulo: la prueba no vencía y
    `TrialExpiredMiddleware` nunca lo pasaba a solo lectura.

    `started_at` es el mismo instante con que el registro fija
    `User.trial_end_date`, para que las dos fechas coincidan. Un registro con
    licencia no la abre: `activate_license` deja `trial_ends_at` en nulo.
    """
    tenant.trial_ends_at = started_at + timedelta(days=TRIAL_DAYS)
    tenant.save(update_fields=["trial_ends_at"])


class PaymentMethodError(APIException):
    """La tarjeta no quedó registrada. `detail` es el mensaje para el usuario.

    Sale con el contrato de errores del proyecto (`detail` en la raíz) más un
    `code` para que el cliente distinga el motivo sin leer el texto.
    """

    def __init__(self, detail: str, code: str, status_code: int = 400):
        super().__init__({"detail": detail, "code": code})
        self.status_code = status_code


def register_payment_method(
    tenant,
    card_token: str,
    last_four: str,
    card_brand: str,
    acceptance_token: str,
    accept_personal_auth: str,
) -> PaymentMethod:
    """Crea la fuente de pago en Wompi y, solo si queda usable, guarda la tarjeta.

    El navegador tokeniza la tarjeta y trae los dos tokens de aceptación que el
    pagador aceptó en pantalla. Con eso se crea la fuente de pago, que es con lo
    que se cobra cada mes (un token de tarjeta no se puede reusar).

    Solo `AVAILABLE` se guarda. Cualquier otro estado, o un error de Wompi, no
    guarda nada y responde `PaymentMethodError`: la tarjeta anterior, si había,
    sigue siendo la del tenant.

    `PENDING` es una fuente de pago que espera la autenticación 3-D Secure del
    banco. Ese flujo (consultar la fuente, mostrar el reto del banco) no está
    implementado: se trata como no usable y se le dice al usuario.

    Al reemplazar una tarjeta, la fuente de pago anterior se anula en Wompi
    después de guardar la nueva, sin bloquear si falla.
    """
    try:
        source = wompi_service.create_payment_source(
            tenant, card_token, acceptance_token, accept_personal_auth
        )
    except wompi_service.WompiIntegrationError as exc:
        # Falta una llave o Wompi la rechazó: es nuestro, no de la tarjeta.
        # `wompi_service` ya lo registró con su marcador.
        raise PaymentMethodError(
            "No podemos registrar tarjetas en este momento. "
            "Inténtalo más tarde o escríbenos si el problema sigue.",
            "payment_gateway_unavailable",
            503,
        ) from exc
    except wompi_service.WompiError as exc:
        if exc.status_code is not None and 400 <= exc.status_code < 500:
            # Wompi no aceptó la tarjeta o los tokens (vencidos, ya usados).
            raise PaymentMethodError(
                "No pudimos registrar tu tarjeta. Revisa los datos e inténtalo de nuevo.",
                "payment_source_rejected",
            ) from exc
        raise PaymentMethodError(
            "No pudimos comunicarnos con la pasarela de pagos. Inténtalo de nuevo en unos minutos.",
            "payment_gateway_error",
            502,
        ) from exc

    source_status = source.get("status")
    source_id = source.get("id")
    usable = (
        source_status == wompi_service.PAYMENT_SOURCE_AVAILABLE
        and isinstance(source_id, int)
        and not isinstance(source_id, bool)
    )
    if not usable:
        logger.warning(
            "Tenant %s: Wompi dejó la fuente de pago %s en %s, no se guarda la tarjeta",
            tenant.id,
            source_id,
            source_status,
        )
        if source_status == "PENDING":
            raise PaymentMethodError(
                "Tu banco pide una verificación adicional (3-D Secure) que todavía no "
                "podemos hacer aquí. Usa otra tarjeta o escríbenos.",
                "payment_source_pending",
            )
        if source_status == "DECLINED":
            raise PaymentMethodError(
                "Tu banco no aceptó la tarjeta. Revisa los datos o usa otra tarjeta.",
                "payment_source_declined",
            )
        # ERROR, VOIDED, un estado que no conocemos o una respuesta sin id.
        raise PaymentMethodError(
            "No pudimos registrar tu tarjeta. Inténtalo de nuevo o usa otra tarjeta.",
            "payment_source_error",
        )

    with transaction.atomic():
        # Con la fila del tenant bloqueada, dos altas simultáneas no leen las
        # dos "sin tarjeta anterior": la segunda ve la fuente de pago que guardó
        # la primera y la anula, en vez de dejarla huérfana en Wompi.
        Tenant.objects.select_for_update().get(pk=tenant.pk)
        previous = PaymentMethod.objects.filter(tenant=tenant).first()
        previous_source_id = previous.wompi_payment_source_id if previous else None
        pm = save_payment_method(
            tenant, card_token, last_four, card_brand, payment_source_id=source_id
        )

    if previous_source_id != source_id:
        void_payment_source_best_effort(tenant, previous_source_id)
    return pm


def save_payment_method(
    tenant, wompi_token: str, last_four: str, card_brand: str, *, payment_source_id: int
) -> PaymentMethod:
    """Guarda o reemplaza la tarjeta del tenant con su fuente de pago ya creada.

    Es el paso de base de datos de `register_payment_method`, que es quien
    habla con Wompi.

    No toca la prueba: toda prueba tiene fecha desde que se abre (`start_trial`,
    `Tenant.save`), así que agregar la tarjeta no la reinicia ni la alarga.
    """
    pm, _ = PaymentMethod.objects.update_or_create(
        tenant=tenant,
        defaults={
            "wompi_token": wompi_token,
            "wompi_payment_source_id": payment_source_id,
            "last_four": last_four,
            "card_brand": card_brand.upper(),
        },
    )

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
    Wompi: pago en ERROR y tenant moroso con reintento (`mark_charge_failed`),
    lo mismo que hace `process_charge` ante un error de red. Si el webhook llega
    después con APPROVED, se aplica igual (ver `apply_wompi_transaction`).
    Devuelve el más reciente de los vencidos, o None si no había ninguno.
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
    mark_charge_failed(tenant)
    latest.refresh_from_db()
    return latest


def flag_double_payment(payment) -> list:
    """Registra el doble cobro si `payment` se aprobó con su período ya pagado.

    El caso: un cobro dado por fallido (PENDING vencido o rechazado) que Wompi
    aprueba tarde cuando ya se aprobó el cobro que lo reintentaba. El cliente
    pagó dos veces el mismo período. No hay integración de reembolso ni de
    anulación con Wompi, así que aquí no se automatiza nada: ni los pagos ni el
    tenant cambian por esto. Queda un log de nivel error con el marcador fijo
    `DOUBLE_PAYMENT_LOG_MARKER` y los datos para resolverlo a mano: tenant, los
    dos pagos, sus referencias y transacciones de Wompi, montos y períodos. El
    proyecto no tiene otro canal de avisos para staff: las notificaciones son
    para los usuarios del tenant, y el panel `/console/` solo lee (ahí se ven
    los dos pagos en el detalle del tenant).

    "Mismo período": otro pago APPROVED del mismo tenant cuyo rango
    `[period_start, period_end)` se solapa con el de este. Cada cobro cubre
    `PAID_PERIOD_DAYS` desde el día en que se creó, y el siguiente se crea como
    pronto el día en que termina el anterior (el dispatcher cobra cuando llega
    `next_billing_date`, que es la aprobación más `PAID_PERIOD_DAYS`), así que
    dos cobros mensuales seguidos solo se tocan en el borde y no cuentan. El
    reintento de un cobro fallido sí se solapa con él: se crea días después,
    dentro de su período.

    Devuelve los pagos aprobados con los que choca, vacío si no hay doble cobro.
    """
    others = list(
        Payment.objects.filter(
            tenant_id=payment.tenant_id,
            status=Payment.Status.APPROVED,
            period_start__lt=payment.period_end,
            period_end__gt=payment.period_start,
        )
        .exclude(pk=payment.pk)
        .order_by("created_at")
    )
    for other in others:
        logger.error(
            "[%s] tenant=%s payment=%s reference=%s wompi_tx=%s amount_in_cents=%s "
            "period=%s/%s other_payment=%s other_reference=%s other_wompi_tx=%s "
            "other_amount_in_cents=%s other_period=%s/%s",
            DOUBLE_PAYMENT_LOG_MARKER,
            payment.tenant_id,
            payment.pk,
            payment.wompi_reference,
            payment.wompi_transaction_id,
            payment.amount_in_cents,
            payment.period_start,
            payment.period_end,
            other.pk,
            other.wompi_reference,
            other.wompi_transaction_id,
            other.amount_in_cents,
            other.period_start,
            other.period_end,
            extra={
                "billing_double_payment": {
                    "tenant_id": str(payment.tenant_id),
                    "payment_ids": [str(payment.pk), str(other.pk)],
                    "wompi_references": [payment.wompi_reference, other.wompi_reference],
                    "wompi_transaction_ids": [
                        payment.wompi_transaction_id,
                        other.wompi_transaction_id,
                    ],
                    "amounts_in_cents": [payment.amount_in_cents, other.amount_in_cents],
                    "periods": [
                        [str(payment.period_start), str(payment.period_end)],
                        [str(other.period_start), str(other.period_end)],
                    ],
                }
            },
        )
    return others


def flag_payment_covered_by_license(payment):
    """Registra un cobro aprobado para un tenant al que ya cubre una licencia.

    El caso: un cobro que quedó PENDING antes de activar la licencia y que
    Wompi aprueba después. El cliente pagó un período que la licencia ya
    cubría. Igual que `flag_double_payment`, no se reembolsa ni se anula nada:
    queda un log de nivel error con el mismo marcador
    `DOUBLE_PAYMENT_LOG_MARKER`, así ops encuentra los dos casos con una sola
    búsqueda, y `covered_by=license` con la licencia en lugar del otro pago. Se
    registra el id de la licencia, no su código.

    Devuelve la licencia canjeada más reciente del tenant.
    """
    license_code = (
        LicenseCode.objects.filter(used_by_id=payment.tenant_id, is_used=True)
        .order_by("-used_at")
        .first()
    )
    license_id = license_code.pk if license_code else None
    license_plan = license_code.plan if license_code else None
    license_used_at = license_code.used_at if license_code else None
    logger.error(
        "[%s] tenant=%s payment=%s reference=%s wompi_tx=%s amount_in_cents=%s "
        "period=%s/%s covered_by=license license=%s license_plan=%s license_used_at=%s",
        DOUBLE_PAYMENT_LOG_MARKER,
        payment.tenant_id,
        payment.pk,
        payment.wompi_reference,
        payment.wompi_transaction_id,
        payment.amount_in_cents,
        payment.period_start,
        payment.period_end,
        license_id,
        license_plan,
        license_used_at,
        extra={
            "billing_double_payment": {
                "tenant_id": str(payment.tenant_id),
                "covered_by": "license",
                "payment_ids": [str(payment.pk)],
                "wompi_references": [payment.wompi_reference],
                "wompi_transaction_ids": [payment.wompi_transaction_id],
                "amounts_in_cents": [payment.amount_in_cents],
                "periods": [[str(payment.period_start), str(payment.period_end)]],
                "license_id": str(license_id) if license_id else None,
            }
        },
    )
    return license_code


def process_charge(tenant) -> Payment:
    """Cobra el plan con la fuente de pago de la tarjeta guardada.

    Una tarjeta sin fuente de pago (guardada antes de que existieran) no se
    puede cobrar y su token no se envía: se trata igual que no tener tarjeta.

    Si el fallo es de nuestra integración (`wompi_service.WompiIntegrationError`:
    falta la llave privada o el secreto de integridad, Wompi rechaza la llave, o
    rechaza por validación el cobro que armó el servidor), el tenant no paga por
    eso: no queda pago fallido ni moroso, el error se propaga con el log
    `MISCONFIGURED_LOG_MARKER` y la corrida del día siguiente lo reintenta.
    Antes una llave mal puesta dejaba `past_due`, en solo lectura, a todos los
    tenants que tocaba cobrar esa noche.

    Un cobro que Wompi dejó PENDING bloquea el siguiente: mientras no llegue su
    resultado final, esta función devuelve ese mismo pago sin volver a cobrar.
    Antes, un cobro de fin de prueba que quedaba PENDING dejaba al tenant en
    `trial` con la prueba vencida y `process_expired_trial` lo cobraba otra vez
    al día siguiente (lo mismo pasaba con la renovación mensual, que no mueve
    `next_billing_date` hasta la aprobación): dos cobros por el mismo período
    si ambos se aprobaban. El PENDING que pasa `PENDING_CHARGE_TIMEOUT` sin
    resultado se da por fallido y no se cobra en esa misma corrida; el
    siguiente intento es el reintento normal del dispatcher para un moroso.

    Es idempotente por día: un tenant con un cobro DECLINED o ERROR de hoy
    (por `created_at`, en la fecha local) no se cobra otra vez hoy,
    aunque lleguen varias copias de la tarea; el reintento es el de mañana.
    """
    pm = PaymentMethod.objects.filter(tenant=tenant).first()
    if pm is None or not pm.is_chargeable:
        # Sin tarjeta no hay nada que cobrar, pero dejar el estado intacto era
        # servicio gratis indefinido: el tenant seguía 'active', el dispatcher
        # dejaba de encontrarlo al día siguiente y no se reintentaba nunca.
        # Se marca moroso antes de propagar, que es lo mismo que hace una
        # tarjeta rechazada. Una tarjeta sin fuente de pago cuenta igual.
        mark_charge_failed(tenant)
        if pm is None:
            raise ValueError("El tenant no tiene método de pago registrado.")
        raise ValueError(
            "La tarjeta del tenant no tiene fuente de pago de Wompi y no se puede cobrar: "
            "el cliente debe ingresarla de nuevo."
        )

    # Antes de abrir el pago: sin llave privada o sin secreto de integridad no
    # hay cobro posible, y eso no es culpa del tenant.
    wompi_service.ensure_can_charge()

    amount = wompi_service.tenant_amount_cents(tenant)
    reference = f"TC-{tenant.id}-{uuid4().hex[:8].upper()}"
    today = timezone.localdate()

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

        # Un intento por tenant y por día. Un cobro rechazado o fallido deja
        # `next_billing_date` vencida (así lo reintenta el dispatcher del día
        # siguiente), de modo que cada copia extra de `charge_single_tenant` que
        # se acumule en la cola (broker caído, worker reiniciado, `acks_late`)
        # volvería a cobrar la tarjeta. Con la fila del tenant bloqueada, la
        # segunda copia encuentra aquí el intento ya hecho hoy y lo devuelve.
        tried_today = (
            Payment.objects.filter(
                tenant=tenant,
                status__in=[Payment.Status.DECLINED, Payment.Status.ERROR],
                created_at__date=today,
            )
            .order_by("-created_at")
            .first()
        )
        if tried_today is not None:
            logger.info(
                "Tenant %s: ya hubo un intento de cobro hoy (%s, %s), no se repite",
                tenant.id,
                tried_today.wompi_reference,
                tried_today.status,
            )
            return tried_today

        payment = Payment.objects.create(
            tenant=tenant,
            amount_in_cents=amount,
            status=Payment.Status.PENDING,
            wompi_reference=reference,
            period_start=today,
            period_end=today + timedelta(days=PAID_PERIOD_DAYS),
            # Copia del código del tenant al cobrar: la comisión queda
            # trazable aunque el tenant cambie después.
            referral_code=tenant.referral_code or None,
        )

    try:
        transaction_data = wompi_service.charge_payment_source(tenant, pm, amount, reference)
    except wompi_service.WompiIntegrationError:
        # Wompi no creó ninguna transacción (rechazó la llave o el cuerpo), así
        # que no hay cobro que registrar: se borra el pago recién abierto y el
        # tenant queda como estaba. `wompi_service` ya dejó el log crítico.
        logger.critical(
            "[%s] cobro %s del tenant %s no enviado por un fallo de integración: "
            "no se marca moroso y se reintenta en la próxima corrida",
            wompi_service.MISCONFIGURED_LOG_MARKER,
            reference,
            tenant.id,
        )
        payment.delete()
        raise
    except Exception:
        logger.error("Wompi charge failed for tenant %s", tenant.id)
        payment.status = Payment.Status.ERROR
        payment.save(update_fields=["status", "updated_at"])
        mark_charge_failed(tenant)
        return payment

    wompi_status = transaction_data.get("status", "")
    payment.wompi_transaction_id = transaction_data.get("id", "")

    if wompi_status == "APPROVED":
        # El pago y el período pagado van juntos: un pago aprobado sin su
        # período no se repara solo, porque repetir el APPROVED ya no vuelve a
        # abrir el período (ver `apply_wompi_transaction`). El tenant se bloquea
        # primero, el mismo orden de `apply_wompi_transaction`, para que el
        # webhook de este mismo cobro no se cruce en un interbloqueo.
        with transaction.atomic():
            Tenant.objects.select_for_update().get(pk=tenant.pk)
            payment.status = Payment.Status.APPROVED
            payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
            start_paid_period(tenant, today)
        flag_double_payment(payment)
    elif wompi_status in WOMPI_FAILED_STATUSES:
        payment.status = Payment.Status.DECLINED
        payment.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        mark_charge_failed(tenant)
    else:
        # Estado no terminal (PENDING): el cobro sigue en curso. Es lo normal,
        # porque Wompi crea toda transacción en PENDING. No se marca declinado
        # ni moroso; el pago queda PENDING y el estado final lo traen el webhook
        # transaction.updated o la consulta periódica (`poll_pending_payments`).
        # Antes este camino marcaba past_due, lo que dejaba moroso a quien tenía
        # un cobro en proceso, y contradecía a WompiWebhookView, que sí ignora
        # los no terminales. Mientras siga PENDING, las siguientes llamadas no
        # cobran otra vez (ver arriba).
        payment.save(update_fields=["wompi_transaction_id", "updated_at"])

    return payment


def transaction_mismatch(payment, transaction_data: dict) -> str:
    """Why a Wompi transaction cannot be this charge, or "" when it matches.

    A signed event still has to be about the charge it names: same amount and
    currency. A sandbox event must never move a production charge, nor the other
    way round (that is checked by the webhook, which receives the environment).
    """
    amount = transaction_data.get("amount_in_cents")
    if amount is not None and int(amount) != payment.amount_in_cents:
        return f"amount {amount} != {payment.amount_in_cents}"
    currency = transaction_data.get("currency")
    if currency and currency != payment.currency:
        return f"currency {currency} != {payment.currency}"
    return ""


def apply_wompi_transaction(payment, wompi_status: str, wompi_tx_id: str) -> None:
    """Aplica al pago y a su tenant el estado que Wompi informa de una transacción.

    Es la única puerta de un resultado de Wompi: la usan el webhook
    (`WompiWebhookView`) y la consulta periódica (`sync_pending_payments`).

    - APPROVED: pago aprobado y período pagado vigente (`start_paid_period`),
      aunque el pago se hubiera dado por fallido por plazo o la cancelación ya
      se hubiera aplicado: el dinero se cobró. Si otro pago aprobado ya cubría
      ese período, el cliente pagó dos veces: se registra para resolverlo a mano
      (`flag_double_payment`), sin tocar nada más.
    - DECLINED, VOIDED y ERROR: pago declinado y tenant moroso con reintento,
      igual que `process_charge`. Antes ERROR se ignoraba y el pago quedaba
      PENDING, que ahora bloquearía los cobros siguientes hasta el plazo. El
      tenant solo se degrada si ese es su último cobro y no está cancelado: el
      rechazo tardío de un cobro viejo no debe tumbar a quien ya pagó uno más
      nuevo.
    - Cualquier otro estado (PENDING) no es final y no cambia nada.

    Es idempotente: aplicar otra vez el estado que el pago ya tiene no cambia
    nada, ni el pago ni el tenant. El webhook y la consulta periódica pueden
    traer el mismo resultado, y Wompi puede repetir un evento. Antes el segundo
    APPROVED volvía a abrir el período desde ese día (corría `next_billing_date`
    y reactivaba a quien había quedado moroso después), y el segundo rechazo
    volvía a dejar moroso a quien ya se había puesto al día. Para que los dos
    caminos no se pisen, el tenant y el pago se bloquean (en ese orden, el
    mismo de `process_charge`) y el estado se decide sobre la fila bloqueada.

    Si el tenant tiene una licencia activa (`has_active_license`), el pago se
    registra igual pero el tenant no cambia: un rechazo no lo degrada y un
    aprobado no le abre un ciclo de cobro. Es el resultado tardío de un cobro
    que quedó PENDING antes de activar la licencia. Antes el rechazo dejaba en
    `past_due` (solo lectura) a quien la licencia cubre, y el aprobado le ponía
    `next_billing_date` y el dispatcher empezaba a cobrarle cada mes. Ese
    aprobado es dinero cobrado por un período que la licencia ya cubría, así
    que se registra con el marcador del doble cobro
    (`flag_payment_covered_by_license`) para resolverlo a mano.
    """
    if wompi_status == "APPROVED":
        new_status = Payment.Status.APPROVED
    elif wompi_status in WOMPI_FAILED_STATUSES:
        new_status = Payment.Status.DECLINED
    else:
        return

    with transaction.atomic():
        tenant = Tenant.objects.select_for_update().get(pk=payment.tenant_id)
        locked = Payment.objects.select_for_update().get(pk=payment.pk)

        if locked.status == new_status:
            logger.info(
                "Cobro %s ya estaba %s: el mismo resultado de Wompi no cambia nada",
                locked.wompi_reference,
                locked.status,
            )
            payment.status = locked.status
            payment.wompi_transaction_id = locked.wompi_transaction_id
            return

        locked.status = new_status
        locked.wompi_transaction_id = wompi_tx_id
        locked.save(update_fields=["status", "wompi_transaction_id", "updated_at"])
        # La instancia de quien llama queda al día sin volver a leerla.
        payment.status = locked.status
        payment.wompi_transaction_id = locked.wompi_transaction_id

        if new_status == Payment.Status.APPROVED:
            if has_active_license(tenant):
                flag_payment_covered_by_license(locked)
            else:
                start_paid_period(tenant, timezone.localdate())
            flag_double_payment(locked)
            return

        if has_active_license(tenant):
            logger.info(
                "Tenant %s tiene licencia activa: el rechazo tardío del cobro %s no cambia su estado",
                tenant.id,
                locked.wompi_reference,
            )
            return
        newer_charge = Payment.objects.filter(
            tenant=tenant, created_at__gt=locked.created_at
        ).exists()
        if not newer_charge and tenant.billing_status != "cancelled":
            mark_charge_failed(tenant)


def sync_pending_payments() -> dict:
    """Consulta en Wompi los cobros que siguen PENDING y aplica su resultado.

    Wompi crea toda transacción en PENDING y avisa el estado final con el
    evento `transaction.updated`; su documentación pide además consultarla
    cada cierto tiempo, porque el evento puede no llegar. Aquí puede no llegar
    por una razón más: la ventana anti-replay del webhook rechaza los
    reintentos de Wompi (ver `wompi_service.WEBHOOK_MAX_AGE_SECONDS`).

    Solo se consultan los pagos PENDING que tienen id de transacción: uno sin
    id no llegó a crearse en Wompi desde nuestro punto de vista y no hay con
    qué preguntar. El resultado pasa por `apply_wompi_transaction`, la misma
    puerta del webhook, así que da igual cuál de los dos llegue primero o si
    llegan los dos.

    Un PENDING que nadie resuelve lo sigue dando por fallido `process_charge`
    pasado `PENDING_CHARGE_TIMEOUT`.

    Devuelve cuántos consultó, cuántos quedaron resueltos, cuántos siguen
    PENDING y cuántas consultas fallaron.
    """
    result = {"checked": 0, "resolved": 0, "still_pending": 0, "failed": 0}
    pending = (
        Payment.objects.filter(status=Payment.Status.PENDING, wompi_transaction_id__isnull=False)
        .exclude(wompi_transaction_id="")
        .select_related("tenant")
        .order_by("created_at")[:PENDING_POLL_BATCH]
    )

    consecutive_failures = 0
    for payment in pending:
        result["checked"] += 1
        try:
            data = wompi_service.get_transaction(payment.wompi_transaction_id)
        except wompi_service.WompiIntegrationError:
            # Sin llave o con la llave rechazada no va a responder ninguna:
            # `wompi_service` ya dejó el log crítico.
            logger.error("sync_pending_payments: Wompi is not configured")
            result["failed"] += 1
            break
        except Exception as exc:
            logger.error(
                "sync_pending_payments: no se pudo consultar la transacción %s del cobro %s",
                payment.wompi_transaction_id,
                payment.wompi_reference,
            )
            result["failed"] += 1
            # Un 404 u otro 4xx es de esa transacción y Wompi sí respondió: se
            # sigue con las demás. Sin respuesta o con 5xx, Wompi está caído.
            status_code = getattr(exc, "status_code", None)
            if status_code is not None and status_code < 500:
                consecutive_failures = 0
                continue
            consecutive_failures += 1
            if consecutive_failures >= PENDING_POLL_MAX_CONSECUTIVE_FAILURES:
                logger.error(
                    "sync_pending_payments: Wompi no respondió %d veces seguidas, "
                    "se detiene la corrida",
                    consecutive_failures,
                )
                break
            continue
        consecutive_failures = 0

        reference = data.get("reference")
        if reference and reference != payment.wompi_reference:
            # La transacción consultada no es la de este cobro: no se aplica.
            logger.error(
                "sync_pending_payments: la transacción %s trae la referencia %s, no %s",
                payment.wompi_transaction_id,
                reference,
                payment.wompi_reference,
            )
            result["failed"] += 1
            continue

        mismatch = transaction_mismatch(payment, data)
        if mismatch:
            logger.error(
                "sync_pending_payments: la transacción %s no coincide con el cobro %s: %s",
                payment.wompi_transaction_id,
                payment.wompi_reference,
                mismatch,
            )
            result["failed"] += 1
            continue

        wompi_status = data.get("status", "")
        try:
            apply_wompi_transaction(payment, wompi_status, payment.wompi_transaction_id)
        except Exception:
            logger.exception(
                "sync_pending_payments: no se pudo aplicar %s al cobro %s",
                wompi_status,
                payment.wompi_reference,
            )
            result["failed"] += 1
            continue

        if payment.status == Payment.Status.PENDING:
            result["still_pending"] += 1
        else:
            result["resolved"] += 1

    return result
