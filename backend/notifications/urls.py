from django.urls import path
from .views import (
    NotificationListView, NotificationRecentView, MarkReadView,
    NotificationDetailView, LogCsvActivityView,
)

urlpatterns = [
    path('',                              NotificationListView.as_view(),   name='notifications-list'),
    path('recientes/',                    NotificationRecentView.as_view(), name='notifications-recent'),
    path('marcar-leidas/',                MarkReadView.as_view(),            name='notifications-read'),
    path('registrar-csv/',                LogCsvActivityView.as_view(),      name='notifications-log-csv'),
    path('<uuid:pk>/marcar-leida/',       NotificationDetailView.as_view(), name='notification-mark-read'),
    path('<uuid:pk>/',                    NotificationDetailView.as_view(), name='notification-detail'),
]
