"""routines/schema.json is published for editor validation; it must match the pydantic models."""

from __future__ import annotations

import json

from openrestore.core.routines import export_schema
from tests._helpers import REPO_ROOT


def test_published_routine_schema_matches_the_models() -> None:
    published = json.loads((REPO_ROOT / "routines" / "schema.json").read_text())
    assert published == export_schema(), (
        "routines/schema.json is stale; regenerate it from export_schema()"
    )
