"""Postgres access layer (asyncpg). Postgres is the single source of truth.

State is never kept only in Redis — every status transition is persisted here
so a restart resumes cleanly. Redis holds only the transient work queue.
"""

from __future__ import annotations

import asyncpg
import structlog

from . import dedup
from .models import Post, Priority, Source, Status

log = structlog.get_logger(__name__)


class Database:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(self._dsn, min_size=2, max_size=10)
        log.info("db.connected")

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    @property
    def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database.connect() not called")
        return self._pool

    # ---- dedup ---------------------------------------------------------

    async def exists_exact(self, content_hash: str) -> bool:
        row = await self.pool.fetchval(
            "SELECT 1 FROM posts WHERE content_hash = $1 LIMIT 1", content_hash
        )
        return row is not None

    async def find_near_duplicate(
        self, simhash_signed: int, *, within_hours: int = 48
    ) -> int | None:
        """Return id of a recent near-duplicate post, or None.

        SimHash Hamming distance can't be indexed cheaply, so we scan only the
        recent window (news dupes cluster in time). Returns the matching id.
        """
        rows = await self.pool.fetch(
            """
            SELECT id, simhash FROM posts
            WHERE simhash IS NOT NULL
              AND collected_at > now() - ($1 || ' hours')::interval
            """,
            within_hours,
        )
        target = dedup.from_signed64(simhash_signed)
        for row in rows:
            if dedup.is_near_duplicate(target, dedup.from_signed64(row["simhash"])):
                return row["id"]
        return None

    # ---- inserts / updates --------------------------------------------

    async def insert_post(self, post: Post) -> int | None:
        """Insert a collected post. Returns new id, or None if a UNIQUE
        (source, external_id) collision means we already have it.
        """
        simhash_signed = (
            dedup.to_signed64(post.simhash) if post.simhash is not None else None
        )
        row = await self.pool.fetchrow(
            """
            INSERT INTO posts (
                source, source_ref, external_id, url, text, has_media,
                published_at, collected_at, content_hash, simhash,
                status, priority, l1_reason
            ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
            ON CONFLICT (source, external_id) DO NOTHING
            RETURNING id
            """,
            post.source.value, post.source_ref, post.external_id, post.url,
            post.text, post.has_media, post.published_at, post.collected_at,
            post.content_hash, simhash_signed, post.status.value,
            post.priority.value, post.l1_reason,
        )
        return row["id"] if row else None

    async def set_status(
        self, post_id: int, status: Status, *, l1_reason: str | None = None
    ) -> None:
        await self.pool.execute(
            "UPDATE posts SET status = $2, l1_reason = COALESCE($3, l1_reason) "
            "WHERE id = $1",
            post_id, status.value, l1_reason,
        )

    async def save_l2_result(
        self,
        post_id: int,
        *,
        is_relevant: bool,
        importance_score: int,
        reasoning: str,
        summary: str,
        status: Status,
    ) -> None:
        await self.pool.execute(
            """
            UPDATE posts SET
                is_relevant = $2, importance_score = $3,
                reasoning = $4, summary = $5, status = $6
            WHERE id = $1
            """,
            post_id, is_relevant, importance_score, reasoning, summary,
            status.value,
        )

    async def get_post(self, post_id: int) -> Post | None:
        row = await self.pool.fetchrow("SELECT * FROM posts WHERE id = $1", post_id)
        return _row_to_post(row) if row else None

    # ---- admin / observability ----------------------------------------

    async def recent_posts(
        self, *, status: Status | None = None, limit: int = 50
    ) -> list[Post]:
        """Latest posts, optionally filtered by status. For the admin panel /
        L1 calibration (inspect what passed vs was dropped and why).
        """
        if status is None:
            rows = await self.pool.fetch(
                "SELECT * FROM posts ORDER BY collected_at DESC LIMIT $1", limit
            )
        else:
            rows = await self.pool.fetch(
                "SELECT * FROM posts WHERE status = $1 "
                "ORDER BY collected_at DESC LIMIT $2",
                status.value, limit,
            )
        return [_row_to_post(r) for r in rows]

    async def ids_in_status(
        self, status: Status, *, limit: int = 10000
    ) -> list[tuple[int, str]]:
        """(id, priority) for posts in a given status — used by the startup
        recovery pass to re-enqueue work lost from a wiped Redis.
        """
        rows = await self.pool.fetch(
            "SELECT id, priority FROM posts WHERE status = $1 "
            "ORDER BY collected_at LIMIT $2",
            status.value, limit,
        )
        return [(r["id"], r["priority"]) for r in rows]

    async def status_counts(self) -> dict[str, int]:
        rows = await self.pool.fetch(
            "SELECT status, count(*) AS n FROM posts GROUP BY status"
        )
        return {r["status"]: r["n"] for r in rows}

    async def drop_reasons(self, *, limit: int = 20) -> list[tuple[str, int]]:
        """Top L1 rejection reasons — which stop-words/rules fire most, so the
        editor can calibrate `filters.yaml`.
        """
        rows = await self.pool.fetch(
            """
            SELECT split_part(l1_reason, ':', 1) AS reason, count(*) AS n
            FROM posts
            WHERE status = $1 AND l1_reason IS NOT NULL
            GROUP BY reason ORDER BY n DESC LIMIT $2
            """,
            Status.L1_REJECTED.value, limit,
        )
        return [(r["reason"], r["n"]) for r in rows]


def _row_to_post(row: asyncpg.Record) -> Post:
    data = dict(row)
    if data.get("simhash") is not None:
        data["simhash"] = dedup.from_signed64(data["simhash"])
    data["source"] = Source(data["source"])
    data["status"] = Status(data["status"])
    data["priority"] = Priority(data["priority"])
    return Post.model_validate(data)
