"""Tests for the ISO 8601 repeating interval parser.

Covers:
- Datetime bounds whose UTC instant falls outside the representable
  ``datetime`` range. A bound can be a valid wall-clock datetime yet denote
  an unrepresentable UTC instant (e.g. ``9999-12-31T23:59:59-05:00`` is
  year 10000 in UTC), so both start and end bounds are checked at parse
  time. This is the same parser ``ScheduledTriggerConfig.validate_interval_expression``
  uses, so ``/workflows/validate`` and publish reject such intervals as
  invalid input instead of the schedule build overflowing later.
- Datetime bounds exactly at the representable UTC limits are accepted.
- The model-level validator inherits the same rejection.
"""

import pytest
from pydantic import ValidationError

from syntara.core.exceptions import SafeValueError
from syntara.workflow_core.models import ScheduledTriggerConfig, ScheduleType
from syntara.workflow_core.parsing.iso8601_interval import parse_iso8601_repeating_interval


async def test_rejects_end_bound_outside_representable_utc_range() -> None:
    """An end datetime whose UTC instant overflows datetime.max must be rejected."""
    with pytest.raises(SafeValueError, match="representable UTC range"):
        parse_iso8601_repeating_interval("R/2030-01-01T09:00:00-05:00/P1D/9999-12-31T23:59:59-05:00")


async def test_rejects_start_bound_outside_representable_utc_range() -> None:
    """A start datetime whose UTC instant overflows datetime.max must be rejected."""
    with pytest.raises(SafeValueError, match="representable UTC range"):
        parse_iso8601_repeating_interval("R/9999-12-31T23:59:59-05:00/P1D")


async def test_rejects_start_bound_below_representable_utc_range() -> None:
    """A start datetime whose UTC instant underflows datetime.min must be rejected."""
    with pytest.raises(SafeValueError, match="representable UTC range"):
        parse_iso8601_repeating_interval("R/0001-01-01T00:00:00+05:00/P1D")


async def test_accepts_end_bound_at_representable_utc_limit() -> None:
    """A datetime exactly at datetime.max in UTC is still accepted."""
    parsed = parse_iso8601_repeating_interval("R/2024-01-01T00:00:00Z/P1D/9999-12-31T23:59:59Z")
    assert parsed.end_at is not None
    assert parsed.end_at.year == 9999


async def test_model_validation_rejects_end_bound_outside_utc_range() -> None:
    """ScheduledTriggerConfig (used by validate and publish) rejects the interval."""
    with pytest.raises((ValidationError, ValueError), match="representable UTC range"):
        ScheduledTriggerConfig(
            schedule_type=ScheduleType.INTERVAL,
            interval="R/2030-01-01T09:00:00-05:00/P1D/9999-12-31T23:59:59-05:00",
        )
