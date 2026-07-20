"""L2 worker: consume L2 streams, run the LLM, enqueue relevant posts to
publish. High-priority stream is drained first by the queue reader.

A post is published when the LLM marks it relevant AND its importance_score
meets the configured threshold; otherwise it is recorded as rejected.
"""

from __future__ import annotations

import asyncio
import time

import structlog

from .. import metrics
from ..config import ConfigStore
from ..db import Database
from ..llm.provider import LLMProvider
from ..models import Status
from ..queue import Queue

log = structlog.get_logger(__name__)

_MAX_ATTEMPTS = 3        # analyze() retries before a post is marked ERROR
_RETRY_BASE = 2.0        # seconds; exponential backoff between attempts


class L2Worker:
    def __init__(
        self,
        db: Database,
        queue: Queue,
        provider: LLMProvider,
        config: ConfigStore,
        *,
        name: str = "l2-1",
    ) -> None:
        self._db = db
        self._queue = queue
        self._provider = provider
        self._config = config
        self._name = name

    async def _analyze_with_retry(self, post):  # noqa: ANN001 — Post
        """Call the LLM, retrying transient failures (server busy/timeout/5xx)
        with exponential backoff. Raises if all attempts fail.
        """
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return await self._provider.analyze(post)
            except Exception:  # noqa: BLE001 — transient; retry then give up
                if attempt == _MAX_ATTEMPTS:
                    raise
                delay = _RETRY_BASE ** attempt
                log.warning(
                    "l2.analyze_retry", post_id=post.id, attempt=attempt, delay=delay
                )
                await asyncio.sleep(delay)

    async def _process(self, post_id: int) -> None:
        post = await self._db.get_post(post_id)
        if post is None:
            return

        started = time.perf_counter()
        result = await self._analyze_with_retry(post)
        metrics.l2_latency.observe(time.perf_counter() - started)

        threshold = self._config.llm.relevance_threshold
        publish = result.is_relevant and result.importance_score >= threshold
        status = Status.L2_PASSED if publish else Status.L2_REJECTED

        await self._db.save_l2_result(
            post_id,
            is_relevant=result.is_relevant,
            importance_score=result.importance_score,
            reasoning=result.reasoning,
            summary=result.summary,
            status=status,
        )

        if publish:
            await self._queue.enqueue_publish(post_id)
            metrics.l2_decisions.labels(result="passed").inc()
        else:
            metrics.l2_decisions.labels(result="rejected").inc()
            metrics.posts_dropped.labels(stage="l2", reason="below_threshold").inc()

    async def run(self) -> None:
        await self._provider.wait_ready()  # don't consume until the model loads
        log.info("l2_worker.started", name=self._name)
        while True:
            for stream, msg_id, post_id in await self._queue.read_l2(self._name):
                try:
                    await self._process(post_id)
                except Exception:  # noqa: BLE001 — keep the loop alive on model errors
                    log.exception("l2_worker.error", post_id=post_id)
                    await self._db.set_status(post_id, Status.ERROR)
                finally:
                    await self._queue.ack_l2(stream, msg_id)
