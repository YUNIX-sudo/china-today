"""L1 worker: consume `l1` stream, apply rules, enqueue passers to L2.

Rules run here (before the L2 queue) so the LLM never sees blacklisted or
too-short posts. Whitelist hits carry priority=HIGH into L2.
"""

from __future__ import annotations

import structlog

from .. import metrics
from ..config import ConfigStore
from ..db import Database
from ..filters.l1 import L1Filter
from ..models import Priority, Status
from ..queue import Queue

log = structlog.get_logger(__name__)


class L1Worker:
    def __init__(
        self, db: Database, queue: Queue, config: ConfigStore, *, name: str = "l1-1"
    ) -> None:
        self._db = db
        self._queue = queue
        self._config = config
        self._name = name
        self._filter = L1Filter(config.filters)

    def reload(self) -> None:
        """Wire this into the config watcher so `filters.yaml` edits apply live."""
        self._filter.reload(self._config.filters)

    async def _process(self, post_id: int) -> None:
        post = await self._db.get_post(post_id)
        if post is None:
            return
        decision = self._filter.evaluate(post.text, has_media=post.has_media)

        if not decision.passed:
            await self._db.set_status(
                post_id, Status.L1_REJECTED, l1_reason=decision.reason
            )
            metrics.l1_decisions.labels(result="rejected").inc()
            metrics.posts_dropped.labels(stage="l1", reason=decision.reason.split(":")[0]).inc()
            return

        await self._db.set_status(
            post_id, Status.L1_PASSED, l1_reason=decision.reason
        )
        # persist priority so L2 escalation logic can read it back
        await self._db.pool.execute(
            "UPDATE posts SET priority = $2 WHERE id = $1",
            post_id, decision.priority.value,
        )
        await self._queue.enqueue_l2(post_id, decision.priority)
        metrics.l1_decisions.labels(
            result="high" if decision.priority is Priority.HIGH else "pass"
        ).inc()

    async def run(self) -> None:
        log.info("l1_worker.started", name=self._name)
        while True:
            for msg_id, post_id in await self._queue.read_l1(self._name):
                try:
                    await self._process(post_id)
                except Exception:  # noqa: BLE001
                    log.exception("l1_worker.error", post_id=post_id)
                finally:
                    await self._queue.ack_l1(msg_id)
