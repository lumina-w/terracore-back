"""Internal catalog URLs mounted under `/internal/catalog/v1/`."""

from django.urls import path

from catalog.views import (
    InternalFaqDetailView,
    InternalFaqListView,
    InternalFeatureDetailView,
    InternalFeatureListView,
    InternalPlanDetailView,
    InternalPlanListView,
    InternalProductView,
    InternalTechnicalView,
)

urlpatterns = [
    path("product", InternalProductView.as_view(), name="internal-catalog-product"),
    path("technical", InternalTechnicalView.as_view(), name="internal-catalog-technical"),
    path("features", InternalFeatureListView.as_view(), name="internal-catalog-features"),
    path(
        "features/<str:code>",
        InternalFeatureDetailView.as_view(),
        name="internal-catalog-feature",
    ),
    path("plans", InternalPlanListView.as_view(), name="internal-catalog-plans"),
    path("plans/<str:code>", InternalPlanDetailView.as_view(), name="internal-catalog-plan"),
    path("faqs", InternalFaqListView.as_view(), name="internal-catalog-faqs"),
    path("faqs/<str:code>", InternalFaqDetailView.as_view(), name="internal-catalog-faq"),
]
