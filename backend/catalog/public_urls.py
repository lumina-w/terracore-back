"""Public catalog URLs mounted under `/api/v1/public/`."""

from django.urls import path

from catalog.views import (
    PublicFaqDetailView,
    PublicFaqListView,
    PublicFeatureDetailView,
    PublicFeatureListView,
    PublicParametersView,
    PublicPlanDetailView,
    PublicPlanListView,
    PublicProductView,
)

urlpatterns = [
    path("product", PublicProductView.as_view(), name="public-catalog-product"),
    path("features", PublicFeatureListView.as_view(), name="public-catalog-features"),
    path("features/<str:code>", PublicFeatureDetailView.as_view(), name="public-catalog-feature"),
    path("plans", PublicPlanListView.as_view(), name="public-catalog-plans"),
    path("plans/<str:code>", PublicPlanDetailView.as_view(), name="public-catalog-plan"),
    path("faqs", PublicFaqListView.as_view(), name="public-catalog-faqs"),
    path("faqs/<str:code>", PublicFaqDetailView.as_view(), name="public-catalog-faq"),
    path("parameters", PublicParametersView.as_view(), name="public-catalog-parameters"),
]
