import logging

from celery import shared_task

from notifications import services, webpush, whatsapp

logger = logging.getLogger(__name__)


@shared_task(
    name="notifications.tasks.send_whatsapp_notification",
    bind=True,
    acks_late=True,
    max_retries=5,
)
def send_whatsapp_notification(self, notification_id):
    """Envía una notificación por WhatsApp, con reintentos y backoff exponencial.

    Reintenta solo los fallos transitorios (red, 429, 5xx): 1 min, 2, 4, 8 y 15
    como máximo (tope de 900 s). Un 4xx (token, plantilla, número sin WhatsApp) no se reintenta.
    Los logs llevan el id de la notificación, nunca el teléfono ni el token.
    """
    try:
        return services.send_whatsapp_for(notification_id)
    except whatsapp.WhatsAppError as exc:
        if exc.retryable and self.request.retries < self.max_retries:
            countdown = min(60 * (2**self.request.retries), 900)
            logger.warning(
                "WhatsApp: fallo transitorio con la notificación %s (%s), reintento en %ss",
                notification_id,
                exc,
                countdown,
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        logger.error("WhatsApp: no se envió la notificación %s (%s)", notification_id, exc)
        return "failed"


@shared_task(
    name="notifications.tasks.send_webpush_notification",
    bind=True,
    acks_late=True,
    max_retries=5,
)
def send_webpush_notification(self, notification_id):
    """Envía una notificación por Web Push (PWA), con reintentos y backoff exponencial."""
    try:
        return services.send_webpush_for(notification_id)
    except webpush.WebPushError as exc:
        if exc.retryable and self.request.retries < self.max_retries:
            countdown = min(60 * (2**self.request.retries), 900)
            logger.warning(
                "WebPush: fallo transitorio con la notificación %s (%s), reintento en %ss",
                notification_id,
                exc,
                countdown,
            )
            raise self.retry(exc=exc, countdown=countdown) from exc
        logger.error("WebPush: no se envió la notificación %s (%s)", notification_id, exc)
        return "failed"
