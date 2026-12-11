"""Unit tests for eager approval cleanup on branches an ANY gate detaches.

Reproduces a two-approval fan-in: both gates await a decision, the first is
decided, and the ANY-strategy join releases without waiting for the second
gate. The superseded gate's pending approval must be expired — and its
waiting Temporal activity failed — as soon as the gate fires, instead of
staying pending (and decidable through the API) for the rest of its decision
window.
"""

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from syntara.workflow_core.graph import WorkflowGraph
from syntara.workflow_core.graph_backend import InMemoryGraphBackend
from syntara.workflow_core.models import ActivityName
from syntara.workflow_core.utils.namespace_resolver import NamespaceResolver
from syntara.workflow_runtime.engines.temporal.dynamic_workflow import OrchestratorWorkflow
from tests.unit.workflows.workflow_engine.conftest import init_workflow_runtime

_EXPIRE_TASK_PREFIX = "expire-superseded-approval:"


@pytest.fixture(autouse=True)
def mock_workflow() -> Generator[MagicMock]:
    """Mock the Temporal workflow module in every module under test."""
    mock_logger = MagicMock()
    with (
        patch("syntara.workflow_runtime.engines.temporal.dynamic_workflow.workflow") as mock_wf,
        patch("syntara.workflow_runtime.engines.temporal.converge_mixin.workflow", mock_wf),
        patch("syntara.workflow_runtime.engines.temporal.approval_mixin.workflow", mock_wf),
    ):
        mock_wf.logger = mock_logger
        mock_wf.info.return_value = MagicMock(workflow_id="test-wf-id", run_id="test-run-id")
        mock_wf.patched.return_value = True
        mock_wf.execute_activity = AsyncMock(return_value={"expired_count": 1})
        mock_wf.execute_local_activity = AsyncMock(return_value=None)
        yield mock_wf


def _make_workflow(execution_id: str = "exec-123") -> OrchestratorWorkflow:
    """Create an OrchestratorWorkflow with initialized state, bypassing __init__."""
    wf = OrchestratorWorkflow.__new__(OrchestratorWorkflow)
    wf.execution_id = execution_id
    wf.resolver = NamespaceResolver()
    wf.skipped_nodes = set()
    wf.failed_nodes = {}
    wf.node_inputs = {}
    wf.node_control_data = {}
    wf.loop_state = {}
    wf.loop_body_map = {}
    wf.loop_iteration_results = {}
    wf._timeout_tasks = {}
    wf._timed_out_converge_nodes = set()
    wf._detached_nodes = set()
    wf._active_ep_nodes = set()
    wf._converge_branch_nodes = {}
    wf._secret_values = set()
    init_workflow_runtime(wf)
    wf.pre_resolved_outputs = {}
    wf.stop_after_nodes = set()
    return wf


def _build_two_gate_graph(second_branch_type: str = "approval") -> WorkflowGraph:
    """Build trigger -> [gate_a + branch_b] -> join (any, n=1) -> gate_c."""
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("gate_a", {"id": "gate_a", "type": "approval", "parameters": {}})
    backend.add_node("branch_b", {"id": "branch_b", "type": second_branch_type, "parameters": {}})
    backend.add_node("join", {"id": "join", "type": "converge", "parameters": {"strategy": "any", "n_required": 1}})
    backend.add_node("gate_c", {"id": "gate_c", "type": "script_python", "parameters": {}})
    backend.add_edge("trigger", "gate_a", None)
    backend.add_edge("trigger", "branch_b", None)
    backend.add_edge("gate_a", "join", None)
    backend.add_edge("branch_b", "join", None)
    backend.add_edge("join", "gate_c", None)
    return WorkflowGraph(backend)


def _pending_with_branch_b_in_flight() -> dict[str, asyncio.Task[Any]]:
    """Pending-task map with branch_b still awaiting its decision."""
    return {"branch_b": MagicMock()}


def _fire_gate_with_first_branch_decided(wf: OrchestratorWorkflow, graph: WorkflowGraph) -> bool:
    """Run the converge gate check as if gate_a's completion reached the join."""
    pending = _pending_with_branch_b_in_flight()
    is_loop_iterate = False
    return wf._should_skip_successor(graph.get_node("join"), "gate_a", is_loop_iterate, pending, graph)


def _expire_calls(mock_workflow: MagicMock) -> list[Any]:
    return [
        c
        for c in mock_workflow.execute_activity.await_args_list
        if c.args and c.args[0] == ActivityName.EXPIRE_APPROVAL
    ]


async def test_any_gate_expires_superseded_branch_approval_on_fire(mock_workflow: MagicMock) -> None:
    """The detached gate's approval is expired immediately, scoped to that node only."""
    wf = _make_workflow()
    graph = _build_two_gate_graph()
    wf._build_converge_branch_nodes_index(graph)
    # gate_a has been decided; branch_b is still awaiting its decision.
    wf.resolver.set_namespace("gate_a", {"status": "completed", "decision": "approved"})

    should_skip = _fire_gate_with_first_branch_decided(wf, graph)

    assert should_skip is False
    assert "branch_b" in wf._detached_nodes
    cleanup_tasks = [t for key, t in wf._timeout_tasks.items() if key.startswith(_EXPIRE_TASK_PREFIX)]
    assert cleanup_tasks, "gate fired without scheduling expiry for the superseded approval"
    await asyncio.gather(*cleanup_tasks)

    calls = _expire_calls(mock_workflow)
    assert len(calls) == 1
    assert calls[0].kwargs["args"] == ["exec-123", "branch_b"]
    assert calls[0].kwargs["activity_id"] == "__internal__expire_superseded_join_branch_b"

    fail_calls = mock_workflow.execute_local_activity.await_args_list
    assert len(fail_calls) == 1
    assert fail_calls[0].kwargs["args"] == ["test-wf-id", "test-run-id", "branch_b"]
    assert fail_calls[0].kwargs["activity_id"] == "__internal__fail_detached_join_branch_b"


async def test_superseded_expiry_keeps_the_firing_iterations_activity_id(mock_workflow: MagicMock) -> None:
    """A detached loop-body approval is failed under the ID it was scheduled with.

    Loop control data may advance between the gate firing and the cleanup
    running; the approval request and its Temporal activity belong to the
    iteration the branch was scheduled in.
    """
    wf = _make_workflow()
    graph = _build_two_gate_graph()
    wf._build_converge_branch_nodes_index(graph)
    wf.loop_body_map["branch_b"] = "loop"
    wf.node_control_data["loop"] = {"current_index": 2, "next_port": "iterate"}
    wf.resolver.set_namespace("gate_a", {"status": "completed", "decision": "approved"})

    _fire_gate_with_first_branch_decided(wf, graph)

    cleanup_tasks = [t for key, t in wf._timeout_tasks.items() if key.startswith(_EXPIRE_TASK_PREFIX)]
    assert cleanup_tasks, "gate fired without scheduling expiry for the superseded approval"
    # The loop iterates again before the cleanup gets to run.
    wf.node_control_data["loop"]["current_index"] = 5
    await asyncio.gather(*cleanup_tasks)

    calls = _expire_calls(mock_workflow)
    assert len(calls) == 1
    assert calls[0].kwargs["args"] == ["exec-123", "branch_b"]
    fail_calls = mock_workflow.execute_local_activity.await_args_list
    assert len(fail_calls) == 1
    assert fail_calls[0].kwargs["args"] == ["test-wf-id", "test-run-id", "branch_b_iter_2"]
    assert fail_calls[0].kwargs["activity_id"] == "__internal__fail_detached_join_branch_b_iter_2"


def test_superseded_branch_detachment_without_patch_schedules_no_expiry(mock_workflow: MagicMock) -> None:
    """Pre-patch histories keep the old behavior: detach, but schedule nothing."""
    mock_workflow.patched.return_value = False
    wf = _make_workflow()
    graph = _build_two_gate_graph()
    wf._build_converge_branch_nodes_index(graph)
    wf.resolver.set_namespace("gate_a", {"status": "completed", "decision": "approved"})

    should_skip = _fire_gate_with_first_branch_decided(wf, graph)

    assert should_skip is False
    assert "branch_b" in wf._detached_nodes
    assert not [key for key in wf._timeout_tasks if key.startswith(_EXPIRE_TASK_PREFIX)]
    assert _expire_calls(mock_workflow) == []
    mock_workflow.execute_local_activity.assert_not_called()


def test_superseded_non_approval_branch_gets_no_expiry(mock_workflow: MagicMock) -> None:
    """A detached script branch has no approval request, so nothing is scheduled."""
    wf = _make_workflow()
    graph = _build_two_gate_graph(second_branch_type="script_python")
    wf._build_converge_branch_nodes_index(graph)
    wf.resolver.set_namespace("gate_a", {"status": "completed", "decision": "approved"})

    should_skip = _fire_gate_with_first_branch_decided(wf, graph)

    assert should_skip is False
    assert "branch_b" in wf._detached_nodes
    assert not [key for key in wf._timeout_tasks if key.startswith(_EXPIRE_TASK_PREFIX)]
    assert _expire_calls(mock_workflow) == []
    mock_workflow.execute_local_activity.assert_not_called()
