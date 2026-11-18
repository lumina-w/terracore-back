"""The pinned redis-py must be one the installed kombu Redis transport accepts.

kombu is not pinned by Celery to an exact version, so a new kombu release can
raise its redis-py floor under a pin that used to work. kombu 5.7.0 did exactly
that (redis>=6.4.0), and the worker exited at startup with VersionMismatch
while web and every other test stayed green. No Redis server is needed here.
"""

from importlib.metadata import requires, version
from types import SimpleNamespace

from kombu.transport.redis import Channel
from packaging.requirements import Requirement


def test_installed_redis_satisfies_kombu_redis_extra():
    redis_reqs = [Requirement(r) for r in requires("kombu") or [] if Requirement(r).name == "redis"]
    assert redis_reqs, "kombu no longer declares a redis-py requirement"
    installed = version("redis")
    for req in redis_reqs:
        assert req.specifier.contains(installed, prereleases=True), (
            f"redis=={installed} is outside kombu's {req.specifier}"
        )


def test_kombu_redis_transport_builds_a_client_class():
    # Channel._get_client is where the worker hit VersionMismatch; it only
    # picks the client class, it does not open a connection.
    client_cls = Channel._get_client(SimpleNamespace(global_keyprefix=None))
    assert client_cls is not None
