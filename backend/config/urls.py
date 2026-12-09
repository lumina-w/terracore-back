import json
import os
import urllib.error
import urllib.request

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.http import JsonResponse
from django.urls import include, path
from django.views.decorators.csrf import csrf_exempt
from drf_spectacular.views import SpectacularAPIView, SpectacularRedocView, SpectacularSwaggerView

from accounts.admin_views import verification_file
from animals.views import AnimalHealthView, BulkDeleteAnimalView
from config.api_router import router
from health.views import HealthCheckView

# Bajo /api/ responden con el contrato de errores (`{"detail": ...}`); el admin y
# el panel interno conservan las páginas HTML de Django. Ver core/exception_handler.py.
handler404 = "core.exception_handler.not_found"
handler500 = "core.exception_handler.server_error"

admin.site.site_header = "Lúmina W — Consola Interna"
admin.site.site_title = "TerraCore Admin"
admin.site.index_title = "Panel de administración"


@csrf_exempt
def waitlist(request):
    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed"}, status=405)

    try:
        body = json.loads(request.body)
    except json.JSONDecodeError, ValueError:
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    email = (body.get("email") or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@")[-1]:
        return JsonResponse({"error": "Invalid email"}, status=400)

    api_key = os.environ.get("BREVO_API_KEY", "")
    list_id_str = os.environ.get("BREVO_LIST_ID", "")

    if not api_key or not list_id_str:
        return JsonResponse({"error": "Service not configured"}, status=503)

    try:
        list_id = int(list_id_str)
    except ValueError:
        return JsonResponse({"error": "Service not configured"}, status=503)

    payload = json.dumps(
        {
            "email": email,
            "listIds": [list_id],
            "updateEnabled": True,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        "https://api.brevo.com/v3/contacts",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "api-key": api_key,
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10):
            return JsonResponse({"success": True})
    except urllib.error.HTTPError:
        return JsonResponse({"error": "Failed to add contact"}, status=502)
    except Exception:
        return JsonResponse({"error": "Service error"}, status=502)


urlpatterns = [
    path(
        "lw-console/verification/<uuid:pk>/<str:field>/",
        verification_file,
        name="verification-file",
    ),
    path("lw-console/", admin.site.urls),
    path("console/", include("console.urls")),
    path("api/v1/public/", include("catalog.public_urls")),
    path("internal/commercial/v1/", include("commercial.urls")),
    path("internal/catalog/v1/", include("catalog.internal_urls")),
    path("api/v1/finance/", include("finance.urls")),
    path("api/v1/facilities/", include("facilities.urls")),
    path("api/v1/sync/", include("sync.urls")),
    path("api/v1/health/", HealthCheckView.as_view(), name="health"),
    path("api/v1/waitlist/", waitlist, name="waitlist"),
    path("api/v1/auth/", include("accounts.urls")),
    path("api/v1/billing/", include("billing.urls")),
    path("api/v1/notifications/", include("notifications.urls")),
    path("api/v1/exports/", include("exports.urls")),
    path("api/v1/dashboard/", include("dashboard.urls")),
    path("api/v1/animals/<uuid:pk>/health/", AnimalHealthView.as_view(), name="animal-health"),
    path("api/v1/animals/bulk-delete/", BulkDeleteAnimalView.as_view(), name="bulk-delete-animal"),
    path("api/v1/", include(router.urls)),
    path("api/v1/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/v1/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    path(
        "api/v1/redoc/",
        SpectacularRedocView.as_view(url_name="schema", template_name="core/redoc.html"),
        name="redoc",
    ),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
