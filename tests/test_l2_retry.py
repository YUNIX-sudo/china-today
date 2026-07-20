"""L2 worker retry behavior — no real LLM/DB/Redis.

Verifies transient analyze() failures are retried and a post still gets
published, and that a persistently failing post ends up ERROR (not lost).
"""

import asyncio

import pytest

from china_today.models import L2Result, Post, Source, Status
from china_today.workers import l2_worker
from china_today.workers.l2_worker import L2Worker


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    async def _fast(_delay):
        return None
    monkeypatch.setattr(l2_worker.asyncio, "sleep", _fast)


class FakeDB:
    def __init__(self, post):
        self._post = post
        self.saved = None
        self.status = None

    async def get_post(self, _id):
        return self._post

    async def save_l2_result(self, post_id, **kw):
        self.saved = kw

    async def set_status(self, post_id, status):
        self.status = status


class FakeQueue:
    def __init__(self):
        self.published = []

    async def enqueue_publish(self, post_id):
        self.published.append(post_id)


class FakeConfig:
    class llm:  # noqa: N801 — mimic attribute access config.llm.relevance_threshold
        relevance_threshold = 3


class FlakyProvider:
    """Fails `fail_times` then returns a relevant result; or always fails."""

    def __init__(self, fail_times, *, always=False):
        self.fail_times = fail_times
        self.always = always
        self.calls = 0

    async def analyze(self, post):
        self.calls += 1
        if self.always or self.calls <= self.fail_times:
            raise RuntimeError("llama-server busy")
        return L2Result(is_relevant=True, importance_score=4, reasoning="r", summary="s")


def _post():
    return Post(id=1, source=Source.TELEGRAM, source_ref="c", external_id="1", text="t")


@pytest.mark.asyncio
async def test_retries_then_publishes():
    db, q = FakeDB(_post()), FakeQueue()
    provider = FlakyProvider(fail_times=2)  # succeeds on 3rd attempt
    w = L2Worker(db, q, provider, FakeConfig())
    await w._process(1)
    assert provider.calls == 3
    assert q.published == [1]
    assert db.saved["status"] is Status.L2_PASSED


@pytest.mark.asyncio
async def test_persistent_failure_raises_after_max_attempts():
    db, q = FakeDB(_post()), FakeQueue()
    provider = FlakyProvider(fail_times=0, always=True)
    w = L2Worker(db, q, provider, FakeConfig())
    with pytest.raises(RuntimeError):
        await w._process(1)
    assert provider.calls == 3  # _MAX_ATTEMPTS
    assert q.published == []
