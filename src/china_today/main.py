"""Entrypoint / orchestrator. Runs pipeline roles as asyncio tasks.

Roles (chosen via `--role`, default from env `CT_ROLE`, fallback `all`):
- collector : run enabled collectors -> ingest -> L1 queue
- l1        : L1 rules worker
- l2        : L2 LLM worker
- publisher : send L2-passed posts to the editor channel
- all       : everything in one process (MVP / single-box mode)

Each container in docker-compose sets `CT_ROLE` to one of these. `all` is for
running the whole MVP on one machine without Docker.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal

import structlog

from . import metrics
from .config import ConfigStore, get_settings
from .db import Database
from .ingest import ingest as ingest_post
from .llm.provider import build_provider
from .logging_setup import setup_logging
from .models import Post
from .queue import Queue
from .recovery import recover
from .workers.l1_worker import L1Worker
from .workers.l2_worker import L2Worker

log = structlog.get_logger(__name__)


async def _run_collectors(
    db: Database, queue: Queue, config: ConfigStore, settings
) -> None:
    from .collectors.rss import RSSCollector
    from .collectors.telegram import TelegramCollector
    from .collectors.twitter import TwitterCollector

    async def _ingest(post: Post) -> int | None:
        return await ingest_post(post, db, queue)

    tg_sources = [s for s in config.sources.sources if s.type == "telegram"]
    rss_sources = [s for s in config.sources.sources if s.type == "rss"]
    tw_sources = [s for s in config.sources.sources if s.type == "twitter"]
    tasks = []
    if tg_sources:
        tasks.append(asyncio.create_task(
            TelegramCollector(tg_sources, _ingest, settings).run()
        ))
    if rss_sources:
        tasks.append(asyncio.create_task(
            RSSCollector(rss_sources, _ingest, settings).run()
        ))
    if tw_sources:
        tasks.append(asyncio.create_task(
            TwitterCollector(tw_sources, _ingest, settings).run()
        ))
    if not tasks:
        log.warning("collectors.none_enabled")
        return
    await asyncio.gather(*tasks)


async def _run_publisher(db: Database, queue: Queue, settings) -> None:
    # Publisher package built separately (see TASKS.md). Imported lazily so the
    # rest of the pipeline runs even before it lands.
    from .publisher.bot import run_publisher

    await run_publisher(db, queue, settings)


async def async_main(role: str) -> None:
    setup_logging()
    settings = get_settings()
    config = ConfigStore(settings)
    db = Database(settings.postgres_dsn)
    queue = Queue(settings.redis_url)

    await db.connect()
    await queue.setup()
    metrics.serve(int(os.getenv("CT_METRICS_PORT", "9000")))

    # Re-enqueue posts stuck in Postgres if Redis was wiped. Roles that own a
    # queue stage run the matching recovery; `all` covers both.
    if role in ("l1", "l2", "all"):
        await recover(db, queue)

    tasks: list[asyncio.Task] = []
    # config hot-reload watcher (affects L1 filters / llm settings live)
    l1: L1Worker | None = None

    if role in ("l1", "all"):
        l1 = L1Worker(db, queue, config)
    if role in ("collector", "all"):
        tasks.append(asyncio.create_task(_run_collectors(db, queue, config, settings)))
    if l1 is not None:
        tasks.append(asyncio.create_task(l1.run()))
    if role in ("l2", "all"):
        provider = build_provider(settings, config.llm)
        tasks.append(asyncio.create_task(L2Worker(db, queue, provider, config).run()))
    if role in ("publisher", "all"):
        tasks.append(asyncio.create_task(_run_publisher(db, queue, settings)))

    tasks.append(asyncio.create_task(
        config.watch(on_reload=(l1.reload if l1 else None))
    ))

    if not tasks:
        raise SystemExit(f"unknown role: {role}")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    log.info("orchestrator.started", role=role, tasks=len(tasks))
    done, pending = await asyncio.wait(
        [*tasks, asyncio.create_task(stop.wait())],
        return_when=asyncio.FIRST_COMPLETED,
    )
    for t in pending:
        t.cancel()
    await db.close()
    await queue.close()
    log.info("orchestrator.stopped")


def main() -> None:
    parser = argparse.ArgumentParser(prog="china-today")
    parser.add_argument(
        "--role",
        default=os.getenv("CT_ROLE", "all"),
        choices=["collector", "l1", "l2", "publisher", "all"],
    )
    args = parser.parse_args()
    asyncio.run(async_main(args.role))


if __name__ == "__main__":
    main()
