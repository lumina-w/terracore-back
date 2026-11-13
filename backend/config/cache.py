"""URL por defecto de la caché compartida (Redis).

La caché guarda los contadores de throttling de DRF, que tienen que ser los
mismos para todos los workers de gunicorn. Vive en el Redis que el stack ya
tiene para Celery, en otra base de datos: así no hay nada nuevo que configurar
en los servidores y las claves no se mezclan con las del broker ni con las de
los resultados. Además `cache.clear()` es un `FLUSHDB` de la base de la caché:
en la del broker borraría las tareas encoladas.

No lee los settings de Django ni abre conexiones: `config/settings/base.py` lo
importa mientras los settings todavía se están cargando.
"""

import json
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.core.exceptions import ImproperlyConfigured

_REDIS_SCHEMES = ("redis", "rediss")

# Redis trae 16 bases (0-15) con su `databases` por defecto. La 0 se deja al
# broker, que es la que usa todo cliente que no elige otra.
_CANDIDATE_DATABASES = range(1, 16)


def _redis_databases(url):
    """Bases de datos que nombra una URL `redis://` o `rediss://`; ninguna si la
    URL es de otra cosa (un result backend `django-db`, por ejemplo)."""
    parts = urlsplit(url)
    if parts.scheme not in _REDIS_SCHEMES:
        return set()
    # kombu la lee de la ruta y redis-py da prioridad a `?db=`: cuentan las dos.
    named = [parts.path.strip("/"), dict(parse_qsl(parts.query)).get("db")]
    try:
        return {int(database) for database in named if database} or {0}
    except ValueError:
        # Sin la URL en el mensaje: puede llevar la contraseña de Redis.
        raise ImproperlyConfigured(
            "Una URL de Redis de Celery no trae un número de base de datos válido."
        ) from None


def default_cache_url(broker_url, *other_redis_urls):
    """La URL del broker de Celery con otra base de datos.

    Mismo esquema, credenciales, host y puerto que `broker_url`, y la primera
    base de datos (desde la 1) que no usan ni el broker ni `other_redis_urls`
    (el result backend de Celery).

    Si el broker no es Redis no hay de dónde derivarla y devuelve `None`. No
    lanza: `base.py` la llama al importarse y también lo cargan los tests y CI,
    que no usan esta caché. Quien no puede arrancar sin ella es un entorno
    desplegado, y lo comprueba `require_shared_cache`.
    """
    parts = urlsplit(broker_url)
    if parts.scheme not in _REDIS_SCHEMES:
        return None
    taken = set().union(*(_redis_databases(url) for url in (broker_url, *other_redis_urls)))
    database = next(n for n in _CANDIDATE_DATABASES if n not in taken)
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if key != "db"])
    return urlunsplit((parts.scheme, parts.netloc, f"/{database}", query, ""))


def require_shared_cache(caches):
    """Exige que la caché `default` de un entorno desplegado tenga URL.

    Lo llaman `production.py` y `staging.py`. Sin `CACHE_URL` y con un broker
    que no es Redis no hay caché compartida: se rechaza el arranque en vez de
    seguir con contadores de throttling que no funcionan sin que nadie lo note.
    """
    if not caches["default"].get("LOCATION"):
        raise ImproperlyConfigured(
            "CELERY_BROKER_URL no es una URL redis:// o rediss://: define CACHE_URL "
            "con la URL de Redis de la caché compartida."
        )


class JSONCacheSerializer:
    """Serializador JSON para el backend de Redis de Django, en vez de pickle.

    El de Django guarda los valores con pickle, y leer un pickle ejecuta lo que
    traiga: cualquiera que pudiera escribir en ese Redis (sin contraseña en la
    red interna de compose) ejecutaría código en `web`. La caché solo guarda
    contadores de throttling (enteros y listas de marcas de tiempo), que caben
    en JSON. Un valor que no sea JSON falla al guardarlo, a la vista.

    Como el de Django, los enteros se guardan tal cual para que `incr` de Redis
    siga funcionando.
    """

    def dumps(self, obj):
        if type(obj) is int:
            return obj
        return json.dumps(obj).encode()

    def loads(self, data):
        try:
            return int(data)
        except ValueError:
            return json.loads(data)
