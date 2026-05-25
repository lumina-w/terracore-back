from django.urls import path
from .views import NotificationListView, NotificationRecentView, MarkReadView

urlpatterns = [
    path('',        NotificationListView.as_view(),   name='notifications-list'),
    path('recent/', NotificationRecentView.as_view(), name='notifications-recent'),
    path('read/',   MarkReadView.as_view(),            name='notifications-read'),
]
