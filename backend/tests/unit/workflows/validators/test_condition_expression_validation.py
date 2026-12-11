"""Definition-time validation of condition expressions.

Condition nodes, switch cases, and do-while loop conditions are executed by
the AST-based evaluator in the runtime engine. These tests pin the
definition-time checks that reject expressions the evaluator cannot run.
"""

from typing import Any

import pytest

from syntara.core.exceptions import SafeValueError
from syntara.workflows.models.validation_finding import ValidationCategory, ValidationFinding
from syntara.workflows.validators.workflow_definition import WorkflowValidator


def _definition(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a schema-valid workflow chaining the given nodes from the trigger."""
    edges: list[dict[str, Any]] = []
    source = "t1"
    for node in nodes:
        edges.append({"from": source, "to": node["id"]})
        source = node["id"]
    return {
        "schema_version": "2.1.0",
        "name": "condition-expression-validation",
        "triggers": [{"id": "t1", "type": "manual_trigger", "parameters": {}}],
        "nodes": nodes,
        "edges": edges,
    }


def _script_node(node_id: str) -> dict[str, Any]:
    return {"id": node_id, "type": "script_python", "parameters": {"code": "print(1)"}}


def _condition_node(node_id: str, condition: str) -> dict[str, Any]:
    return {"id": node_id, "type": "condition", "parameters": {"condition": condition}}


def _switch_node(node_id: str, conditions: list[str]) -> dict[str, Any]:
    cases = [
        {"port": f"case_{index}", "label": f"case {index}", "condition": condition}
        for index, condition in enumerate(conditions)
    ]
    return {"id": node_id, "type": "switch", "parameters": {"cases": cases}}


def _do_while_node(node_id: str, condition: str) -> dict[str, Any]:
    return {"id": node_id, "type": "loop", "parameters": {"type": "do_while", "condition": condition}}


def _findings_for(result_findings: list[ValidationFinding], node_id: str) -> list[ValidationFinding]:
    return [f for f in result_findings if f.node_id == node_id]


# ---------------------------------------------------------------------------
# Python-keyword step ids: the evaluator cannot parse them as names
# ---------------------------------------------------------------------------
def test_condition_referencing_python_keyword_step_is_rejected() -> None:
    definition = _definition(
        [
            _script_node("import"),
            _condition_node("check", "${import.status} == 'done'"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert not result.is_valid
    matches = [f for f in _findings_for(result.findings, "check") if f.category == ValidationCategory.invalid_reference]
    assert matches
    assert "Invalid expression syntax" in matches[0].message
    assert "${import.status} == 'done'" in matches[0].message
    assert matches[0].field_path == "parameters.condition"


def test_keyword_condition_rejected_by_publish_validation() -> None:
    definition = _definition(
        [
            _script_node("import"),
            _condition_node("check", "${import.status} == 'done'"),
        ]
    )
    with pytest.raises(SafeValueError, match="Invalid expression syntax"):
        WorkflowValidator().validate_workflow_definition(definition)


def test_do_while_condition_referencing_keyword_step_is_rejected() -> None:
    definition = _definition(
        [
            _script_node("import"),
            _do_while_node("loop_until", "${import.status} != 'done'"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert not result.is_valid
    matches = _findings_for(result.findings, "loop_until")
    assert matches
    assert "Invalid expression syntax" in matches[0].message


# ---------------------------------------------------------------------------
# Bare lowercase true/false: not boolean literals for the evaluator
# ---------------------------------------------------------------------------
def test_condition_with_bare_lowercase_true_is_rejected() -> None:
    definition = _definition(
        [
            _script_node("check_status"),
            _condition_node("branch", "${check_status.should_continue} == true"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert not result.is_valid
    matches = [
        f for f in _findings_for(result.findings, "branch") if f.category == ValidationCategory.invalid_reference
    ]
    assert matches
    assert "'true'" in matches[0].message
    assert matches[0].field_path == "parameters.condition"


def test_do_while_condition_with_bare_lowercase_false_is_rejected() -> None:
    definition = _definition(
        [
            _script_node("check_status"),
            _do_while_node("loop_until", "${check_status.should_continue} == false"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert not result.is_valid
    matches = _findings_for(result.findings, "loop_until")
    assert matches
    assert "'false'" in matches[0].message


def test_switch_case_condition_with_bare_lowercase_true_is_rejected() -> None:
    definition = _definition(
        [
            _script_node("check_status"),
            _switch_node("router", ["${check_status.state} == true"]),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert not result.is_valid
    matches = _findings_for(result.findings, "router")
    assert matches
    assert "'true'" in matches[0].message
    assert matches[0].field_path == "parameters.cases[0].condition"


# ---------------------------------------------------------------------------
# Valid shapes stay valid
# ---------------------------------------------------------------------------
def test_python_boolean_literals_in_condition_are_accepted() -> None:
    definition = _definition(
        [
            _script_node("check_status"),
            _condition_node("branch", "${check_status.should_continue} == True"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert result.is_valid
    assert result.findings == []


def test_bare_true_as_real_step_reference_is_accepted() -> None:
    definition = _definition(
        [
            _script_node("true"),
            _condition_node("branch", "${true} == 'yes'"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert result.is_valid
    assert result.findings == []


def test_operator_style_condition_produces_no_findings() -> None:
    definition = _definition(
        [
            _script_node("check_status"),
            _condition_node("branch", "${check_status.state} exists and not (${check_status.count} > 5)"),
        ]
    )
    result = WorkflowValidator().collect_findings(definition)
    assert result.is_valid
    assert result.findings == []
