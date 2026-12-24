"""The web app generates its API types from `web/openapi.json`, so that file must match the API."""

import json
import os
from pathlib import Path

from fastapi import FastAPI

SCHEMA_FILE = Path(__file__).parents[2] / "web" / "openapi.json"
UPDATE = "DBX_UPDATE_OPENAPI"


def test_committed_schema_matches_the_api(app: FastAPI) -> None:
    schema = app.openapi()
    # The name and the version of the app are not a part of the contract.
    schema["info"] = {"title": "API", "version": "1"}
    if os.environ.get(UPDATE):
        SCHEMA_FILE.write_text(
            json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    committed = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))

    assert committed == schema, "The API changed: run `pnpm --dir web api:update` and commit."
