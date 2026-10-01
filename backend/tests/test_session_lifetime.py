from datetime import timedelta

from django.conf import settings


def test_session_survives_at_least_24_hours():
    jwt = settings.SIMPLE_JWT
    assert jwt["ACCESS_TOKEN_LIFETIME"] >= timedelta(hours=24)
    assert jwt["REFRESH_TOKEN_LIFETIME"] >= jwt["ACCESS_TOKEN_LIFETIME"]
    assert jwt["ROTATE_REFRESH_TOKENS"] is True
    assert jwt["BLACKLIST_AFTER_ROTATION"] is True
