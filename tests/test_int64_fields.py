"""Byte counts are declared ``int64``: a 32-bit client cannot decode them."""
import json
from pathlib import Path

import pytest

from stapel_workspaces.services import create_workspace

DOCS = Path(__file__).resolve().parent.parent / "docs"
INT64_FIELDS = (
    ("WorkspaceResponse", "storage_used_bytes"),
    ("WorkspaceResponse", "storage_limit_bytes"),
)
FIVE_GIB = 5 * 1024**3


@pytest.mark.parametrize("schema_file", ["schema.json", "schema.v2.json"])
def test_byte_fields_are_declared_int64(schema_file):
    schema = json.loads((DOCS / schema_file).read_text())
    components = schema["components"]["schemas"]
    for component, name in INT64_FIELDS:
        prop = components[component]["properties"][name]
        assert (prop["type"], prop.get("format")) == ("integer", "int64"), name


@pytest.mark.django_db
def test_limit_above_32_bits_is_serialised_as_is(authed_client, user):
    ws = create_workspace(user=user, name="Big")
    ws.storage_limit_bytes = FIVE_GIB
    ws.save(update_fields=["storage_limit_bytes"])

    detail = authed_client.get(f"/workspaces/api/workspaces/v1/{ws.id}")
    listing = authed_client.get("/workspaces/api/workspaces/v1/")

    assert detail.status_code == 200 and listing.status_code == 200
    assert detail.json()["storage_limit_bytes"] == FIVE_GIB
    row = next(w for w in listing.json()["workspaces"] if w["id"] == str(ws.id))
    assert row["storage_limit_bytes"] == FIVE_GIB
