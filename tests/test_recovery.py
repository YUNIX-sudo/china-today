"""Recovery-pass test with fakes — no real Postgres/Redis.

Verifies the startup pass re-enqueues `collected` -> L1 and `l1_passed` -> L2
with the stored priority preserved.
"""

import pytest

from china_today.models import Priority, Status
from china_today.recovery import recover


class FakeDB:
    def __init__(self, by_status):
        self._by_status = by_status

    async def ids_in_status(self, status, *, limit=10000):
        return self._by_status.get(status, [])


class FakeQueue:
    def __init__(self):
        self.l1 = []
        self.l2 = []

    async def enqueue_l1(self, post_id):
        self.l1.append(post_id)

    async def enqueue_l2(self, post_id, priority):
        self.l2.append((post_id, priority))


@pytest.mark.asyncio
async def test_recover_requeues_both_stages():
    db = FakeDB({
        Status.COLLECTED: [(1, "normal"), (2, "normal")],
        Status.L1_PASSED: [(3, "high"), (4, "normal")],
    })
    q = FakeQueue()
    n_l1, n_l2 = await recover(db, q)

    assert (n_l1, n_l2) == (2, 2)
    assert q.l1 == [1, 2]
    assert q.l2 == [(3, Priority.HIGH), (4, Priority.NORMAL)]


@pytest.mark.asyncio
async def test_recover_noop_when_empty():
    db = FakeDB({})
    q = FakeQueue()
    assert await recover(db, q) == (0, 0)
    assert q.l1 == [] and q.l2 == []
