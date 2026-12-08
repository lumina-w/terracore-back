from django.urls import path

from notifications.views import (
    LogCsvActivityView,
    MarkReadView,
    NotificationDetailView,
    NotificationListView,
    NotificationPreferencesView,
    NotificationRecentView,
    WebPushSubscribeView,
    WebPushUnsubscribeView,
    WhatsAppWebhookView,
)

urlpatterns = [
    path("", NotificationListView.as_view(), name="notifications-list"),
    path("recent/", NotificationRecentView.as_view(), name="notifications-recent"),
    path("read/", MarkReadView.as_view(), name="notifications-read"),
    path("preferences/", NotificationPreferencesView.as_view(), name="notifications-preferences"),
    path(
        "webpush/subscribe/", WebPushSubscribeView.as_view(), name="notifications-webpush-subscribe"
    ),
    path(
        "webpush/unsubscribe/",
        WebPushUnsubscribeView.as_view(),
        name="notifications-webpush-unsubscribe",
    ),
    path("whatsapp/webhook/", WhatsAppWebhookView.as_view(), name="notifications-whatsapp-webhook"),
    path("log-csv/", LogCsvActivityView.as_view(), name="notifications-log-csv"),
    path("<uuid:pk>/mark-read/", NotificationDetailView.as_view(), name="notification-mark-read"),
    path("<uuid:pk>/", NotificationDetailView.as_view(), name="notification-detail"),
]
