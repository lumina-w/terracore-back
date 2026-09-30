"""Toda tarea de Celery se publica en una cola que el worker de los compose consume.

Antes el worker arrancaba con `-Q default`, pero nada fijaba la cola por defecto
de Celery, que se llama `celery`: beat y los `.delay` de `billing/tasks.py`
publicaban en `celery` y ningún worker la leía. Los cobros mensuales, el fin de
prueba y las cancelaciones programadas se encolaban y no se ejecutaban nunca.

El test calcula la cola de cada cosa que se publica con el mismo router que usa
`apply_async` (así cuenta `CELERY_TASK_DEFAULT_QUEUE`, `CELERY_TASK_ROUTES` y el
`queue` de cada tarea) y la compara con el `-Q` del worker de cada compose, leído
del YAML: no hace falta Docker. Lo que se publica:

- cada tarea registrada (las de `billing`, que se invocan con `.delay`, y las
  internas de Celery, como `celery.backend_cleanup`, que beat programa solo);
- cada entrada de `CELERY_BEAT_SCHEDULE`, con sus `options`;
- cada `queue=` explícito en una llamada de publicación del código.

Las filas de `django_celery_beat` que alguien cree a mano con su propia cola
viven en la base de producción, no en el repo: ver docs/DEPLOYMENT.md § Celery
queues.
"""

import ast
import shlex
from pathlib import Path

import pytest
import yaml
from config.celery import app
from django.conf import settings

BACKEND_DIR = Path(__file__).resolve().parents[1]
COMPOSE_FILES = ["docker-compose.yml", "docker-compose.prod.yml", "docker-compose.stg.yml"]

# Llamadas que publican una tarea o fijan su cola: `x.apply_async(queue=...)`,
# `app.send_task(..., queue=...)`, `sig.set(queue=...)`, `@shared_task(queue=...)`.
_PUBLISH_CALLS = {"apply_async", "send_task", "signature", "s", "si", "set", "shared_task", "task"}


def _command_tokens(service):
    command = service.get("command") or []
    if isinstance(command, str):
        return shlex.split(command)
    return [str(token) for token in command]


def _queues_option(tokens):
    """Valor de `-Q`/`--queues` en la línea de comando, o None si no está."""
    for index, token in enumerate(tokens):
        if token in ("-Q", "--queues"):
            return tokens[index + 1]
        if token.startswith("--queues="):
            return token.split("=", 1)[1]
        if token.startswith("-Q"):
            return token[2:]
    return None


def worker_queues(compose_name):
    """Colas que consumen, entre todos, los workers de Celery del compose."""
    compose = yaml.safe_load((BACKEND_DIR / compose_name).read_text())
    workers = {}
    for name, service in compose["services"].items():
        tokens = _command_tokens(service)
        if tokens[:1] != ["celery"] or "worker" not in tokens:
            continue
        option = _queues_option(tokens)
        if option is None:
            # Sin -Q el worker consume las colas que declara la app.
            declared = {queue.name for queue in app.conf.task_queues or ()}
            workers[name] = declared | {app.conf.task_default_queue}
        else:
            workers[name] = {queue.strip() for queue in option.split(",") if queue.strip()}
    return workers


def _route(task_name, options):
    """Cola a la que `apply_async` mandaría `task_name` con estas opciones."""
    task = app.tasks.get(task_name)
    merged = {}
    if getattr(task, "queue", None):
        merged["queue"] = task.queue
    merged.update(options)
    return app.amqp.router.route(merged, task_name, task_type=task)["queue"].name


def _explicit_queues_in_code():
    """(archivo:línea, cola) de cada `queue=` en una llamada de publicación.

    Recorre solo los paquetes del proyecto (carpetas de `backend/` con
    `__init__.py`), sin los tests: un virtualenv dentro de `backend/` no entra.
    """
    for package in sorted(BACKEND_DIR.iterdir()):
        if package.name == "tests" or not (package / "__init__.py").is_file():
            continue
        for path in sorted(package.rglob("*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
                if name not in _PUBLISH_CALLS:
                    continue
                for keyword in node.keywords:
                    if keyword.arg != "queue":
                        continue
                    where = f"{path.relative_to(BACKEND_DIR)}:{node.lineno}"
                    value = keyword.value
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        yield where, value.value
                    else:
                        # Una cola calculada no se puede comprobar aquí.
                        yield where, f"<no literal: {ast.unparse(value)}>"


def published_queues():
    """(origen, cola) de todo lo que el proyecto publica en el broker."""
    app.loader.import_default_modules()
    for task_name in sorted(app.tasks):
        yield f"tarea {task_name}", _route(task_name, {})
    for entry_name, entry in settings.CELERY_BEAT_SCHEDULE.items():
        origin = f"CELERY_BEAT_SCHEDULE[{entry_name!r}] ({entry['task']})"
        yield origin, _route(entry["task"], dict(entry.get("options") or {}))
    yield from _explicit_queues_in_code()


@pytest.mark.parametrize("compose_name", COMPOSE_FILES)
def test_every_published_task_goes_to_a_queue_the_worker_consumes(compose_name):
    workers = worker_queues(compose_name)
    assert workers, f"{compose_name} no tiene un servicio `celery ... worker`"
    consumed = set().union(*workers.values())
    published = list(published_queues())
    # Que el recorrido de verdad encontró las tareas de billing: sin ellas el
    # test pasaría sin revisar nada.
    origins = {origin for origin, _ in published}
    for task_name in (
        "billing.tasks.charge_monthly_subscriptions",
        "billing.tasks.charge_single_tenant",
        "billing.tasks.process_expired_trial",
    ):
        assert f"tarea {task_name}" in origins

    unconsumed = [
        f"{origin} -> cola {queue!r}" for origin, queue in published if queue not in consumed
    ]

    assert unconsumed == [], (
        f"{compose_name}: el worker ({', '.join(sorted(workers))}) consume "
        f"{sorted(consumed)}, pero esto va a otra cola y nunca se ejecuta: {unconsumed}"
    )
