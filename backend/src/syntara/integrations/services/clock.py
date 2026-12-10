"""Single authoritative clock for integration scheduling.

The health-check and resource-discovery workers pick up integrations by
comparing stored ``last_validated_at`` / ``last_refreshed_at`` stamps
against "now", and the matching services write those stamps when a check
finishes. Workers run in separate processes whose local clocks can drift,
so a worker with a fast clock writes a stamp dated in the future relative
to every other worker — and the integration then never looks stale again.

The database clock is the one authority: workers read it with
:func:`db_now`, stamp with it, and a stored timestamp dated in the future
is treated as untrustworthy (due for a re-check) rather than as fresh.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, func, or_
from sqlmodel import col, select

if TYPE_CHECKING:
    from sqlalchemy.orm import InstrumentedAttribute
    from sqlmodel.ext.asyncio.session import AsyncSession


async def db_now(session: AsyncSession) -> datetime:
    """Return the current time from the database, the authoritative clock.

    Some backends or drivers hand the timestamp back as text or without
    timezone information; both are normalised to an aware UTC datetime.
    """
    value: Any = await session.scalar(select(func.now()))
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)


def due_criterion(
    timestamp_column: InstrumentedAttribute[Any],
    *,
    now: datetime,
    interval: timedelta,
) -> ColumnElement[bool]:
    """Build the SQL predicate selecting rows whose *timestamp_column* is due for a re-check.

    A row is due when it was never stamped, when its stamp is older than
    *interval* — or when the stamp lies in the future, which only happens
    when it was written from a skewed clock and must not be trusted as
    evidence of a recent check. The re-check then overwrites the bogus
    stamp with one from the database clock.
    """
    stamped = col(timestamp_column)
    return or_(
        stamped.is_(None),
        stamped < (now - interval),
        stamped > now,
    )
