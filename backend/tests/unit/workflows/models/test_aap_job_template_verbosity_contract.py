"""Verify the generated aap_job_template verbosity schema matches the published contract.

The runtime model treats verbosity as optional so an unset value lets the job
template default apply at launch, but the published OpenAPI contract keeps
verbosity as a plain enum reference with default 0 — widening the
response-reachable type with null would break clients generated from the
spec. These tests lock the model's exported schema to the committed contract
so the two cannot drift apart silently.
"""

from pathlib import Path
from typing import Any

import yaml

from syntara.workflow_core.models import AAPJobTemplateExecutorParameters

_SHARED_SCHEMAS = (
    Path(__file__).resolve().parents[4] / "src" / "syntara" / "schemas" / "workflows" / "v2" / "shared-schemas.yaml"
)


class TestVerbosityPublishedContract:
    """Locks the exported verbosity schema to the published contract."""

    def test_unset_verbosity_is_none(self) -> None:
        """Omitting verbosity leaves the field unset rather than defaulting it to 0."""
        config = AAPJobTemplateExecutorParameters(job_template_id=1)

        assert config.verbosity is None

    def test_published_verbosity_contract_unchanged(self) -> None:
        """The exported schema keeps verbosity as an enum reference with default 0.

        Validation is more permissive than the published contract on purpose:
        the field accepts null at runtime so an unset verbosity reaches the
        launch step, but widening the response-reachable type would break
        clients generated from the contract, so the exported schema must stay
        as it was.
        """
        verbosity = AAPJobTemplateExecutorParameters.model_json_schema()["properties"]["verbosity"]

        assert verbosity == {
            "$ref": "#/$defs/AAPVerbosity",
            "description": "Job verbosity level (0-5)",
            "default": 0,
        }

    def test_generated_verbosity_schema_matches_published_contract(self) -> None:
        """The exported verbosity schema must equal the committed contract entry."""
        committed = yaml.safe_load(_SHARED_SCHEMAS.read_text(encoding="utf-8"))
        published = committed["components"]["schemas"]["AAPJobTemplateExecutorParameters"]["properties"]["verbosity"]

        generated: dict[str, Any] = AAPJobTemplateExecutorParameters.model_json_schema()["properties"]["verbosity"]

        assert generated["$ref"].endswith("AAPVerbosity")
        assert published["$ref"].endswith("AAPVerbosity")
        generated.pop("$ref")
        published.pop("$ref")

        assert generated == published
