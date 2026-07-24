from django.urls import path

from .views import (
    ActivateLicenseView,
    PaymentListView,
    PaymentMethodView,
    SubscriptionCancelView,
    TenantStatusView,
    WompiWebhookView,
)

urlpatterns = [
    path('status/',          TenantStatusView.as_view(),    name='tenant-status'),
    path('activate/',        ActivateLicenseView.as_view(), name='activate-license'),
    path('payment-method/',  PaymentMethodView.as_view(),   name='payment-method'),
    path('payments/',        PaymentListView.as_view(),     name='payment-list'),
    path('cancel/',          SubscriptionCancelView.as_view(), name='subscription-cancel'),
    path('webhook/',         WompiWebhookView.as_view(),    name='wompi-webhook'),
]
