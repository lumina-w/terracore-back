from django.urls import path, re_path

from commercial import views

urlpatterns = [
    path("meta", views.MetaView.as_view()),
    path("health", views.HealthView.as_view()),
    path("profile", views.NotSupportedView.as_view()),
    path("accounts", views.AccountListView.as_view()),
    path("accounts/<str:account_id>", views.AccountDetailView.as_view()),
    path("plans", views.PlanListView.as_view()),
    path("subscriptions", views.SubscriptionListView.as_view()),
    path("payments", views.PaymentListView.as_view()),
    path("events", views.EventListView.as_view()),
    path("activity/daily", views.ActivityDailyView.as_view()),
    # Last: never fall through to the public 404 handler, whose body is not an internal Problem.
    re_path(r"^(?P<path>.*)$", views.UnknownPathView.as_view()),
]
