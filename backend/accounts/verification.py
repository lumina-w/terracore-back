"""Optional identity and NIT verification, reviewed by hand by staff.

An admin sends both sides of their identity document and, optionally, the company's
RUT. Images are re-encoded like the profile photo (WEBP, no metadata); a RUT may also
be a PDF, checked by its signature and size and never opened on the server. Files go
to `PRIVATE_MEDIA_ROOT`, which nothing serves, and are deleted as soon as a staff member
approves or refuses the request.
"""

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from accounts.avatar import read_upload, reencode_image
from accounts.models import VerificationRequest

DOC_MAX_BYTES = 5 * 1024 * 1024
DOC_MAX_SIZE = 2000
SIZE_MSG = "El archivo pesa más de 5 MB."
IMAGE_MSG = "Sube una foto JPG, PNG o WEBP del documento."
RUT_MSG = "Sube el RUT en PDF o como foto JPG, PNG o WEBP."


def _image(upload, field):
    raw = read_upload(upload, DOC_MAX_BYTES, field, SIZE_MSG, IMAGE_MSG)
    return reencode_image(raw, max_size=DOC_MAX_SIZE, field=field, type_msg=IMAGE_MSG)


def _rut(upload):
    raw = read_upload(upload, DOC_MAX_BYTES, "rut", SIZE_MSG, RUT_MSG)
    if raw.startswith(b"%PDF-"):
        # A PDF is stored as sent: staff download it, it is never rendered by the app.
        import uuid

        return ContentFile(raw, name=f"{uuid.uuid4().hex}.pdf")
    return reencode_image(raw, max_size=DOC_MAX_SIZE, field="rut", type_msg=RUT_MSG)


def latest_request(tenant):
    return VerificationRequest.objects.filter(tenant=tenant).first()


def verification_status(tenant):
    """What the profile shows: the last request and whether identity and NIT are verified."""
    last = latest_request(tenant)
    approved = (
        VerificationRequest.objects.filter(
            tenant=tenant, status=VerificationRequest.Status.APPROVED
        )
        .order_by("-reviewed_at")
        .first()
    )
    return {
        "status": last.status if last else "none",
        "submitted_at": last.submitted_at if last else None,
        "reviewed_at": last.reviewed_at if last else None,
        "rejection_reason": last.rejection_reason if last else "",
        "identity_verified": approved is not None,
        "company_verified": bool(approved and approved.includes_company),
    }


def submit_verification(user, *, id_front, id_back, rut, consent):
    if not consent:
        raise serializers.ValidationError(
            {"consent": "Debes autorizar el tratamiento de tus datos para enviar los documentos."}
        )
    if not (user.documento and user.documento_tipo):
        raise serializers.ValidationError(
            {"detail": "Guarda primero tu documento de identidad en la pestaña Personal."}
        )
    company = user.tenant.companies.order_by("created_at").first()
    nit = company.nit if company else ""
    if rut is not None and not nit:
        raise serializers.ValidationError(
            {"rut": "Guarda primero el NIT en la pestaña Empresarial."}
        )
    files = {"id_front": _image(id_front, "id_front"), "id_back": _image(id_back, "id_back")}
    if rut is not None:
        files["rut"] = _rut(rut)

    with transaction.atomic():
        if (
            VerificationRequest.objects.select_for_update()
            .filter(tenant=user.tenant, status=VerificationRequest.Status.PENDING)
            .exists()
        ):
            raise serializers.ValidationError(
                {"detail": "Ya enviaste documentos y están en revisión."}
            )
        req = VerificationRequest(
            tenant=user.tenant,
            submitted_by=user,
            full_name=user.full_name,
            documento_tipo=user.documento_tipo,
            documento=user.documento,
            nit=nit,
            includes_company="rut" in files,
            consent_at=timezone.now(),
        )
        for field, content in files.items():
            getattr(req, field).save(content.name, content, save=False)
        req.save()
    return req


def delete_files(req):
    for field in ("id_front", "id_back", "rut"):
        f = getattr(req, field)
        if f:
            f.delete(save=False)


def review_verification(req, *, approve, reviewer, reason=""):
    """Approves or refuses a pending request and deletes its files either way."""
    if req.status != VerificationRequest.Status.PENDING:
        raise ValueError("Only a pending request can be reviewed.")
    if not approve and not reason.strip():
        raise ValueError("A refusal needs a reason the admin can act on.")
    delete_files(req)
    req.status = (
        VerificationRequest.Status.APPROVED if approve else VerificationRequest.Status.REJECTED
    )
    req.reviewed_at = timezone.now()
    req.reviewed_by = reviewer
    req.rejection_reason = "" if approve else reason.strip()
    req.save()
    from notifications.services import notify_verification_result

    notify_verification_result(req)
    return req
