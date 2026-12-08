from django.urls import path

from billing.views import (
    ActivateLicenseView,
    PaymentListView,
    PaymentMethodView,
    ReferralCodeView,
    SubscriptionCancelView,
    TenantStatusView,
    WompiWebhookView,
)

urlpatterns = [
    path("status/", TenantStatusView.as_view(), name="tenant-status"),
    path("activate/", ActivateLicenseView.as_view(), name="activate-license"),
    path("payment-method/", PaymentMethodView.as_view(), name="payment-method"),
    path("referral/", ReferralCodeView.as_view(), name="referral-code"),
    path("payments/", PaymentListView.as_view(), name="payment-list"),
    path("cancel/", SubscriptionCancelView.as_view(), name="subscription-cancel"),
    path("webhook/", WompiWebhookView.as_view(), name="wompi-webhook"),
]
