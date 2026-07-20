"""Telegram collector via Telethon (MTProto). Reads channels without admin
rights using the event model `events.NewMessage`.

Also does a bounded backfill on startup so a restart doesn't lose messages
posted while down. Everything flows through the shared `ingest` callback.
"""

from __future__ import annotations

import structlog
from telethon import TelegramClient, events
from telethon.tl.custom.message import Message

from ..config import Settings, SourceEntry
from ..models import Post, Source
from .base import Collector, IngestFn

log = structlog.get_logger(__name__)

BACKFILL_LIMIT = 20   # messages per channel fetched on startup


class TelegramCollector(Collector):
    def __init__(
        self, sources: list[SourceEntry], ingest: IngestFn, settings: Settings
    ) -> None:
        super().__init__(sources, ingest)
        self._settings = settings
        self._client = TelegramClient(
            settings.telegram_session,
            settings.telegram_api_id,
            settings.telegram_api_hash,
        )

    def _to_post(self, msg: Message, source_ref: str) -> Post | None:
        text = (msg.message or "").strip()
        has_media = msg.media is not None
        if not text and not has_media:
            return None
        username = getattr(getattr(msg, "chat", None), "username", None)
        url = f"https://t.me/{username}/{msg.id}" if username else None
        return Post(
            source=Source.TELEGRAM,
            source_ref=source_ref,
            external_id=str(msg.id),
            url=url,
            text=text,
            has_media=has_media,
            published_at=msg.date,
        )

    async def _handle(self, msg: Message, source_ref: str) -> None:
        post = self._to_post(msg, source_ref)
        if post is not None:
            await self._ingest(post)

    async def run(self) -> None:
        refs = [s.ref for s in self.sources]
        if not refs:
            log.warning("telegram.no_sources")
            return

        await self._client.start()
        log.info("telegram.started", channels=len(refs))

        @self._client.on(events.NewMessage(chats=refs))
        async def _on_new(event: events.NewMessage.Event) -> None:  # noqa: ANN001
            ref = getattr(event.chat, "username", None) or str(event.chat_id)
            await self._handle(event.message, ref)

        # startup backfill
        for ref in refs:
            try:
                async for msg in self._client.iter_messages(ref, limit=BACKFILL_LIMIT):
                    await self._handle(msg, ref)
            except Exception:  # noqa: BLE001 — one bad channel must not stop others
                log.exception("telegram.backfill_failed", channel=ref)

        await self._client.run_until_disconnected()
