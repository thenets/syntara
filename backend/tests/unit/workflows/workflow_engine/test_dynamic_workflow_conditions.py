"""Unit tests for OrchestratorWorkflow condition routing and skip propagation (task 6.3).

Tests cover:
- Condition routing (true/false branches)
- Skip propagation (non-taken branch nodes marked skipped)
- Skip marks made inside a loop body are scoped to a single iteration
"""

import asyncio
from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from syntara.workflow_core.graph import WorkflowGraph
from syntara.workflow_core.graph_backend import InMemoryGraphBackend
from syntara.workflow_core.utils.namespace_resolver import NamespaceResolver
from syntara.workflow_runtime.engines.temporal.dynamic_workflow import OrchestratorWorkflow
from tests.unit.workflows.workflow_engine.conftest import init_workflow_runtime


@pytest.fixture(autouse=True)
def _mock_temporal_workflow() -> Generator[MagicMock]:
    """Mock the Temporal workflow module to avoid 'Not in workflow event loop' errors."""
    mock_logger = MagicMock()
    with patch("syntara.workflow_runtime.engines.temporal.dynamic_workflow.workflow") as mock_wf:
        mock_wf.logger = mock_logger
        mock_wf.info.return_value = MagicMock(workflow_id="test-wf-id")
        yield mock_wf


def _make_workflow(
    skipped_nodes: set[str] | None = None,
    failed_nodes: dict[str, str] | None = None,
    resolver: NamespaceResolver | None = None,
) -> OrchestratorWorkflow:
    """Create an OrchestratorWorkflow with initialized state, bypassing __init__."""
    wf = OrchestratorWorkflow.__new__(OrchestratorWorkflow)
    wf.skipped_nodes = skipped_nodes if skipped_nodes is not None else set()
    wf.failed_nodes = failed_nodes if failed_nodes is not None else {}
    wf.resolver = resolver if resolver is not None else NamespaceResolver()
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
    init_workflow_runtime(wf)
    wf.pre_resolved_outputs = {}
    wf.stop_after_nodes = set()
    return wf


def _build_condition_graph() -> WorkflowGraph:
    """Build: trigger -> condition -> (true: true_branch, false: false_branch)."""
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("cond", {"id": "cond", "type": "condition", "parameters": {"expr": "true"}})
    backend.add_node("true_branch", {"id": "true_branch", "type": "script_python", "parameters": {}})
    backend.add_node("false_branch", {"id": "false_branch", "type": "script_python", "parameters": {}})
    backend.add_edge("trigger", "cond", None)
    backend.add_edge("cond", "true_branch", {"from_port": "true"})
    backend.add_edge("cond", "false_branch", {"from_port": "false"})
    return WorkflowGraph(backend)


def _build_condition_with_downstream_graph() -> WorkflowGraph:
    """Build: trigger -> condition -> (true: A -> C, false: B -> D)."""
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("cond", {"id": "cond", "type": "condition", "parameters": {"expr": "true"}})
    backend.add_node("true_node", {"id": "true_node", "type": "script_python", "parameters": {}})
    backend.add_node("false_node", {"id": "false_node", "type": "script_python", "parameters": {}})
    backend.add_node("true_downstream", {"id": "true_downstream", "type": "script_python", "parameters": {}})
    backend.add_node("false_downstream", {"id": "false_downstream", "type": "script_python", "parameters": {}})
    backend.add_edge("trigger", "cond", None)
    backend.add_edge("cond", "true_node", {"from_port": "true"})
    backend.add_edge("cond", "false_node", {"from_port": "false"})
    backend.add_edge("true_node", "true_downstream", None)
    backend.add_edge("false_node", "false_downstream", None)
    return WorkflowGraph(backend)


def _build_shared_successor_graph(node_type: str, port_a: str, port_b: str) -> WorkflowGraph:
    """Build: trigger -> branch_node -> (port_a AND port_b both -> shared) -> shared_downstream.

    Both outgoing ports of the branch node are wired to the *same* successor,
    mirroring a workflow where a user connects both the approved and rejected
    branches of an approval node to one target.
    """
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("branch_node", {"id": "branch_node", "type": node_type, "parameters": {}})
    backend.add_node("shared", {"id": "shared", "type": "script", "parameters": {}})
    backend.add_node("shared_downstream", {"id": "shared_downstream", "type": "script", "parameters": {}})
    backend.add_edge("trigger", "branch_node", None)
    backend.add_edge("branch_node", "shared", {"from_port": port_a})
    backend.add_edge("branch_node", "shared", {"from_port": port_b})
    backend.add_edge("shared", "shared_downstream", None)
    return WorkflowGraph(backend)


def _build_linear_graph() -> WorkflowGraph:
    """Build: trigger -> node_a -> node_b (linear chain)."""
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("node_a", {"id": "node_a", "type": "script_python", "parameters": {}})
    backend.add_node("node_b", {"id": "node_b", "type": "script_python", "parameters": {}})
    backend.add_edge("trigger", "node_a", None)
    backend.add_edge("node_a", "node_b", None)
    return WorkflowGraph(backend)


def _run_schedule_successors(
    wf: OrchestratorWorkflow,
    completed_node_id: str,
    graph: WorkflowGraph,
    pending: dict[str, asyncio.Task[Any]],
) -> None:
    """Run _schedule_successors in a fresh event loop, cleaning up tasks after."""
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(wf._schedule_successors(completed_node_id, graph, pending))
    finally:
        for task in pending.values():
            task.cancel()
        loop.close()


# ---------------------------------------------------------------------------
# Tests: Condition routing
# ---------------------------------------------------------------------------


class TestConditionRouting:
    """Test condition node routes to true/false branches based on control data."""

    def test_true_branch_successor_scheduled(self) -> None:
        """When condition routes to 'true', only true_branch is scheduled."""
        wf = _make_workflow()
        graph = _build_condition_graph()
        wf.resolver.set_namespace("trigger", {})
        wf.resolver.set_namespace("cond", {"result": True})
        wf.node_control_data["cond"] = {"next_port": "true"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        assert "true_branch" in pending
        assert "false_branch" not in pending

    def test_false_branch_successor_scheduled(self) -> None:
        """When condition routes to 'false', only false_branch is scheduled."""
        wf = _make_workflow()
        graph = _build_condition_graph()
        wf.resolver.set_namespace("trigger", {})
        wf.resolver.set_namespace("cond", {"result": False})
        wf.node_control_data["cond"] = {"next_port": "false"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        assert "false_branch" in pending
        assert "true_branch" not in pending

    def test_non_taken_branch_marked_skipped(self) -> None:
        """The non-taken branch node should be marked as skipped."""
        wf = _make_workflow()
        graph = _build_condition_graph()
        wf.resolver.set_namespace("trigger", {})
        wf.resolver.set_namespace("cond", {"result": True})
        wf.node_control_data["cond"] = {"next_port": "true"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        assert "false_branch" in wf.skipped_nodes


# ---------------------------------------------------------------------------
# Tests: Skip propagation
# ---------------------------------------------------------------------------


class TestSkipPropagation:
    """Test that skipping propagates downstream through non-taken branches."""

    def test_downstream_of_skipped_branch_also_skipped(self) -> None:
        """Nodes downstream of a non-taken branch should also be skipped."""
        wf = _make_workflow()
        graph = _build_condition_with_downstream_graph()
        wf.resolver.set_namespace("trigger", {})
        wf.resolver.set_namespace("cond", {"result": True})
        wf.node_control_data["cond"] = {"next_port": "true"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        assert "false_node" in wf.skipped_nodes
        assert "false_downstream" in wf.skipped_nodes

    def test_taken_branch_downstream_not_skipped(self) -> None:
        """Nodes on the taken branch should NOT be skipped."""
        wf = _make_workflow()
        graph = _build_condition_with_downstream_graph()
        wf.resolver.set_namespace("trigger", {})
        wf.resolver.set_namespace("cond", {"result": True})
        wf.node_control_data["cond"] = {"next_port": "true"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        assert "true_node" not in wf.skipped_nodes
        assert "true_downstream" not in wf.skipped_nodes

    def test_mark_downstream_propagates_through_chain(self) -> None:
        """_mark_downstream_as_skipped propagates through a multi-node chain."""
        wf = _make_workflow()
        graph = _build_linear_graph()
        wf.skipped_nodes.add("node_a")

        wf._mark_downstream_as_skipped("node_a", graph)

        assert "node_b" in wf.skipped_nodes


# ---------------------------------------------------------------------------
# Tests: Shared successor across both branches
# ---------------------------------------------------------------------------


class TestSharedSuccessorAcrossBranches:
    """A successor wired to both branch ports must run exactly once either way.

    The workflow designer allows connecting both outputs of a condition,
    approval, or switch node to the same target node. Whichever branch is
    taken, that shared successor (and anything downstream of it) must still
    be scheduled rather than skipped.
    """

    @pytest.mark.parametrize(
        ("node_type", "port_a", "port_b", "taken_port"),
        [
            ("condition", "true", "false", "true"),
            ("condition", "true", "false", "false"),
            ("approval", "approved", "rejected", "approved"),
            ("approval", "approved", "rejected", "rejected"),
            ("switch", "case_a", "case_b", "case_a"),
            ("switch", "case_a", "case_b", "case_b"),
        ],
    )
    def test_shared_successor_not_skipped_for_either_decision(
        self, node_type: str, port_a: str, port_b: str, taken_port: str
    ) -> None:
        """The shared successor and its downstream node must be scheduled, not skipped."""
        wf = _make_workflow()
        graph = _build_shared_successor_graph(node_type, port_a, port_b)
        wf.resolver.set_namespace("trigger", {})
        wf.node_control_data["branch_node"] = {"next_port": taken_port}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "branch_node", graph, pending)

        assert "shared" in pending
        assert "shared" not in wf.skipped_nodes
        assert "shared_downstream" not in wf.skipped_nodes


# ---------------------------------------------------------------------------
# Tests: String condition evaluation
# ---------------------------------------------------------------------------


class TestStringConditionEvaluation:
    """Test condition node with string comparison expressions."""

    def test_condition_with_string_template_resolves_correctly(self) -> None:
        """Condition node comparing string template values should evaluate correctly."""
        wf = _make_workflow()
        graph = _build_condition_graph()

        # Set up resolver with string value
        wf.resolver.set_namespace("trigger", {"status": "completed"})

        # Modify the condition node to use string comparison
        backend = graph._backend
        cond_data = backend.get_node_data("cond")
        cond_data["parameters"]["expr"] = '${trigger.status} == "completed"'

        # The condition should evaluate to true
        wf.node_control_data["cond"] = {"next_port": "true"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        # Should route through true branch
        assert "true_branch" in pending
        assert "false_branch" not in pending
        assert "false_branch" in wf.skipped_nodes

    def test_condition_with_mismatched_string_routes_false(self) -> None:
        """Condition node with non-matching string should route to false branch."""
        wf = _make_workflow()
        graph = _build_condition_graph()

        # Set up resolver with different string value
        wf.resolver.set_namespace("trigger", {"status": "failed"})

        # Modify the condition node to use string comparison
        backend = graph._backend
        cond_data = backend.get_node_data("cond")
        cond_data["parameters"]["expr"] = '${trigger.status} == "completed"'

        # The condition should evaluate to false
        wf.node_control_data["cond"] = {"next_port": "false"}
        pending: dict[str, asyncio.Task[Any]] = {}

        _run_schedule_successors(wf, "cond", graph, pending)

        # Should route through false branch
        assert "false_branch" in pending
        assert "true_branch" not in pending
        assert "true_branch" in wf.skipped_nodes


def _build_loop_with_condition_graph() -> WorkflowGraph:
    """Build: trigger -> loop + outside; loop -iterate-> cond; cond -true-> odd, -false-> even; loop -complete-> after.

    Loop feedback edges (odd/even back to the loop) carry to_port="iterate" and
    are stripped when a graph is built from a definition, so they are absent
    here exactly as the engine sees them.
    """
    backend = InMemoryGraphBackend()
    backend.add_node("trigger", {"id": "trigger", "type": "manual_trigger", "parameters": {}})
    backend.add_node("outside", {"id": "outside", "type": "script_python", "parameters": {}})
    backend.add_node("loop", {"id": "loop", "type": "loop", "parameters": {"type": "for_each", "items": [1, 2, 1]}})
    backend.add_node("cond", {"id": "cond", "type": "condition", "parameters": {"expr": "true"}})
    backend.add_node("odd", {"id": "odd", "type": "script_python", "parameters": {}})
    backend.add_node("even", {"id": "even", "type": "script_python", "parameters": {}})
    backend.add_node("after", {"id": "after", "type": "script_python", "parameters": {}})
    backend.add_edge("trigger", "loop", None)
    backend.add_edge("trigger", "outside", None)
    backend.add_edge("loop", "cond", {"from_port": "iterate"})
    backend.add_edge("loop", "after", {"from_port": "complete"})
    backend.add_edge("cond", "odd", {"from_port": "true"})
    backend.add_edge("cond", "even", {"from_port": "false"})
    return WorkflowGraph(backend)


class TestConditionSkipsInsideLoops:
    """Branch-skip marks made inside a loop body apply to a single iteration.

    A condition in the loop body marks its non-taken branch skipped. The next
    iteration may route the other way, so an earlier iteration's marks must not
    suppress the branch that should now run.
    """

    @staticmethod
    async def _complete(
        wf: OrchestratorWorkflow,
        graph: WorkflowGraph,
        pending: dict[str, asyncio.Task[Any]],
        node_id: str,
        output: dict[str, Any],
        control: dict[str, Any] | None = None,
    ) -> None:
        """Complete a node through the scheduler, bypassing its mocked execution."""
        task = pending.pop(node_id, None)
        if task is not None:
            task.cancel()
        if control is not None:
            wf.node_control_data[node_id] = control
        wf.resolver.set_namespace(node_id, {**output, "status": "completed"})
        await wf._schedule_successors(node_id, graph, pending)

    @pytest.mark.asyncio
    async def test_branch_skips_are_scoped_to_one_loop_iteration(self) -> None:
        items = [1, 2, 1]  # odd items route the true branch, even items the false branch
        graph = _build_loop_with_condition_graph()
        wf = _make_workflow()
        # A mark recorded before the loop starts (for example an execution
        # scope) must still hold after the loop has run.
        wf.skipped_nodes.add("outside")

        execute_mock = AsyncMock(return_value={"status": "completed"})
        with patch.object(wf, "_execute_node", execute_mock):
            pending: dict[str, asyncio.Task[Any]] = {}
            await self._complete(wf, graph, pending, "trigger", {})
            assert "loop" in pending

            for index, item in enumerate(items):
                await self._complete(
                    wf,
                    graph,
                    pending,
                    "loop",
                    {"iterations": index},
                    control={"next_port": "iterate", "current_index": index, "next_index": index + 1},
                )
                taken, not_taken = ("odd", "even") if item % 2 == 1 else ("even", "odd")
                await self._complete(
                    wf,
                    graph,
                    pending,
                    "cond",
                    {"item": item},
                    control={"next_port": "true" if item % 2 == 1 else "false"},
                )
                assert taken in pending, f"iteration {index} (item {item}) must schedule the {taken} branch"
                assert not_taken in wf.skipped_nodes
                await self._complete(wf, graph, pending, taken, {"item": item})

            await self._complete(
                wf, graph, pending, "loop", {"iterations": len(items)}, control={"next_port": "complete"}
            )
            assert "after" in pending, "the loop's exit branch must run after the final iteration"
            await self._complete(wf, graph, pending, "after", {})

        assert "outside" in wf.skipped_nodes
        assert "after" not in wf.skipped_nodes
