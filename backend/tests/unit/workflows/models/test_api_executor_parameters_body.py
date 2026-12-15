"""Tests for the APIExecutorParameters body field type handling."""

import pytest

from syntara.workflow_core.models import APIExecutorParameters


class TestAPIExecutorParametersBody:
    """Verify body accepts every shape the http_request node schema allows."""

    @pytest.mark.parametrize(
        "body",
        [
            {"key": "value"},
            [{"id": 1}, {"id": 2}],
            [1, "mixed", None],
            [],
            "raw string body",
            "${trigger.payload}",
            None,
        ],
    )
    def test_publish_time_body_shapes_accepted(self, body: object) -> None:
        """A body authored per the node JSON schema must validate."""
        config = APIExecutorParameters.model_validate(
            {
                "method": "POST",
                "url": "https://example.com/api",
                "body": body,
            }
        )
        assert config.body == body

    @pytest.mark.parametrize(
        "resolved_body",
        [
            [{"id": 1}, {"id": 2}],
            [1, "a", None],
            42,
            3.5,
            True,
        ],
    )
    def test_template_resolved_body_accepted(self, resolved_body: object) -> None:
        """A template-resolved body (list, number or boolean) must validate."""
        config = APIExecutorParameters.model_validate(
            {
                "method": "POST",
                "url": "https://example.com/api",
                "body": resolved_body,
            }
        )
        assert config.body == resolved_body

    def test_published_body_contract_unchanged(self) -> None:
        """The exported OpenAPI schema keeps body as object|string|null.

        Validation is more permissive than the published contract on purpose:
        widening the response-reachable type list would break clients generated
        from the contract, so the exported schema must stay as it was.
        """
        body_schema = APIExecutorParameters.model_json_schema()["properties"]["body"]
        assert body_schema["title"] == "Body"
        assert body_schema["anyOf"] == [
            {"additionalProperties": True, "type": "object"},
            {"type": "string"},
            {"type": "null"},
        ]
