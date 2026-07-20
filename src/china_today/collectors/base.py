"""Collector base. Each collector runs as an asyncio task under the
orchestrator (not a self-made `while True: sleep`), and hands raw items to
`ingest()` via the shared callback.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable

from ..config import SourceEntry
from ..models import Post

IngestFn = Callable[[Post], Awaitable[int | None]]


class Collector(ABC):
    def __init__(self, sources: list[SourceEntry], ingest: IngestFn) -> None:
        self.sources = [s for s in sources if s.enabled]
        self._ingest = ingest

    @abstractmethod
    async def run(self) -> None:
        """Long-running: stream items and call `self._ingest(post)`."""
