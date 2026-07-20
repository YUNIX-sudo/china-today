"""Startup recovery: re-enqueue work that Postgres knows about but Redis lost.

Postgres is the source of truth; the Redis Streams queue is transient. If Redis
is wiped or a worker died mid-flight, posts sit forever in an intermediate
status with nothing in the queue to pick them up. On boot we push them back:

- `collected`  -> L1 queue   (ingested but L1 never ran / was lost)
- `l1_passed`  -> L2 queue   (passed L1 but L2 never ran), preserving priority

This is idempotent-ish: Redis consumer groups dedupe redelivery within a run,
and re-processing a post is safe (statuses are overwritten, not appended).
Run once at startup, before the workers begin consuming.
"""

from __future__ import annotations

import structlog

from .db import Database
from .models import Priority, Status
from .queue import Queue

log = structlog.get_logger(__name__)


async def recover(db: Database, queue: Queue) -> tuple[int, int]:
    """Re-enqueue stuck posts. Returns (requeued_l1, requeued_l2)."""
    l1 = await db.ids_in_status(Status.COLLECTED)
    for post_id, _priority in l1:
        await queue.enqueue_l1(post_id)

    l2 = await db.ids_in_status(Status.L1_PASSED)
    for post_id, priority in l2:
        await queue.enqueue_l2(post_id, Priority(priority))

    if l1 or l2:
        log.info("recovery.requeued", l1=len(l1), l2=len(l2))
    return len(l1), len(l2)
