from django.conf import settings

from notifications.views import WhatsAppWebhookView


def test_the_public_whatsapp_webhook_is_throttled():
    assert WhatsAppWebhookView.throttle_scope == "whatsapp_webhook"
    assert settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["whatsapp_webhook"]
