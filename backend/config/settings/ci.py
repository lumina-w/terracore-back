"""Settings for CI: identical to `test`, but against a real PostgreSQL.

`test.py` swaps in SQLite so that a plain `pytest` on a developer machine needs
no database server. That convenience hides a class of bug: constraint
enforcement, transaction semantics and JSON field behaviour differ between
SQLite and PostgreSQL, and production runs PostgreSQL 16.

CI uses this module instead, pointed at the `postgres` service container. Local
defaults are untouched — `pytest` with no settings override still runs on SQLite.
"""

from config.settings import base
from config.settings.test import *  # noqa: F401, F403

# Undo the SQLite override from test.py. base.DATABASES reads DB_* from the
# environment, which is what the CI workflow provides.
DATABASES = base.DATABASES
