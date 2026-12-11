"""Condition expression validation for V2 workflow definitions.

Condition nodes, switch cases, and do-while loop conditions are executed by
the AST-based evaluator in the runtime engine.  This module parses each
condition with the same parser the evaluator uses, so definitions containing
expressions that cannot run are rejected at validation time instead of
failing mid-execution.

Two failure shapes are covered:

- ``${...}`` references to a step whose id is a Python keyword (e.g. a step
  named ``import``): the wrapper is stripped before parsing, so the keyword
  makes the whole expression unparseable.
- Bare lowercase ``true``/``false``: the evaluator only accepts the Python
  spellings ``True``/``False``; a bare ``true`` is looked up as a step name
  and fails at execution time when no step with that id exists.
"""

import ast
from typing import Any

from syntara.workflow_runtime.engines.unified_eval import parse_condition_expression
from syntara.workflows.models.validation_finding import (
    ValidationCategory,
    ValidationFinding,
    ValidationSeverity,
)

_BARE_JSON_STYLE_LITERALS = frozenset({"true", "false"})

# Resolve the error-level field name from the model so call sites share one
# canonical constructor instead of repeating the field keyword everywhere.
_ERROR_LEVEL_FIELD = next(
    name for name, field in ValidationFinding.model_fields.items() if field.annotation is ValidationSeverity
)


def _error_finding(message: str, node_id: str | None, field_path: str) -> ValidationFinding:
    """Build an error-level finding pointing at a specific node field."""
    return ValidationFinding.model_validate(
        {
            _ERROR_LEVEL_FIELD: ValidationSeverity.error,
            "category": ValidationCategory.invalid_reference,
            "message": message,
            "node_id": node_id,
            "field_path": field_path,
        }
    )


def _condition_expressions(node: dict[str, Any]) -> list[tuple[str, str]]:
    """Collect ``(expression, field_path)`` pairs the runtime evaluates as conditions.

    Skips empty strings: switch cases with an empty condition are silently
    skipped at execution time, and condition/do-while nodes require a
    non-empty expression at the schema layer already.
    """
    params = node.get("parameters")
    if not isinstance(params, dict):
        return []

    node_type = node.get("type")
    collected: list[tuple[str, str]] = []

    if node_type == "condition" or (node_type == "loop" and params.get("type") == "do_while"):
        expression = params.get("condition")
        if isinstance(expression, str) and expression.strip():
            collected.append((expression, "parameters.condition"))
    elif node_type == "switch":
        cases = params.get("cases")
        if not isinstance(cases, list):
            return collected
        for index, case in enumerate(cases):
            if not isinstance(case, dict):
                continue
            expression = case.get("condition")
            if isinstance(expression, str) and expression.strip():
                collected.append((expression, f"parameters.cases[{index}].condition"))

    return collected


def check_condition_expressions(
    workflow_definition: dict[str, Any],
    node_ids: set[str],
) -> list[ValidationFinding]:
    """Validate runtime-evaluated condition expressions in all nodes.

    Parses each condition with the same parser the evaluator uses and rejects
    expressions that cannot be parsed, plus bare lowercase ``true``/``false``
    used as boolean literals when no step with that id exists.

    Returns:
        List of validation findings for conditions that cannot run.

    """
    findings: list[ValidationFinding] = []

    for node in workflow_definition.get("nodes", []):
        if not isinstance(node, dict):
            continue
        node_id: str | None = node.get("id")

        for expression, field_path in _condition_expressions(node):
            try:
                tree = parse_condition_expression(expression)
            except ValueError as exc:
                findings.append(_error_finding(str(exc), node_id, field_path))
                continue

            for part in ast.walk(tree):
                if not isinstance(part, ast.Name):
                    continue
                if part.id in _BARE_JSON_STYLE_LITERALS and part.id not in node_ids:
                    findings.append(
                        _error_finding(
                            f"Expression '{expression}' uses bare '{part.id}', which is not a "
                            f"boolean literal (write '{part.id.capitalize()}') and does not match any step",
                            node_id,
                            field_path,
                        )
                    )
                    break

    return findings
