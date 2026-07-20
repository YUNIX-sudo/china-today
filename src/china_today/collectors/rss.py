"""RSS/media collector: feedparser for feeds, trafilatura to extract full
article text when the feed only carries a title/teaser.

Polls each enabled feed every `rss_poll_seconds`. feedparser and trafilatura
are blocking, so calls run in the default executor to keep the event loop free.
Both are optional deps (`pip install .[rss]`); import is lazy so the rest of
the pipeline runs without them.

Dedup is handled downstream by `ingest`; `external_id` is the entry guid/link
so the DB UNIQUE (source, external_id) guards re-polls of the same entry.
"""

from __future__ import annotations

import asyncio
import calendar
import re
from datetime import datetime, timezone

import structlog

from ..config import Settings, SourceEntry
from ..models import Post, Source
from .base import Collector, IngestFn

log = structlog.get_logger(__name__)

# If a feed entry's own text is shorter than this, fetch the page and extract
# the full article body with trafilatura.
_MIN_INLINE_CHARS = 400

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_tags(text: str) -> str:
    return _TAG_RE.sub(" ", text).replace("&nbsp;", " ").strip()


class RSSCollector(Collector):
    def __init__(
        self, sources: list[SourceEntry], ingest: IngestFn, settings: Settings
    ) -> None:
        super().__init__(sources, ingest)
        self._interval = settings.rss_poll_seconds

    # ---- blocking helpers (run in executor) ----------------------------

    @staticmethod
    def _parse_feed(url: str):  # noqa: ANN205 — feedparser.FeedParserDict
        import feedparser

        return feedparser.parse(url)

    @staticmethod
    def _extract_article(url: str) -> str | None:
        import trafilatura

        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return None
        return trafilatura.extract(downloaded, include_comments=False)

    # ---- entry -> Post -------------------------------------------------

    @staticmethod
    def _entry_text(entry) -> str:  # noqa: ANN001
        if entry.get("content"):
            return entry["content"][0].get("value", "").strip()
        return (entry.get("summary") or entry.get("title") or "").strip()

    @staticmethod
    def _entry_published(entry) -> datetime | None:  # noqa: ANN001
        parsed = entry.get("published_parsed") or entry.get("updated_parsed")
        if parsed:
            # feedparser's *_parsed is a UTC struct_time -> use timegm, not
            # mktime (which would apply the local tz offset).
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=timezone.utc)
        return None

    @staticmethod
    def _entry_has_media(entry) -> bool:  # noqa: ANN001
        return bool(entry.get("media_content") or entry.get("enclosures"))

    async def _build_post(self, entry, source_ref: str) -> Post | None:  # noqa: ANN001
        url = entry.get("link")
        external_id = entry.get("id") or url
        if not external_id:
            return None

        text = self._entry_text(entry)
        # strip crude HTML tags feedparser may leave in summaries
        text = _strip_tags(text)

        if len(text) < _MIN_INLINE_CHARS and url:
            loop = asyncio.get_running_loop()
            full = await loop.run_in_executor(None, self._extract_article, url)
            if full and len(full) > len(text):
                text = full.strip()

        has_media = self._entry_has_media(entry)
        if not text and not has_media:
            return None

        return Post(
            source=Source.RSS,
            source_ref=source_ref,
            external_id=str(external_id),
            url=url,
            text=text,
            has_media=has_media,
            published_at=self._entry_published(entry),
        )

    async def _poll_once(self, src: SourceEntry) -> None:
        loop = asyncio.get_running_loop()
        try:
            feed = await loop.run_in_executor(None, self._parse_feed, src.ref)
        except Exception:  # noqa: BLE001 — one bad feed must not stop the loop
            log.exception("rss.parse_failed", feed=src.ref)
            return

        new = 0
        for entry in feed.entries:
            post = await self._build_post(entry, src.name)
            if post is not None and await self._ingest(post) is not None:
                new += 1
        log.info("rss.polled", feed=src.name, entries=len(feed.entries), new=new)

    async def run(self) -> None:
        if not self.sources:
            log.warning("rss.no_sources")
            return
        log.info("rss.started", feeds=len(self.sources), interval=self._interval)
        while True:
            await asyncio.gather(
                *(self._poll_once(s) for s in self.sources), return_exceptions=True
            )
            await asyncio.sleep(self._interval)
