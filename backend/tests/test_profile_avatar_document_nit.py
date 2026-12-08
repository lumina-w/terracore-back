"""Profile photo upload, the new identity document types and the NIT check digit."""

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image
from rest_framework.test import APIClient

from accounts.models import User
from core.models import Company
from core.validators import nit_check_digit

AVATAR_URL = "/api/v1/auth/users/me/avatar/"
ME_URL = "/api/v1/auth/users/me/"
USERS_URL = "/api/v1/auth/users/"
REGISTER_URL = "/api/v1/auth/register/"


@pytest.fixture(autouse=True)
def _tmp_media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


def _image_bytes(fmt="JPEG", size=(800, 600), mode="RGB", exif=False):
    img = Image.new(mode, size, (200, 30, 30) if mode == "RGB" else None)
    out = io.BytesIO()
    kwargs = {}
    if exif:
        ex = Image.Exif()
        ex[0x010F] = "SecretCam"
        kwargs["exif"] = ex.tobytes()
    img.save(out, format=fmt, **kwargs)
    return out.getvalue()


def _upload(client, data, name="foto.jpg", content_type="image/jpeg"):
    file = SimpleUploadedFile(name, data, content_type=content_type)
    return client.post(AVATAR_URL, {"avatar": file}, format="multipart")


@pytest.mark.django_db
class TestAvatarUpload:
    @pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
    def test_any_role_uploads_and_gets_a_clean_webp(self, users, auth_client, fmt):
        _, operator, _ = users
        resp = _upload(auth_client(operator), _image_bytes(fmt, exif=fmt == "JPEG"))
        assert resp.status_code == 200, resp.data
        operator.refresh_from_db()
        assert resp.data["avatar"] == operator.avatar.url
        assert resp.data["avatar"].startswith("/media/avatars/")
        assert operator.avatar.name.endswith(".webp")
        with Image.open(operator.avatar.path) as stored:
            assert stored.format == "WEBP"
            assert max(stored.size) <= 512
            assert not stored.getexif()

    def test_name_from_client_is_never_used(self, users, auth_client):
        admin, _, _ = users
        _upload(
            auth_client(admin),
            _image_bytes(),
            name="../../evil.php.jpg",  # allow-parent-path: test input
        )
        admin.refresh_from_db()
        assert "evil" not in admin.avatar.name
        assert ".." not in admin.avatar.name

    def test_too_heavy_is_refused(self, users, auth_client):
        admin, _, _ = users
        big = _image_bytes() + b"\0" * (2 * 1024 * 1024)
        resp = _upload(auth_client(admin), big)
        assert resp.status_code == 400
        assert "2 MB" in resp.data["errors"]["avatar"][0]

    @pytest.mark.parametrize(
        ("data", "name", "ctype"),
        [
            (b"<script>alert(1)</script>", "foto.jpg", "image/jpeg"),
            (
                b"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'/>",
                "a.svg",
                "image/svg+xml",
            ),
            (b"<html><body>hola</body></html>", "foto.png", "image/png"),
            (b"%PDF-1.4 fake", "doc.jpg", "image/jpeg"),
        ],
    )
    def test_non_images_are_refused(self, users, auth_client, data, name, ctype):
        admin, _, _ = users
        resp = _upload(auth_client(admin), data, name=name, content_type=ctype)
        assert resp.status_code == 400
        assert "JPG, PNG o WEBP" in resp.data["errors"]["avatar"][0]
        admin.refresh_from_db()
        assert not admin.avatar

    def test_gif_is_refused(self, users, auth_client):
        admin, _, _ = users
        resp = _upload(auth_client(admin), _image_bytes("GIF", mode="P"), name="a.jpg")
        assert resp.status_code == 400

    def test_polyglot_payload_does_not_survive(self, users, auth_client):
        admin, _, _ = users
        payload = _image_bytes() + b"<script>alert(1)</script>"
        resp = _upload(auth_client(admin), payload)
        assert resp.status_code == 200
        admin.refresh_from_db()
        with open(admin.avatar.path, "rb") as fh:
            assert b"<script>" not in fh.read()

    def test_decompression_bomb_is_refused(self, users, auth_client):
        admin, _, _ = users
        bomb = _image_bytes("PNG", size=(9000, 9000), mode="L")
        resp = _upload(auth_client(admin), bomb, name="b.png", content_type="image/png")
        assert resp.status_code == 400
        assert "8000" in resp.data["errors"]["avatar"][0]

    def test_missing_file_is_refused(self, users, auth_client):
        admin, _, _ = users
        resp = auth_client(admin).post(AVATAR_URL, {}, format="multipart")
        assert resp.status_code == 400

    def test_replace_and_delete_remove_the_old_file(self, users, auth_client):
        admin, _, _ = users
        client = auth_client(admin)
        _upload(client, _image_bytes())
        admin.refresh_from_db()
        first = admin.avatar.path
        _upload(client, _image_bytes("PNG"), name="b.png", content_type="image/png")
        admin.refresh_from_db()
        import os

        assert not os.path.exists(first)
        second = admin.avatar.path
        resp = client.delete(AVATAR_URL)
        assert resp.status_code == 200
        assert resp.data["avatar"] is None
        assert not os.path.exists(second)

    def test_patch_me_no_longer_changes_the_photo(self, users, auth_client):
        admin, _, _ = users
        file = SimpleUploadedFile("x.jpg", _image_bytes(), content_type="image/jpeg")
        auth_client(admin).patch(ME_URL, {"avatar": file}, format="multipart")
        admin.refresh_from_db()
        assert not admin.avatar

    def test_anonymous_is_refused(self, db):
        assert APIClient().post(AVATAR_URL, {}, format="multipart").status_code == 401

    def test_list_and_directory_show_the_photo(self, users, auth_client):
        admin, operator, _ = users
        _upload(auth_client(operator), _image_bytes())
        operator.refresh_from_db()
        for viewer in (admin, operator):
            resp = auth_client(viewer).get(USERS_URL)
            rows = resp.data["results"] if isinstance(resp.data, dict) else resp.data
            row = next(r for r in rows if r["id"] == str(operator.id))
            assert row["avatar"] == operator.avatar.url


@pytest.mark.django_db
class TestMoreDocumentTypes:
    @pytest.mark.parametrize(
        ("tipo", "doc"),
        [("PA", "AB123456"), ("PPT", "1234567"), ("PEP", "123456789012345"), ("DIE", "X12345")],
    )
    def test_valid(self, users, auth_client, tipo, doc):
        admin, _, _ = users
        resp = auth_client(admin).patch(
            ME_URL, {"documento_tipo": tipo, "documento": doc}, format="json"
        )
        assert resp.status_code == 200, resp.data
        admin.refresh_from_db()
        assert (admin.documento_tipo, admin.documento) == (tipo, doc)

    @pytest.mark.parametrize(
        ("tipo", "doc"),
        [("PA", "AB1"), ("PPT", "12A4567"), ("PEP", "12"), ("DIE", "X-12345")],
    )
    def test_invalid(self, users, auth_client, tipo, doc):
        admin, _, _ = users
        resp = auth_client(admin).patch(
            ME_URL, {"documento_tipo": tipo, "documento": doc}, format="json"
        )
        assert resp.status_code == 400
        assert "documento" in resp.data["errors"]

    def test_unknown_type_is_refused(self, users, auth_client):
        admin, _, _ = users
        resp = auth_client(admin).patch(
            ME_URL, {"documento_tipo": "XX", "documento": "123456"}, format="json"
        )
        assert resp.status_code == 400


def _valid_nit(base="900123456"):
    return f"{base}-{nit_check_digit(base)}"


@pytest.mark.django_db
class TestNit:
    def test_known_dian_nit(self):
        assert nit_check_digit("800197268") == 4

    def test_profile_accepts_and_normalizes(self, users, auth_client):
        admin, _, _ = users
        resp = auth_client(admin).patch(ME_URL, {"nit": "800.197.268-4"}, format="json")
        assert resp.status_code == 200, resp.data
        assert resp.data["nit"] == "800197268-4"

    def test_wrong_check_digit(self, users, auth_client):
        admin, _, _ = users
        resp = auth_client(admin).patch(ME_URL, {"nit": "800197268-5"}, format="json")
        assert resp.status_code == 400
        assert "verificación" in resp.data["errors"]["nit"][0]

    def test_without_check_digit(self, users, auth_client):
        admin, _, _ = users
        resp = auth_client(admin).patch(ME_URL, {"nit": "800197268"}, format="json")
        assert resp.status_code == 400
        assert "900123456-7" in resp.data["errors"]["nit"][0]

    def test_blank_is_allowed(self, users, auth_client):
        admin, _, _ = users
        assert auth_client(admin).patch(ME_URL, {"nit": ""}, format="json").status_code == 200

    def test_legacy_nit_resent_unchanged_is_kept(self, users, auth_client):
        admin, _, _ = users
        Company.objects.create(tenant=admin.tenant, owner=admin, nit="12345", nombre_legal="Vieja")
        resp = auth_client(admin).patch(
            ME_URL, {"nit": "12345", "company_direction": "Calle 1"}, format="json"
        )
        assert resp.status_code == 200, resp.data

    def test_signup_checks_the_nit(self, mailoutbox):
        base = {
            "email": "nit@test.com",
            "password": "ValidPass1!",
            "full_name": "Ana Pérez",
            "farm_name": "La Finca",
        }
        bad = APIClient().post(REGISTER_URL, {**base, "nit": "900123456-0"}, format="json")
        if nit_check_digit("900123456") == 0:
            bad = APIClient().post(REGISTER_URL, {**base, "nit": "900123456-1"}, format="json")
        assert bad.status_code == 400
        ok = APIClient().post(REGISTER_URL, {**base, "nit": _valid_nit()}, format="json")
        assert ok.status_code == 201, ok.data
        assert User.objects.filter(email="nit@test.com").exists()
