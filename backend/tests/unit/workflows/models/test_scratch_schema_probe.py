"""Verify the generated http_request body schema matches the published contract.

The runtime model validates more body shapes than the API contract advertises:
the published schema keeps ``body`` as object|string|null so widening the
response-reachable type list does not break clients generated from the spec.
This locks the model's exported schema to the committed sub-spec so the two
cannot drift apart silently.
"""

from pathlib import Path

import yaml

from syntara.workflow_core.models import APIExecutorParameters

_SHARED_SCHEMAS = (
    Path(__file__).resolve().parents[4] / "src" / "syntara" / "schemas" / "workflows" / "v2" / "shared-schemas.yaml"
)


def test_generated_body_schema_matches_published_contract() -> None:
    """The exported body schema must equal the committed contract entry."""
    committed = yaml.safe_load(_SHARED_SCHEMAS.read_text(encoding="utf-8"))
    published_body = committed["components"]["schemas"]["APIExecutorParameters"]["properties"]["body"]

    generated_body = APIExecutorParameters.model_json_schema()["properties"]["body"]
    # The standalone JSON schema carries default: null; the exported OpenAPI
    # spec does not (FastAPI drops null defaults), so drop it before comparing.
    generated_body.pop("default", None)

    assert generated_body == published_body
