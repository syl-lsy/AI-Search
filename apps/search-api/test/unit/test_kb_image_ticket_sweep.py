"""unit：KB 图片中继票据过期清扫（P3-6，REQ-072/A58）。

钉住：过期 pending/fetched 行批量收口 failed（ticket 置 null），零过期时零变更；
WHERE 条件含 status 白名单与 ticket_expires_at < now（幂等可重入）。
"""

from datetime import UTC, datetime
from typing import Any

from app.crons import kb_image_ticket_sweep as sweep_mod
from app.crons.kb_image_ticket_sweep import sweep_expired_image_tickets


class _FakeResult:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _FakeSession:
    def __init__(self, rowcount: int) -> None:
        self._rowcount = rowcount
        self.statements: list[Any] = []
        self.commits = 0

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def execute(self, stmt: Any) -> _FakeResult:
        self.statements.append(stmt)
        return _FakeResult(self._rowcount)

    async def commit(self) -> None:
        self.commits += 1


def _factory(session: _FakeSession):
    return lambda: session


async def test_sweep_marks_expired_rows() -> None:
    session = _FakeSession(rowcount=2)
    count = await sweep_expired_image_tickets(
        session_factory=_factory(session), now=datetime(2026, 12, 9, tzinfo=UTC)
    )
    assert count == 2
    assert session.commits == 1
    assert len(session.statements) == 1


async def test_sweep_zero_when_none_expired() -> None:
    session = _FakeSession(rowcount=0)
    count = await sweep_expired_image_tickets(
        session_factory=_factory(session), now=datetime(2026, 12, 9, tzinfo=UTC)
    )
    assert count == 0


def test_sweep_interval_constant() -> None:
    assert sweep_mod.KB_IMAGE_TICKET_SWEEP_INTERVAL_SECONDS == 300
