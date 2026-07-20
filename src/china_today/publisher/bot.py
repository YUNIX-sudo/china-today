"""Publisher: drains the publish queue and sends posts to the editor's
Telegram channel via aiogram 3 (fully async).
"""

from __future__ import annotations

import structlog
from aiogram import Bot

from .. import metrics
from ..config import Settings
from ..db import Database
from ..models import Status
from ..queue import Queue
from . import template

log = structlog.get_logger(__name__)


async def run_publisher(db: Database, queue: Queue, settings: Settings) -> None:
    bot = Bot(settings.bot_token)
    consumer = "pub-1"
    try:
        log.info("publisher.started", consumer=consumer)
        while True:
            for msg_id, post_id in await queue.read_publish(consumer):
                try:
                    post = await db.get_post(post_id)
                    if post is None:
                        log.warning("publisher.post_missing", post_id=post_id)
                        continue

                    text = template.render(post)
                    await bot.send_message(
                        settings.editor_chat_id,
                        text,
                        parse_mode="HTML",
                        disable_web_page_preview=False,
                    )
                    await db.set_status(post_id, Status.PUBLISHED)
                    metrics.posts_published.inc()
                except Exception:  # noqa: BLE001 — keep the loop alive on send errors
                    log.exception("publisher.error", post_id=post_id)
                finally:
                    await queue.ack_publish(msg_id)
    finally:
        await bot.session.close()
