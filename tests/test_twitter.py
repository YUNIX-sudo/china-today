"""Twitter collector unit tests — pure mapping/routing, no network / twscrape.

`_to_post` and `_is_search` are static and dependency-free, so these run fully
offline. The twscrape API is only built lazily inside `_get_api`, never here.
"""

from datetime import datetime, timezone
from types import SimpleNamespace

from china_today.collectors.twitter import TwitterCollector
from china_today.models import Source


def _tweet(**kw):
    base = dict(id=123, url="http://x/1", rawContent="Пекин объявил санкции", date=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_is_search_vs_handle():
    assert TwitterCollector._is_search("BRICS summit")   # space -> query
    assert TwitterCollector._is_search("#brics")          # hashtag -> query
    assert not TwitterCollector._is_search("@globaltimesnews")
    assert not TwitterCollector._is_search("globaltimesnews")


def test_to_post_basic():
    dt = datetime(2026, 7, 20, tzinfo=timezone.utc)
    post = TwitterCollector._to_post(_tweet(date=dt), "Global Times")
    assert post is not None
    assert post.source is Source.TWITTER
    assert post.external_id == "123"
    assert post.url == "http://x/1"
    assert post.published_at == dt
    assert post.has_media is False


def test_to_post_detects_media():
    media = SimpleNamespace(photos=[1], videos=[], animated=[])
    post = TwitterCollector._to_post(_tweet(media=media), "Feed")
    assert post is not None and post.has_media is True


def test_to_post_skips_empty():
    empty = SimpleNamespace(id=9, url=None, rawContent="", date=None, media=None)
    assert TwitterCollector._to_post(empty, "Feed") is None
