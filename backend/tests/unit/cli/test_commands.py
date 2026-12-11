"""Unit tests for query-parameter handling in orchestrator_cli.commands.

Array query parameters (OpenAPI ``type: array``) must be collected as repeated
``--param value`` options and forwarded to the generated API client as a list,
so the client emits one query-string key per value instead of dropping the
earlier repetitions or stringifying the last one.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
from orchestrator_cli.commands import _build_click_command, _parse_endpoints


@dataclasses.dataclass
class _StatusCode:
    value: int


@dataclasses.dataclass
class _MockResponse:
    status_code: _StatusCode
    is_success: bool
    content: bytes = b"{}"
    parsed: object = None


def _spec_with_query_param(schema: dict[str, Any]) -> dict[str, Any]:
    """Build a minimal OpenAPI spec with a single query parameter."""
    return {
        "paths": {
            "/widgets/batch": {
                "get": {
                    "summary": "Get widgets (batch)",
                    "operationId": "get_widgets_batch",
                    "tags": ["Widgets"],
                    "parameters": [
                        {
                            "name": "widget_ids",
                            "in": "query",
                            "required": True,
                            "schema": schema,
                            "description": "Widget IDs to fetch",
                        }
                    ],
                }
            }
        }
    }


def _invoke_and_get_api_kwargs(schema: dict[str, Any], args: list[str]) -> dict[str, Any]:
    """Build the CLI command for the spec and return the kwargs passed to the client."""
    spec = _spec_with_query_param(schema)
    ep = _parse_endpoints(spec)["widgets"][0]
    cmd = _build_click_command(ep, "widgets", "get_widgets_batch", spec)

    ep_mod = MagicMock()
    ep_mod.sync_detailed.return_value = _MockResponse(_StatusCode(200), is_success=True)

    with (
        patch("orchestrator_cli.commands._create_client", return_value=MagicMock()),
        patch("orchestrator_cli.commands.importlib.import_module", return_value=ep_mod),
    ):
        result = CliRunner().invoke(
            cmd,
            args,
            obj={"base_url": "http://localhost:8000", "token": "tok"},
        )

    assert result.exit_code == 0, result.output
    assert ep_mod.sync_detailed.call_count == 1
    api_kwargs: dict[str, Any] = ep_mod.sync_detailed.call_args.kwargs
    return api_kwargs


def test_array_query_param_sends_repeated_values_as_list() -> None:
    """Repeated --widget-ids options must all reach the API client as a list."""
    schema = {"type": "array", "items": {"type": "string", "format": "uuid"}}
    kwargs = _invoke_and_get_api_kwargs(
        schema,
        [
            "--widget-ids",
            "11111111-1111-1111-1111-111111111111",
            "--widget-ids",
            "22222222-2222-2222-2222-222222222222",
        ],
    )
    assert kwargs["widget_ids"] == [
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
    ]


def test_array_query_param_under_anyof_sends_repeated_values_as_list() -> None:
    """Arrays declared under anyOf must behave like direct array schemas."""
    schema = {"anyOf": [{"type": "null"}, {"type": "array", "items": {"type": "integer"}}]}
    kwargs = _invoke_and_get_api_kwargs(schema, ["--widget-ids", "1", "--widget-ids", "2"])
    assert kwargs["widget_ids"] == [1, 2]


def test_scalar_query_param_sends_single_value() -> None:
    """Non-array query params keep their single-value behaviour."""
    schema = {"type": "integer"}
    kwargs = _invoke_and_get_api_kwargs(schema, ["--widget-ids", "5"])
    assert kwargs["widget_ids"] == 5
    assert "widget_ids" in kwargs


def test_omitted_array_query_param_is_not_sent() -> None:
    """An array option with no values given must not appear in the client kwargs."""
    schema = {"type": "array", "items": {"type": "string"}}
    kwargs = _invoke_and_get_api_kwargs(schema, [])
    assert "widget_ids" not in kwargs
