"""Unit tests for the audit metadata seeder."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from syntara.audit import seed as seed_module
from syntara.audit.seed import seed_audit_metadata


class FakeResult:
    """Mimics the result object returned by ``session.exec()``."""

    def __init__(self, *, scalar_value: object = True) -> None:
        """Store the value ``scalar()`` should return."""
        self._scalar_value = scalar_value

    def scalar(self) -> object:
        """Return the single value the seeder expects."""
        return self._scalar_value

    def all(self) -> list[object]:
        """Return no rows, matching a database with no audit data yet."""
        return []


class FakeCluster:
    """Simulates the cross-session serialization a real database provides.

    The advisory gate stands in for ``pg_advisory_xact_lock``: a session that
    asks for the lock waits until the holder commits. ``racing_dml`` records
    whether two sessions wrote to ``audit_table_metadata`` at the same time,
    which is the condition that deadlocks against a real Postgres.
    """

    def __init__(self) -> None:
        """Start with no lock holder and no uncommitted writers."""
        self.advisory_gate = asyncio.Lock()
        self.writer: int | None = None
        self.racing_dml = False

    def note_write(self, session_id: int) -> None:
        if self.writer is not None and self.writer != session_id:
            self.racing_dml = True
        self.writer = session_id

    def note_commit(self, session_id: int) -> None:
        if self.writer == session_id:
            self.writer = None


class FakeSession:
    """AsyncSession stand-in that records statements and honours the gate."""

    def __init__(
        self,
        cluster: FakeCluster,
        session_id: int,
        *,
        table_exists: bool = True,
    ) -> None:
        """Wire the session to its shared cluster state."""
        self._cluster = cluster
        self._id = session_id
        self._table_exists = table_exists
        self._holds_gate = False
        self.statements: list[str] = []

    async def exec(self, statement: object, params: object | None = None) -> FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        await asyncio.sleep(0)
        if "pg_advisory_xact_lock" in sql:
            await self._cluster.advisory_gate.acquire()
            self._holds_gate = True
        elif "audit_table_metadata" in sql and sql.startswith(("DELETE", "INSERT")):
            self._cluster.note_write(self._id)
        if "information_schema" in sql:
            return FakeResult(scalar_value=self._table_exists)
        return FakeResult()

    async def commit(self) -> None:
        self._cluster.note_commit(self._id)
        if self._holds_gate:
            self._holds_gate = False
            self._cluster.advisory_gate.release()
        await asyncio.sleep(0)


@pytest.fixture
def audit_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the seeder on its full path regardless of the ambient config."""
    monkeypatch.setattr(
        seed_module,
        "get_settings",
        lambda: SimpleNamespace(audit_enabled=True),
    )


async def test_concurrent_seed_runs_do_not_race_on_metadata_writes(audit_enabled: None) -> None:
    """Two overlapping seed runs must serialize instead of interleaving writes."""
    cluster = FakeCluster()
    sessions = [FakeSession(cluster, 0), FakeSession(cluster, 1)]

    await asyncio.gather(*(seed_audit_metadata(session) for session in sessions))

    assert not cluster.racing_dml
    for session in sessions:
        assert any("pg_advisory_xact_lock" in stmt for stmt in session.statements)


async def test_advisory_lock_is_taken_before_any_cleanup_write(audit_enabled: None) -> None:
    """The lock must be acquired before the delete-all/reinsert sequence starts."""
    session = FakeSession(FakeCluster(), 0)

    await seed_audit_metadata(session)

    first_write = next(stmt for stmt in session.statements if stmt.startswith(("DELETE", "INSERT", "DROP")))
    lock_index = next(i for i, stmt in enumerate(session.statements) if "pg_advisory_xact_lock" in stmt)
    assert session.statements.index(first_write) > lock_index


async def test_seed_skips_gracefully_when_audit_table_missing() -> None:
    """Nothing is locked or written when the audit migration has not run yet."""
    session = FakeSession(FakeCluster(), 0, table_exists=False)

    await seed_audit_metadata(session)

    assert len(session.statements) == 1
    assert "information_schema" in session.statements[0]
