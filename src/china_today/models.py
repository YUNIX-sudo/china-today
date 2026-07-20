"""Domain models shared across the pipeline."""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Status(str, enum.Enum):
    """Lifecycle of a post in Postgres (single source of truth)."""

    COLLECTED = "collected"       # ingested by a collector, not yet L1
    L1_PASSED = "l1_passed"       # passed rules, queued for L2
    L1_REJECTED = "l1_rejected"   # dropped by rules
    L2_PASSED = "l2_passed"       # LLM says relevant, queued for publish
    L2_REJECTED = "l2_rejected"   # LLM says irrelevant
    PUBLISHED = "published"       # sent to editor channel
    DUPLICATE = "duplicate"       # dropped by dedup (exact or near)
    ERROR = "error"


class Source(str, enum.Enum):
    TELEGRAM = "telegram"
    TWITTER = "twitter"
    RSS = "rss"


class Priority(str, enum.Enum):
    NORMAL = "normal"
    HIGH = "high"  # whitelist hit -> front of L2 queue


class Post(BaseModel):
    """A collected item flowing through the pipeline.

    `id` is assigned by Postgres on insert; before that it is None.
    """

    id: int | None = None
    source: Source
    source_ref: str                 # channel/account/feed identifier
    external_id: str                # message id / tweet id / entry guid
    url: str | None = None
    text: str
    has_media: bool = False
    published_at: datetime | None = None
    collected_at: datetime = Field(default_factory=utcnow)

    # dedup
    content_hash: str | None = None   # SHA-256 of normalized text
    simhash: int | None = None        # 64-bit SimHash

    # pipeline state
    status: Status = Status.COLLECTED
    priority: Priority = Priority.NORMAL
    l1_reason: str | None = None

    # L2 result
    is_relevant: bool | None = None
    importance_score: int | None = None
    reasoning: str | None = None
    summary: str | None = None


class L2Result(BaseModel):
    """Structured output contract for the L2 LLM. Enforced via grammar."""

    is_relevant: bool
    importance_score: int = Field(ge=1, le=5)
    reasoning: str
    summary: str
