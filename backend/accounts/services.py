from rest_framework_simplejwt.tokens import RefreshToken


def blacklist_refresh_token(token_str: str) -> None:
    RefreshToken(token_str).blacklist()
