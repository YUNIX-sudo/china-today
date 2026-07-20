"""Twitter/X collector via twscrape (rotating session-account pool).

The official X API v2 is expensive and rate-limited, so we scrape with a pool
of session accounts. twscrape rotates accounts and honours per-account proxies
internally; the pool is seeded out-of-band via the twscrape CLI
(`twscrape add_accounts ...; twscrape login_accounts`) into a sqlite db whose
path is `settings.twitter_accounts_db`.

`ref` in sources.yaml is a handle (user timeline) — `@handle` or `handle`. A
leading `#`/text ref is treated as a search query instead.

twscrape absorbs most rate limiting by rotating accounts, but a fully
rate-limited pool still raises; we back off exponentially and retry rather than
hammering. Optional dep: `pip install .[twitter]`; import is lazy.
"""

from __future__ import annotations

import asyncio

import structlog

from ..config import Settings, SourceEntry
from ..models import Post, Source
from .base import Collector, IngestFn

log = structlog.get_logger(__name__)

_BACKOFF_START = 30      # seconds
_BACKOFF_MAX = 900       # cap a rate-limit backoff at 15 min


class TwitterCollector(Collector):
    def __init__(
        self, sources: list[SourceEntry], ingest: IngestFn, settings: Settings
    ) -> None:
        super().__init__(sources, ingest)
        self._interval = settings.twitter_poll_seconds
        self._limit = settings.twitter_limit
        self._db_path = settings.twitter_accounts_db
        self._api = None  # lazily built (needs the optional dep)

    def _get_api(self):  # noqa: ANN202 — twscrape.API
        if self._api is None:
            from twscrape import API

            self._api = API(self._db_path)
        return self._api

    @staticmethod
    def _is_search(ref: str) -> bool:
        return ref.startswith("#") or " " in ref

    @staticmethod
    def _to_post(tweet, source_ref: str) -> Post | None:  # noqa: ANN001
        text = (getattr(tweet, "rawContent", None) or "").strip()
        media = getattr(tweet, "media", None)
        has_media = bool(
            media
            and (
                getattr(media, "photos", None)
                or getattr(media, "videos", None)
                or getattr(media, "animated", None)
            )
        )
        if not text and not has_media:
            return None
        return Post(
            source=Source.TWITTER,
            source_ref=source_ref,
            external_id=str(tweet.id),
            url=getattr(tweet, "url", None),
            text=text,
            has_media=has_media,
            published_at=getattr(tweet, "date", None),
        )

    async def _tweets(self, ref: str):  # noqa: ANN202 — async iterator of tweets
        api = self._get_api()
        if self._is_search(ref):
            async for tweet in api.search(ref, limit=self._limit):
                yield tweet
            return
        handle = ref.lstrip("@")
        user = await api.user_by_login(handle)
        if user is None:
            log.warning("twitter.user_not_found", handle=handle)
            return
        async for tweet in api.user_tweets(user.id, limit=self._limit):
            yield tweet

    async def _poll_once(self, src: SourceEntry) -> None:
        new = 0
        async for tweet in self._tweets(src.ref):
            post = self._to_post(tweet, src.name)
            if post is not None and await self._ingest(post) is not None:
                new += 1
        log.info("twitter.polled", source=src.name, new=new)

    async def run(self) -> None:
        if not self.sources:
            log.warning("twitter.no_sources")
            return
        log.info("twitter.started", sources=len(self.sources), interval=self._interval)
        backoff = _BACKOFF_START
        while True:
            try:
                for src in self.sources:
                    await self._poll_once(src)
                backoff = _BACKOFF_START  # reset after a clean sweep
                await asyncio.sleep(self._interval)
            except Exception:  # noqa: BLE001 — rate limit / transient scrape failure
                log.exception("twitter.poll_failed", backoff=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX)
