"""drf-spectacular hooks for the served OpenAPI schema."""

INTERNAL_PATH_SEGMENT = "/internal/"


def exclude_internal_endpoints(endpoints, **kwargs):
    """Drop service-to-service integration routes from the public reference."""
    return [endpoint for endpoint in endpoints if INTERNAL_PATH_SEGMENT not in endpoint[0]]
