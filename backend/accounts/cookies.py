"""Refresh token transport: an HttpOnly cookie the frontend JavaScript cannot read.

The frontend and the API share one origin in every environment (nginx serves the SPA and
proxies /api/v1/, Vite proxies it locally), so the cookie is SameSite=Strict and scoped to
the auth endpoints. A cookie-authenticated refresh or logout also needs the custom header
below: a cross-site form cannot set it and CORS only lets the configured origins send it.
"""

from django.conf import settings

REFRESH_HEADER = "HTTP_X_TERRACORE_AUTH"
REFRESH_HEADER_VALUE = "1"


def _cookie_name():
    return settings.REFRESH_COOKIE["NAME"]


def set_refresh_cookie(response, refresh):
    conf = settings.REFRESH_COOKIE
    response.set_cookie(
        conf["NAME"],
        refresh,
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        path=conf["PATH"],
        secure=conf["SECURE"],
        httponly=True,
        samesite=conf["SAMESITE"],
    )
    return response


def clear_refresh_cookie(response):
    conf = settings.REFRESH_COOKIE
    response.delete_cookie(conf["NAME"], path=conf["PATH"], samesite=conf["SAMESITE"])
    return response


def move_refresh_to_cookie(response):
    """Take `refresh` out of a token response body and send it as the cookie."""
    data = getattr(response, "data", None)
    if isinstance(data, dict) and data.get("refresh"):
        refresh = data.pop("refresh")
        set_refresh_cookie(response, refresh)
    return response


def refresh_from_request(request):
    """The refresh token of a refresh or logout call, and whether it came from the cookie.

    A token in the body is still accepted so a device signed in before this change can move
    its stored token to the cookie once.
    """
    data = request.data if isinstance(request.data, dict) else {}
    token = data.get("refresh")
    if isinstance(token, str) and token:
        return token, False
    token = request.COOKIES.get(_cookie_name())
    return (token or None), True


def has_refresh_header(request):
    return request.META.get(REFRESH_HEADER) == REFRESH_HEADER_VALUE
