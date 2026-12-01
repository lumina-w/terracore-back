REFRESH_COOKIE = "tc_refresh"


def refresh_of(response):
    """The refresh token a token response sets as its HttpOnly cookie."""
    return response.cookies[REFRESH_COOKIE].value


def tokens_of(response):
    """A token response as the pair it used to carry in its body."""
    return {**response.data, "refresh": refresh_of(response)}
