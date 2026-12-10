"""Load the technical profile from a JSON file with the API's validation (mikairo-back ADR 0017).

For the first load on a server, before Lúmina OS edits it. The file holds a
`TechnicalProfilePatch` body (`contract/catalog/v1/openapi.yaml`) and stays on
the server: it names hosts and ports, so it is never committed.
"""

import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from catalog.errors import ApiError
from catalog.models import CatalogChangeLog
from catalog.serializers import InternalTechnicalPatchSerializer
from catalog.services.catalog import update_technical_profile


class Command(BaseCommand):
    help = "Replace the technical profile fields present in a JSON file."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("path", type=Path)

    def handle(self, *args: Any, path: Path, **options: Any) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise CommandError(f"Cannot read {path}: {exc}") from exc
        serializer = InternalTechnicalPatchSerializer(data=data)
        if not serializer.is_valid():
            raise CommandError(json.dumps(serializer.errors, default=str))
        try:
            update_technical_profile(
                serializer.validated_data, actor_type=CatalogChangeLog.ActorType.SEED
            )
        except ApiError as exc:
            raise CommandError(str(exc.detail)) from exc
        self.stdout.write(f"Technical profile updated: {', '.join(sorted(data))}")
