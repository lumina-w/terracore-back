from django.contrib.admin.views.decorators import staff_member_required
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404

from accounts.models import VerificationRequest

_FIELDS = {"id_front", "id_back", "rut"}


@staff_member_required
def verification_file(request, pk, field):
    """Staff-only download of a pending verification document (served by Django, never nginx)."""
    if field not in _FIELDS:
        raise Http404
    req = get_object_or_404(VerificationRequest, pk=pk)
    f = getattr(req, field)
    if not f:
        raise Http404
    is_pdf = f.name.endswith(".pdf")
    resp = FileResponse(
        f.open("rb"),
        content_type="application/pdf" if is_pdf else "image/webp",
        as_attachment=is_pdf,
        filename=f"{field}{'.pdf' if is_pdf else '.webp'}",
    )
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Content-Security-Policy"] = "default-src 'none'; img-src 'self'; sandbox"
    resp["Cache-Control"] = "no-store"
    return resp
