"""Ingest path shared by all collectors: dedup -> persist -> enqueue L1.

Kept separate so every collector (telegram/twitter/rss) goes through the same
dedup and state transitions. A collector's only job is to turn a raw source
item into a `Post`; `ingest()` does the rest.
"""

from __future__ import annotations

import structlog

from . import dedup
from .db import Database
from .models import Post, Status
from .queue import Queue

log = structlog.get_logger(__name__)


async def ingest(post: Post, db: Database, queue: Queue) -> int | None:
    """Dedup, persist, and enqueue for L1. Returns post id, or None if dropped.

    Order: cheap exact hash first, then near-duplicate SimHash scan, then
    insert (UNIQUE (source, external_id) guards races). On any dup the item is
    dropped without an insert so the recent-window scan stays small.
    """
    post.content_hash = dedup.content_hash(post.text)
    post.simhash = dedup.simhash(post.text)

    if await db.exists_exact(post.content_hash):
        log.debug("ingest.exact_dup", source=post.source.value, ext=post.external_id)
        return None

    near_id = await db.find_near_duplicate(dedup.to_signed64(post.simhash))
    if near_id is not None:
        log.debug("ingest.near_dup", of=near_id, ext=post.external_id)
        return None

    post.status = Status.COLLECTED
    post_id = await db.insert_post(post)
    if post_id is None:
        # UNIQUE collision: already have this exact (source, external_id).
        return None

    await queue.enqueue_l1(post_id)
    log.info("ingest.ok", post_id=post_id, source=post.source.value)
    return post_id
