"""Database transaction coordinator for activity synchronization."""

# The host is deliberately the existing service façade; these calls preserve
# its established helper seams while the transaction boundary lives here.
# ruff: noqa: SLF001

import math
from typing import Any

import structlog
from sqlmodel import select
from temporalio.client import WorkflowHandle

from syntara.workflow_runtime.engines.temporal.services.activity_sync_types import ExecutionMonitorMetadata
from syntara.workflows.models.activity_execution import ActivityExecution
from syntara.workflows.models.execution import Execution

logger = structlog.stdlib.get_logger(__name__)


def _sanitize_sync_payload(value: Any) -> Any:  # noqa: ANN401
    """Normalize a value so PostgreSQL's JSONB columns accept it.

    JSON has no representation for NaN or infinity: Python's json module writes
    them as bare tokens that PostgreSQL rejects, and NUL bytes are invalid
    inside JSONB strings. Replace non-finite floats with null and strip NUL
    bytes so a well-formed activity result is never the reason a sync write
    fails.
    """
    if isinstance(value, dict):
        return {key: _sanitize_sync_payload(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_sync_payload(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, str) and "\x00" in value:
        return value.replace("\x00", "")
    return value


class ActivityExecutionSynchronizer:
    """Coordinate one atomic activity sync and its post-commit side effects.

    The service remains the owner of the domain helpers. Keeping this object
    focused on transaction boundaries makes rollback behavior explicit without
    creating another mixin with implicit ``self`` dependencies.
    """

    def __init__(self, host: Any) -> None:  # noqa: ANN401
        """Create a synchronizer attached to the activity-sync façade."""
        self.host = host

    async def sync(
        self,
        metadata: ExecutionMonitorMetadata,
        handle: WorkflowHandle[Any, Any],
    ) -> None:
        """Apply pending activity updates in one transaction."""
        if not metadata.pending_sync_event_ids:
            return

        # Resolved before the transaction opens. Asking the workflow blocks until
        # it can answer, and a replayed node's answer is normally immediate — but
        # not guaranteed, and the wait is bounded by the update's own timeout.
        # Holding a database transaction across that wait would stall every other
        # writer on the same connection pool for as long as one node takes, so the
        # round trip happens first and only the lookup touches the session.
        replayed_timestamps = await self.host._resolve_replayed_timestamps(metadata, handle)

        async with self.host.session_factory() as session:
            removed_entries: dict[int, dict[str, Any]] = {}
            saved_iteration_counters = dict(metadata.iteration_counters)
            saved_next_activity_index = metadata.next_activity_index
            saved_activity_index_map = dict(metadata.activity_index_map)
            saved_terminal_activity_ids = set(metadata.terminal_activity_ids)
            saved_last_processed_event_id = metadata.last_processed_event_id

            try:
                result = await session.exec(
                    select(ActivityExecution)
                    .where(ActivityExecution.execution_id == metadata.execution_id)
                    .order_by(ActivityExecution.created_at, ActivityExecution.activity_name)  # type: ignore[arg-type]
                )
                existing_activities = {activity.activity_name: activity for activity in result.all()}

                updated_activities: list[tuple[ActivityExecution, dict[str, Any]]] = []
                new_iteration_activities: list[ActivityExecution] = []

                for scheduled_event_id in metadata.pending_sync_event_ids:
                    activity_data = metadata.pending_activity_updates.get(scheduled_event_id)
                    if not activity_data:
                        continue

                    update_result = await self.host._process_single_activity_sync(
                        metadata, handle, activity_data, existing_activities, session, replayed_timestamps
                    )
                    if update_result is not None:
                        activity, old_values, is_new = update_result
                        updated_activities.append((activity, old_values))
                        if is_new:
                            new_iteration_activities.append(activity)

                # Applied before the commit: an activity result carrying a value
                # JSONB cannot store would fail the write on every retry, so the
                # persisted payload is normalized here rather than trusted.
                for activity, _old_values in updated_activities:
                    activity.input_data = _sanitize_sync_payload(activity.input_data)
                    activity.output_data = _sanitize_sync_payload(activity.output_data)
                    activity.control_data = _sanitize_sync_payload(activity.control_data)
                    if isinstance(activity.error_details, str) and "\x00" in activity.error_details:
                        activity.error_details = activity.error_details.replace("\x00", "")

                _, timed_out_activities, removed_entries = self.host._collect_terminal_activities(metadata)

                exec_result = await session.exec(select(Execution).where(Execution.id == metadata.execution_id))
                execution = exec_result.one_or_none()
                if execution:
                    execution.last_processed_event_id = metadata.last_processed_event_id

                new_execution_status, approval_pending_changed = self.host._update_execution_flags(
                    execution, updated_activities, list(existing_activities.values())
                )

                await session.commit()
                metadata.pending_sync_event_ids.clear()

                await self.host._publish_patches_and_emit_telemetry(
                    metadata,
                    updated_activities,
                    timed_out_activities,
                    new_execution_status=new_execution_status,
                    approval_pending_changed=approval_pending_changed,
                    execution=execution,
                    new_iteration_activities=new_iteration_activities,
                )
            except Exception:
                await session.rollback()
                metadata.pending_activity_updates.update(removed_entries)
                metadata.iteration_counters = saved_iteration_counters
                metadata.next_activity_index = saved_next_activity_index
                metadata.activity_index_map = saved_activity_index_map
                metadata.terminal_activity_ids = saved_terminal_activity_ids
                metadata.last_processed_event_id = saved_last_processed_event_id
                logger.exception(
                    "Error syncing activities to database for execution", execution_id=metadata.execution_id
                )
                raise
