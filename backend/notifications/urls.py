from django.urls import path
from .views import NotificationListView, NotificationRecentView, MarkReadView, NotificationDetailView

urlpatterns = [
    path('',                            NotificationListView.as_view(),   name='notifications-list'),
    path('recent/',                     NotificationRecentView.as_view(), name='notifications-recent'),
    path('read/',                       MarkReadView.as_view(),            name='notifications-read'),
    path('<uuid:pk>/marcar-leida/',     NotificationDetailView.as_view(), name='notification-mark-read'),
    path('<uuid:pk>/',                  NotificationDetailView.as_view(), name='notification-detail'),
]
