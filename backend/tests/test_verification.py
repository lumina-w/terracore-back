"""Optional identity and NIT verification: upload, private storage and manual review."""

import io
import os

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from accounts.models import User, VerificationRequest
from accounts.verification import review_verification
from core.models import Company

URL = "/api/v1/auth/verification/"


@pytest.fixture(autouse=True)
def _tmp_storage(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path / "media")
    settings.PRIVATE_MEDIA_ROOT = str(tmp_path / "private")


def _jpg(name="doc.jpg"):
    out = io.BytesIO()
    Image.new("RGB", (1200, 800), (10, 120, 30)).save(out, format="JPEG")
    return SimpleUploadedFile(name, out.getvalue(), content_type="image/jpeg")


def _pdf():
    return SimpleUploadedFile("rut.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n", "application/pdf")


@pytest.fixture
def admin_ready(users):
    admin, _, _ = users
    admin.full_name = "Valentina Ramírez"
    admin.documento_tipo = "CC"
    admin.documento = "1032000000"
    admin.save()
    Company.objects.create(
        tenant=admin.tenant, owner=admin, nit="800197268-4", nombre_legal="Finca"
    )
    return admin


def _send(client, **extra):
    data = {"id_front": _jpg(), "id_back": _jpg(), "consent": "true", **extra}
    return client.post(URL, data, format="multipart")


@pytest.mark.django_db
class TestSubmit:
    def test_status_starts_empty(self, admin_ready, auth_client):
        resp = auth_client(admin_ready).get(URL)
        assert resp.status_code == 200
        assert resp.data["status"] == "none"
        assert resp.data["identity_verified"] is False

    def test_sends_both_sides_and_rut_to_private_storage(self, admin_ready, auth_client, settings):
        resp = _send(auth_client(admin_ready), rut=_pdf())
        assert resp.status_code == 201, resp.data
        assert resp.data["status"] == "pending"
        req = VerificationRequest.objects.get()
        assert (req.documento, req.nit, req.includes_company) == ("1032000000", "800197268-4", True)
        for f in (req.id_front, req.id_back, req.rut):
            assert f.path.startswith(settings.PRIVATE_MEDIA_ROOT)
            assert not f.path.startswith(settings.MEDIA_ROOT)
        assert req.id_front.name.endswith(".webp")
        assert req.rut.name.endswith(".pdf")

    def test_rut_is_optional(self, admin_ready, auth_client):
        assert _send(auth_client(admin_ready)).status_code == 201
        assert VerificationRequest.objects.get().includes_company is False

    def test_needs_consent(self, admin_ready, auth_client):
        resp = _send(auth_client(admin_ready), consent="false")
        assert resp.status_code == 400
        assert "consent" in resp.data["errors"]

    def test_needs_the_document_saved_first(self, users, auth_client):
        admin, _, _ = users
        resp = _send(auth_client(admin))
        assert resp.status_code == 400
        assert "Personal" in resp.data["detail"]

    def test_rut_needs_a_nit(self, admin_ready, auth_client):
        Company.objects.filter(tenant=admin_ready.tenant).update(nit="")
        resp = _send(auth_client(admin_ready), rut=_pdf())
        assert resp.status_code == 400
        assert "rut" in resp.data["errors"]

    def test_refuses_a_fake_image(self, admin_ready, auth_client):
        fake = SimpleUploadedFile("doc.jpg", b"<script>x</script>", "image/jpeg")
        resp = _send(auth_client(admin_ready), id_front=fake)
        assert resp.status_code == 400
        assert "id_front" in resp.data["errors"]

    def test_refuses_a_rut_that_is_not_pdf_or_image(self, admin_ready, auth_client):
        bad = SimpleUploadedFile("rut.pdf", b"<html></html>", "application/pdf")
        resp = _send(auth_client(admin_ready), rut=bad)
        assert resp.status_code == 400
        assert "rut" in resp.data["errors"]

    def test_refuses_more_than_5_mb(self, admin_ready, auth_client):
        big = SimpleUploadedFile("rut.pdf", b"%PDF-" + b"0" * (5 * 1024 * 1024), "application/pdf")
        resp = _send(auth_client(admin_ready), rut=big)
        assert resp.status_code == 400

    def test_one_pending_at_a_time(self, admin_ready, auth_client):
        client = auth_client(admin_ready)
        assert _send(client).status_code == 201
        resp = _send(client)
        assert resp.status_code == 400
        assert "revisión" in resp.data["detail"]

    def test_only_admins(self, users, auth_client):
        _, operator, _ = users
        assert auth_client(operator).get(URL).status_code == 403
        assert _send(auth_client(operator)).status_code == 403

    def test_files_are_not_under_media(self, admin_ready, auth_client, client):
        _send(auth_client(admin_ready))
        req = VerificationRequest.objects.get()
        assert client.get(f"/media/{req.id_front.name}").status_code == 404


@pytest.mark.django_db
class TestReview:
    def test_approve_deletes_files_and_marks_verified(self, admin_ready, auth_client):
        _send(auth_client(admin_ready), rut=_pdf())
        req = VerificationRequest.objects.get()
        paths = [req.id_front.path, req.id_back.path, req.rut.path]
        staff = User.objects.create_user(email="staff@lw.co", password="x", is_staff=True)
        review_verification(req, approve=True, reviewer=staff)
        assert not any(os.path.exists(p) for p in paths)
        status = auth_client(admin_ready).get(URL).data
        assert status["status"] == "approved"
        assert status["identity_verified"] is True
        assert status["company_verified"] is True

    def test_reject_needs_a_reason_and_keeps_it(self, admin_ready, auth_client):
        _send(auth_client(admin_ready))
        req = VerificationRequest.objects.get()
        with pytest.raises(ValueError):
            review_verification(req, approve=False, reviewer=None, reason=" ")
        review_verification(req, approve=False, reviewer=None, reason="La foto está borrosa.")
        status = auth_client(admin_ready).get(URL).data
        assert status["status"] == "rejected"
        assert status["rejection_reason"] == "La foto está borrosa."
        assert status["identity_verified"] is False
        assert _send(auth_client(admin_ready)).status_code == 201

    def test_file_view_is_staff_only(self, admin_ready, auth_client, client):
        _send(auth_client(admin_ready))
        req = VerificationRequest.objects.get()
        url = f"/lw-console/verification/{req.pk}/id_front/"
        assert client.get(url).status_code == 302
        staff = User.objects.create_user(email="staff@lw.co", password="x", is_staff=True)
        client.force_login(staff)
        resp = client.get(url)
        assert resp.status_code == 200
        assert resp["Content-Type"] == "image/webp"
        assert resp["X-Content-Type-Options"] == "nosniff"
        assert client.get(f"/lw-console/verification/{req.pk}/other/").status_code == 404


@pytest.mark.django_db
class TestReviewNotification:
    def test_admins_get_the_result_in_the_bell(self, admin_ready, auth_client, users):
        from notifications.models import Notification

        _, operator, _ = users
        _send(auth_client(admin_ready), rut=_pdf())
        req = VerificationRequest.objects.get()
        review_verification(req, approve=True, reviewer=None)
        note = Notification.objects.get(type=Notification.Type.VERIFICATION_APPROVED)
        assert note.recipient == admin_ready
        assert "NIT" in note.message
        assert not Notification.objects.filter(recipient=operator).exists()

    def test_refusal_carries_the_reason(self, admin_ready, auth_client):
        from notifications.models import Notification

        _send(auth_client(admin_ready))
        review_verification(
            VerificationRequest.objects.get(), approve=False, reviewer=None, reason="Borrosa."
        )
        note = Notification.objects.get(type=Notification.Type.VERIFICATION_REJECTED)
        assert "Borrosa." in note.message

    def test_is_a_whatsapp_category(self):
        from notifications.services import whatsapp_category

        assert whatsapp_category("verification_approved") == "verification"
        assert whatsapp_category("verification_rejected") == "verification"
