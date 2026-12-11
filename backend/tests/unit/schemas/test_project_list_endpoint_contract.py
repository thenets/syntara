"""The list-roles and list-policies operations must take a required UUID project_id.

A required path parameter can never be null. The committed specs declared
``project_id`` on the two project list operations as a ``[uuid, null]`` union,
which the client generator cannot map to a path parameter, so the generated
Python API client — and the CLI command surface built from it — silently lost
the two list operations while the tooling kept suggesting null-typed
identifiers to typed-client consumers.

These tests pin the contract in three places:

1. the live FastAPI application schema (what the API actually serves),
2. every committed spec copy (domain sub-spec, bundled, public and packaged),
3. the generated Python client and the CLI commands derived from it.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml

from tools.export_openapi import build_spec_app

_BACKEND_DIR = Path(__file__).resolve().parents[3]
_SCHEMAS_DIR = _BACKEND_DIR / "src" / "syntara" / "schemas"

_LIST_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("/projects/{project_id}/roles", "list_project_roles"),
    ("/projects/{project_id}/policies", "list_project_policies"),
)

_COMPILED_SPECS: tuple[Path, ...] = (
    _SCHEMAS_DIR / "projects" / "openapi.yaml",
    _SCHEMAS_DIR / "openapi.yaml",
    _SCHEMAS_DIR / "openapi-public.yaml",
    _SCHEMAS_DIR / "openapi-public.json",
    _BACKEND_DIR / "src" / "cli" / "orchestrator_cli" / "openapi.yaml",
)

_BUNDLED_SPECS: tuple[Path, ...] = (
    _SCHEMAS_DIR / "openapi.yaml",
    _SCHEMAS_DIR / "openapi-public.yaml",
    _SCHEMAS_DIR / "openapi-public.json",
    _BACKEND_DIR / "src" / "cli" / "orchestrator_cli" / "openapi.yaml",
)

_ENDPOINT_MODULES: tuple[tuple[str, str], ...] = (
    ("list_project_roles", "roles"),
    ("list_project_policies", "policies"),
)


def _load_spec(path: Path) -> dict[str, Any]:
    """Load a spec file as YAML or JSON depending on its extension."""
    if path.suffix == ".json":
        loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return loaded
    yaml_doc: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return yaml_doc


def _resolve_parameter(spec: dict[str, Any], param: dict[str, Any]) -> dict[str, Any]:
    """Resolve a parameter-level ``$ref`` (``#/components/parameters/...``)."""
    ref = param.get("$ref")
    if not isinstance(ref, str):
        return param
    node: Any = spec
    for part in ref.removeprefix("#/").split("/"):
        node = node[part]
    assert isinstance(node, dict), f"unresolvable parameter reference: {ref}"
    return node


def _get_get_operation(spec: dict[str, Any], path: str, operation_id: str) -> dict[str, Any]:
    """Return the GET operation declared for ``path``; fail loudly otherwise."""
    paths = spec.get("paths", {})
    assert path in paths, f"path {path} missing from spec"
    operation = paths[path].get("get")
    assert isinstance(operation, dict), f"GET {path} missing from spec"
    assert operation.get("operationId") == operation_id, f"unexpected operationId for GET {path}"
    return operation


def _project_id_param(spec: dict[str, Any], operation: dict[str, Any]) -> dict[str, Any]:
    """Return the ``project_id`` path parameter of an operation."""
    for param in operation.get("parameters", []):
        resolved = _resolve_parameter(spec, param)
        if resolved.get("name") == "project_id" and resolved.get("in") == "path":
            return resolved
    pytest.fail(f"project_id path parameter missing from {operation.get('operationId')}")


def _assert_required_uuid(param: dict[str, Any], source: str) -> None:
    """A required path parameter must be a plain UUID, never a nullable union."""
    assert param.get("required") is True, f"{source}: project_id must be required"
    schema = param.get("schema", {})
    assert "anyOf" not in schema, f"{source}: project_id must not be nullable, got schema: {schema}"
    assert schema.get("type") == "string", f"{source}: project_id must be a string"
    assert schema.get("format") == "uuid", f"{source}: project_id must be a UUID string"


def _drop_descriptions(obj: object) -> object:
    """Recursively drop description fields before comparing parameters.

    The live schema and the committed copies may place the same description at
    the parameter level or inside the schema, so text placement is not part of
    the contract under test.
    """
    if isinstance(obj, dict):
        return {k: _drop_descriptions(v) for k, v in obj.items() if k != "description"}
    if isinstance(obj, list):
        return [_drop_descriptions(item) for item in obj]
    return obj


@pytest.fixture(scope="module")
def runtime_spec() -> dict[str, Any]:
    """Generate the live OpenAPI schema from the FastAPI application."""
    app = build_spec_app()
    spec: dict[str, Any] = app.openapi()
    return spec


def test_runtime_declares_required_uuid_project_id(runtime_spec: dict[str, Any]) -> None:
    """The live application schema defines the expected shape."""
    for path, operation_id in _LIST_OPERATIONS:
        operation = _get_get_operation(runtime_spec, path, operation_id)
        _assert_required_uuid(_project_id_param(runtime_spec, operation), f"runtime {operation_id}")


def test_runtime_control_sibling_is_plain_uuid(runtime_spec: dict[str, Any]) -> None:
    """A same-router operation that was always correct stays a plain UUID."""
    operation = _get_get_operation(runtime_spec, "/projects/{project_id}/roles/{role_id}", "get_project_role")
    _assert_required_uuid(_project_id_param(runtime_spec, operation), "runtime get_project_role (control)")


def test_committed_specs_declare_required_uuid_project_id(runtime_spec: dict[str, Any]) -> None:
    """Every committed spec copy must declare the required UUID parameter."""
    for spec_path in _COMPILED_SPECS:
        spec = _load_spec(spec_path)
        for path, operation_id in _LIST_OPERATIONS:
            operation = _get_get_operation(spec, path, operation_id)
            committed_param = _project_id_param(spec, operation)
            _assert_required_uuid(committed_param, f"{spec_path.name} {operation_id}")

            # The committed parameter must match the live schema apart from
            # description placement, which the drift checker normalizes.
            live_operation = _get_get_operation(runtime_spec, path, operation_id)
            live_param = _project_id_param(runtime_spec, live_operation)
            assert _drop_descriptions(committed_param) == _drop_descriptions(live_param), (
                f"{spec_path.name} {operation_id}: committed parameter drifts from the live schema"
            )


def test_bundled_specs_match_runtime_parameters(runtime_spec: dict[str, Any]) -> None:
    """Bundled specs carry every parameter inline, so full-list drift detection applies."""
    for spec_path in _BUNDLED_SPECS:
        spec = _load_spec(spec_path)
        for path, operation_id in _LIST_OPERATIONS:
            committed_params = _get_get_operation(spec, path, operation_id).get("parameters", [])
            live_params = _get_get_operation(runtime_spec, path, operation_id).get("parameters", [])
            assert _drop_descriptions(committed_params) == _drop_descriptions(live_params), (
                f"{spec_path.name} {operation_id}: parameters drift from the live schema"
            )


def test_generated_client_builds_request_for_uuid_project_id() -> None:
    """The generated Python API client must expose the two list operations."""
    for module_name, collection in _ENDPOINT_MODULES:
        endpoint_module = importlib.import_module(f"syntara_api_client.api.projects.{module_name}")
        project_id = uuid4()
        get_kwargs = endpoint_module._get_kwargs  # generated module, request builder
        kwargs = get_kwargs(project_id=project_id)
        assert kwargs["method"] == "get", f"{module_name} must issue a GET request"
        assert kwargs["url"] == f"/projects/{project_id}/{collection}"
        for value in kwargs["params"].values():
            assert value is not None, "null must never be sent for a query parameter"


def test_cli_offers_list_commands_for_project_roles_and_policies() -> None:
    """The CLI must offer list commands taking a required project identifier."""
    commands_module = importlib.import_module("orchestrator_cli.commands")

    bundled_spec = _load_spec(_SCHEMAS_DIR / "openapi.yaml")
    groups = commands_module._build_dynamic_commands(bundled_spec)
    projects_group = groups["projects"]
    for command_name in ("list-roles", "list-policies"):
        command = projects_group.commands.get(command_name)
        assert command is not None, f"projects group is missing the {command_name} command"
        assert any(param.name == "project_id" and param.required for param in command.params), (
            f"{command_name} must take the project identifier as a required argument"
        )
