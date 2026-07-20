"""RSS collector unit tests — entry parsing only, no network / optional deps.

`_build_post` only imports trafilatura when it needs to fetch a page, so tests
pass long inline text to stay fully offline. feedparser is never touched here.
"""

import time

import pytest

from china_today.collectors.rss import RSSCollector, _strip_tags
from china_today.config import Settings, SourceEntry
from china_today.models import Source


def _collector() -> RSSCollector:
    src = SourceEntry(name="Feed", type="rss", ref="http://x/feed.xml")
    return RSSCollector([src], ingest=None, settings=Settings())  # ingest unused here


def test_strip_tags():
    assert _strip_tags("<p>Hello&nbsp;<b>world</b></p>") == "Hello  world"


def test_entry_text_prefers_content():
    entry = {"content": [{"value": "full body"}], "summary": "teaser", "title": "t"}
    assert RSSCollector._entry_text(entry) == "full body"


def test_entry_text_falls_back_to_summary_then_title():
    assert RSSCollector._entry_text({"summary": "s", "title": "t"}) == "s"
    assert RSSCollector._entry_text({"title": "t"}) == "t"


def test_entry_has_media():
    assert RSSCollector._entry_has_media({"enclosures": [{"href": "x"}]})
    assert RSSCollector._entry_has_media({"media_content": [{"url": "x"}]})
    assert not RSSCollector._entry_has_media({})


def test_entry_published_parsed():
    entry = {"published_parsed": time.gmtime(0)}
    dt = RSSCollector._entry_published(entry)
    assert dt is not None and dt.year == 1970


@pytest.mark.asyncio
async def test_build_post_offline():
    long_text = "Пекин объявил о новых мерах. " * 30  # > _MIN_INLINE_CHARS
    entry = {
        "id": "guid-123",
        "link": "http://news/1",
        "content": [{"value": long_text}],
        "enclosures": [{"href": "img"}],
    }
    post = await _collector()._build_post(entry, "Xinhua")
    assert post is not None
    assert post.source is Source.RSS
    assert post.external_id == "guid-123"
    assert post.url == "http://news/1"
    assert post.has_media is True
    assert "Пекин" in post.text


@pytest.mark.asyncio
async def test_build_post_skips_empty():
    post = await _collector()._build_post({"id": "x", "link": None}, "Feed")
    assert post is None
