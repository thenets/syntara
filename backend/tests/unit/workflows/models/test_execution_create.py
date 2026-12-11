"""Unit tests for the ExecutionCreate request schema."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from syntara.workflows.models.execution import ExecutionCreate


def test_trigger_node_id_defaults_to_none_when_omitted() -> None:
    """The trigger_node_id request field is optional and defaults to None."""
    request = ExecutionCreate(workflow_id=uuid4(), input_data={})

    assert request.trigger_node_id is None


def test_trigger_node_id_accepts_explicit_value() -> None:
    request = ExecutionCreate(workflow_id=uuid4(), input_data={}, trigger_node_id="trigger_1")

    assert request.trigger_node_id == "trigger_1"


def test_trigger_node_id_missing_field_not_required_for_validation() -> None:
    """The schema must validate without trigger_node_id, mirroring POST /executions."""
    request = ExecutionCreate.model_validate({"workflow_id": str(uuid4())})

    assert request.trigger_node_id is None


def test_missing_workflow_id_still_rejected() -> None:
    with pytest.raises(ValidationError):
        ExecutionCreate.model_validate({"trigger_node_id": "trigger_1"})
