"""Redis Streams work queues between pipeline stages.

Redis holds only transient work — Postgres owns durable state. If Redis is
lost, a recovery pass re-enqueues posts stuck in `collected` / `l1_passed`.

Stages:
- collector -> `STREAM_L1`            (group `l1workers`)
- L1 worker -> `STREAM_L2_HIGH` / `STREAM_L2_NORMAL` (group `l2workers`)

Whitelist hits go to the high-priority L2 stream, drained before normal.
"""

from __future__ import annotations

import structlog
from redis.asyncio import Redis

from .models import Priority

log = structlog.get_logger(__name__)

STREAM_L1 = "l1"
STREAM_L2_HIGH = "l2:high"
STREAM_L2_NORMAL = "l2:normal"
STREAM_PUBLISH = "publish"
GROUP_L1 = "l1workers"
GROUP_L2 = "l2workers"
GROUP_PUB = "publishers"

_L2_STREAMS = (STREAM_L2_HIGH, STREAM_L2_NORMAL)


class Queue:
    def __init__(self, url: str) -> None:
        self._redis = Redis.from_url(url, decode_responses=True)

    async def setup(self) -> None:
        """Create consumer groups (idempotent)."""
        specs = [
            (STREAM_L1, GROUP_L1),
            *((s, GROUP_L2) for s in _L2_STREAMS),
            (STREAM_PUBLISH, GROUP_PUB),
        ]
        for stream, group in specs:
            try:
                await self._redis.xgroup_create(stream, group, id="0", mkstream=True)
            except Exception as exc:  # BUSYGROUP if already exists
                if "BUSYGROUP" not in str(exc):
                    raise
        log.info("queue.ready")

    async def close(self) -> None:
        await self._redis.aclose()

    # ---- L1 stage ------------------------------------------------------

    async def enqueue_l1(self, post_id: int) -> None:
        await self._redis.xadd(STREAM_L1, {"post_id": post_id})

    async def read_l1(
        self, consumer: str, *, block_ms: int = 5000, count: int = 20
    ) -> list[tuple[str, int]]:
        """Return list of (message_id, post_id)."""
        resp = await self._redis.xreadgroup(
            GROUP_L1, consumer, {STREAM_L1: ">"}, count=count, block=block_ms
        )
        out: list[tuple[str, int]] = []
        for _stream, messages in resp or []:
            for msg_id, fields in messages:
                out.append((msg_id, int(fields["post_id"])))
        return out

    async def ack_l1(self, msg_id: str) -> None:
        await self._redis.xack(STREAM_L1, GROUP_L1, msg_id)
        await self._redis.xdel(STREAM_L1, msg_id)

    # ---- L2 stage ------------------------------------------------------

    async def enqueue_l2(self, post_id: int, priority: Priority = Priority.NORMAL) -> None:
        stream = STREAM_L2_HIGH if priority is Priority.HIGH else STREAM_L2_NORMAL
        await self._redis.xadd(stream, {"post_id": post_id})

    async def read_l2(
        self, consumer: str, *, block_ms: int = 5000, count: int = 10
    ) -> list[tuple[str, str, int]]:
        """Return list of (stream, message_id, post_id), high-priority first."""
        resp = await self._redis.xreadgroup(
            GROUP_L2,
            consumer,
            {STREAM_L2_HIGH: ">", STREAM_L2_NORMAL: ">"},
            count=count,
            block=block_ms,
        )
        out: list[tuple[str, str, int]] = []
        for stream, messages in resp or []:
            for msg_id, fields in messages:
                out.append((stream, msg_id, int(fields["post_id"])))
        out.sort(key=lambda t: 0 if t[0] == STREAM_L2_HIGH else 1)
        return out

    async def ack_l2(self, stream: str, msg_id: str) -> None:
        await self._redis.xack(stream, GROUP_L2, msg_id)
        await self._redis.xdel(stream, msg_id)

    # ---- publish stage -------------------------------------------------

    async def enqueue_publish(self, post_id: int) -> None:
        await self._redis.xadd(STREAM_PUBLISH, {"post_id": post_id})

    async def read_publish(
        self, consumer: str, *, block_ms: int = 5000, count: int = 10
    ) -> list[tuple[str, int]]:
        """Return list of (message_id, post_id)."""
        resp = await self._redis.xreadgroup(
            GROUP_PUB, consumer, {STREAM_PUBLISH: ">"}, count=count, block=block_ms
        )
        out: list[tuple[str, int]] = []
        for _stream, messages in resp or []:
            for msg_id, fields in messages:
                out.append((msg_id, int(fields["post_id"])))
        return out

    async def ack_publish(self, msg_id: str) -> None:
        await self._redis.xack(STREAM_PUBLISH, GROUP_PUB, msg_id)
        await self._redis.xdel(STREAM_PUBLISH, msg_id)
