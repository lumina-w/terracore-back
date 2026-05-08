from django.urls import path
from .views import NotificationListView, MarkReadView

urlpatterns = [
    path('',      NotificationListView.as_view(), name='notifications-list'),
    path('read/', MarkReadView.as_view(),          name='notifications-read'),
]
